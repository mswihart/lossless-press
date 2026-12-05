// Lossless Press: serves the static page and keeps readers' signal/noise marks.
// POST /api/vote  {id, v}   v is "signal", "noise", or "" to take a mark back
// GET  /api/votes          Bearer EXPORT_TOKEN; returns {reader: {story: {v, t}}} for build.py
// GET  /api/pulse?since=ms  public; {s, n}: signal and noise marks made since the page was built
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

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === "/api/vote") return req.method === "POST" ? vote(req, env, url) : json({ error: "method" }, 405);
    if (url.pathname === "/api/pulse") return req.method === "GET" ? pulse(env, url) : json({ error: "method" }, 405);
    if (url.pathname === "/api/votes") return req.method === "GET" ? votes(req, env) : json({ error: "method" }, 405);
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
