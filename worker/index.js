// Lossless Press: serves the static page and keeps readers' signal/noise marks.
// POST /api/vote  {id, v}   v is "signal", "noise", or "" to take a mark back
// GET  /api/votes          Bearer EXPORT_TOKEN; returns {reader: {story: {v, t}}} for build.py
// GET  /api/pulse?since=ms  public; {s, n}: signal and noise marks made since the page was built
// GET  /api/pairs          Bearer desk key; this round's story pairs (pairs.py) and the publisher's answers to them
// POST /api/pairs {id, pick, why}  Bearer desk key; pick is "a", "b", "same", or "" to take an answer back
// GET  /api/choices        Bearer EXPORT_TOKEN; every answer, for pairs.py
// Everything else falls through to the static files in ./site.
const ID = /^[0-9a-f]{8}$/, CAP = 2000, KEEP = 90 * 864e5, enc = new TextEncoder();
const json = (b, s = 200) => new Response(JSON.stringify(b), {
  status: s, headers: { "content-type": "application/json", "cache-control": "no-store" } });

// A reader is a keyed hash of their IP: one mark per reader per story, no IPs stored.
async function reader(req, env) {
  const key = await crypto.subtle.importKey("raw", enc.encode(env.SALT), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(req.headers.get("cf-connecting-ip") || ""));
  return [...new Uint8Array(sig).slice(0, 12)].map(b => b.toString(16).padStart(2, "0")).join("");
}

async function same(a, b) {  // constant-time compare of two strings via their hashes
  const [x, y] = await Promise.all([a, b].map(s => crypto.subtle.digest("SHA-256", enc.encode(s))));
  return crypto.subtle.timingSafeEqual(x, y);
}

async function vote(req, env, url) {
  if (req.headers.get("origin") !== url.origin) return json({ error: "origin" }, 403);
  const text = await req.text();
  if (text.length > 200) return json({ error: "size" }, 413);
  let b; try { b = JSON.parse(text) } catch { return json({ error: "json" }, 400) }
  if (!b || !ID.test(b.id) || !["signal", "noise", ""].includes(b.v)) return json({ error: "invalid" }, 400);
  const who = await reader(req, env), now = Date.now();
  if (b.v === "") {
    await env.DB.prepare("DELETE FROM votes WHERE reader=? AND story=?").bind(who, b.id).run();
    return json({ ok: true });
  }
  const { n } = await env.DB.prepare("SELECT COUNT(*) AS n FROM votes WHERE reader=? AND t>?").bind(who, now - KEEP).first();
  if (n >= CAP) return json({ error: "limit" }, 429);
  await env.DB.prepare("INSERT INTO votes (reader,story,v,t) VALUES (?,?,?,?) ON CONFLICT(reader,story) DO UPDATE SET v=excluded.v, t=excluded.t")
    .bind(who, b.id, b.v === "signal" ? 1 : -1, now).run();
  return json({ ok: true });
}

async function votes(req, env) {
  const auth = req.headers.get("authorization") || "";
  if (!env.EXPORT_TOKEN || !(await same(auth, "Bearer " + env.EXPORT_TOKEN))) return json({ error: "auth" }, 401);
  await env.DB.prepare("DELETE FROM votes WHERE t<?").bind(Date.now() - KEEP).run();
  const { results } = await env.DB.prepare("SELECT reader, story, v, t FROM votes").all();
  const out = {};
  for (const r of results) (out[r.reader] ||= {})[r.story] = { v: r.v > 0 ? "signal" : "noise", t: r.t };
  return json(out);
}

// The live nudge under the masthead: everyone's marks since this cycle's page was built.
async function pulse(env, url) {
  const since = Math.max(+url.searchParams.get("since") || 0, Date.now() - 864e5);  // a day at most
  const r = await env.DB.prepare("SELECT SUM(v>0) AS s, SUM(v<0) AS n FROM votes WHERE t>?").bind(since).first();
  return new Response(JSON.stringify({ s: r.s || 0, n: r.n || 0 }), {
    headers: { "content-type": "application/json", "cache-control": "public, max-age=10" } });
}

// The publisher's desk (desk.html): which of two stories matters more? Only the key's hash is kept here.
const DESK = "3d404158311d2dcf2e29be940faf17caed10b4cdc0abe0d4a28ef449b4489093";

async function desk(req, env, url) {
  const key = (req.headers.get("authorization") || "").replace(/^Bearer /, "");
  const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(key)))].map(b => b.toString(16).padStart(2, "0")).join("");
  if (!(await same(hash, DESK))) return json({ error: "auth" }, 401);
  const file = await env.ASSETS.fetch(new Request(url.origin + "/pairs.json"));
  if (!file.ok) return json({ pairs: [], answers: {} });
  const round = await file.json();
  await env.DB.prepare(CHOICES).run();
  if (req.method === "GET") {
    const { results } = await env.DB.prepare("SELECT id, pick, why FROM choices WHERE t>?").bind(Date.now() - 7 * 864e5).all();
    return json({ ...round, answers: Object.fromEntries(results.map(r => [r.id, { pick: r.pick, why: r.why }])) });
  }
  if (req.headers.get("origin") !== url.origin) return json({ error: "origin" }, 403);
  const text = await req.text();
  if (text.length > 3000) return json({ error: "size" }, 413);
  let b; try { b = JSON.parse(text) } catch { return json({ error: "json" }, 400) }
  if (!b || !["a", "b", "same", ""].includes(b.pick)) return json({ error: "invalid" }, 400);
  // The pair is kept with the answer, because the next round replaces pairs.json. A page left open may answer an
  // older round: that can only change an answer already given.
  const pair = round.pairs.find(p => p.id === b.id);
  if (b.pick === "") await env.DB.prepare("DELETE FROM choices WHERE id=?").bind(String(b.id)).run();
  else if (pair) await env.DB.prepare("INSERT INTO choices (id,pick,why,pair,t) VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET pick=excluded.pick, why=excluded.why, t=excluded.t")
    .bind(pair.id, b.pick, String(b.why || "").slice(0, 1000), JSON.stringify(pair), Date.now()).run();
  else {
    const { meta } = await env.DB.prepare("UPDATE choices SET pick=?, why=?, t=? WHERE id=?")
      .bind(b.pick, String(b.why || "").slice(0, 1000), Date.now(), String(b.id)).run();
    if (!meta.changes) return json({ error: "over" }, 410);
  }
  return json({ ok: true });
}

const CHOICES = "CREATE TABLE IF NOT EXISTS choices (id TEXT PRIMARY KEY, pick TEXT NOT NULL, why TEXT NOT NULL, pair TEXT NOT NULL, t INTEGER NOT NULL)";

async function choices(req, env) {
  if (!env.EXPORT_TOKEN || !(await same(req.headers.get("authorization") || "", "Bearer " + env.EXPORT_TOKEN))) return json({ error: "auth" }, 401);
  await env.DB.prepare(CHOICES).run();
  const { results } = await env.DB.prepare("SELECT id, pick, why, pair, t FROM choices").all();
  return json(results.map(r => ({ ...r, pair: JSON.parse(r.pair) })));
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === "/api/vote") return req.method === "POST" ? vote(req, env, url) : json({ error: "method" }, 405);
    if (url.pathname === "/api/pulse") return req.method === "GET" ? pulse(env, url) : json({ error: "method" }, 405);
    if (url.pathname === "/api/votes") return req.method === "GET" ? votes(req, env) : json({ error: "method" }, 405);
    if (url.pathname === "/api/pairs") return ["GET", "POST"].includes(req.method) ? desk(req, env, url) : json({ error: "method" }, 405);
    if (url.pathname === "/api/choices") return req.method === "GET" ? choices(req, env) : json({ error: "method" }, 405);
    if (url.pathname === "/pairs.json") return new Response("Not found", { status: 404 });  // only through /api/pairs
    return env.ASSETS ? env.ASSETS.fetch(req) : new Response("Not found", { status: 404 });
  },

  // Every two hours (wrangler.toml [triggers]): start the GitHub rebuild. GitHub's own schedule skips
  // runs on small repositories; Cloudflare's timer doesn't. Needs the GH_DISPATCH_TOKEN secret.
  async scheduled(event, env, ctx) {
    if (!env.GH_DISPATCH_TOKEN) return console.log("rebuild timer: no GH_DISPATCH_TOKEN secret");
    ctx.waitUntil((async () => {
      const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/rebuild.yml/dispatches`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`,
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "lossless-press-timer",
        },
        body: JSON.stringify({ ref: "main" }),
      });
      console.log(`rebuild timer: GitHub answered ${r.status}${r.ok ? "" : " " + (await r.text()).slice(0, 200)}`);
    })());
  },
};

const REPO = "mswihart/lossless-press";
