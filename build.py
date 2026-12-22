"""Turn items.json into the Lossless Press page (site/index.html).

Standard library only. Stories are grouped across sources, sorted into the
four sections, scored and ranked by learn.py (readers'
marks), put in order by the front page editor (picks.py) when there are recent picks,
then rendered as one static page with one small script.

While approvals.txt is missing or empty, the page is a preview with every
story. If it lists headline ids (one per line, the banner marked with a
leading * to pin it), only those headlines are published. Otherwise the banner is
the highest-ranked widely carried hard-news story (see pick_banner), so it changes as the news does.
"""
import argparse
import base64
import copy
import hashlib
import html
import json
import math
import operator
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import learn

HERE = Path(__file__).parent
SECTIONS = {"domestic": "U.S. News", "international": "International News",  # page order: hard news first
            "tech": "Tech & Business", "culture": "Arts & Culture"}
PER_SECTION, MAX_AGE_H = 10, 240  # headlines shown per section, most signal first

# A headline's own words can move it out of its source's usual section.
KEYWORDS = {
    "international": "ukraine russia russian china chinese beijing israel israeli gaza iran nato europe european eu "
                     "britain british uk london france french germany german spain spanish india japan korea taiwan "
                     "mexico canada syria venezuela africa afghan afghanistan putin zelensky netanyahu starmer macron "
                     "brussels foreign palestine palestinian war iran iranian ukrainian lebanon",
    "tech": "ai nvidia huang compute data openai anthropic google apple microsoft meta amazon nvidia tesla musk startup tech chip chips crypto "
            "bitcoin stock stocks market markets economy inflation earnings bank billion trillion ipo software robot "
            "robots science quantum energy oil spacex tiktok",
    "culture": "film movie hollywood music album book books novel art artist church catholic christian evangelicals "
               "evangelical pope faith god religion theology netflix oscar celebrity culture family marriage dating "
               "poetry museum",
}
KEYWORDS = {k: set(v.split()) for k, v in KEYWORDS.items()}
STOP = set("about after again against also amid among before being between could does down during from have here "
           "into just more most much over says said should some than that their them then there these they this "
           "those through under until upon very what when where which while will with would your year years".split())


def when(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def clean(title, source, via=None):
    """Plain text headline and the outlet to credit."""
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", title))).strip()
    t = re.sub(r"^exclusive\s*[-:–—]\s*(?=\S+ \S)", "", t, flags=re.I)
    if via == "google":  # one outlet read through Google News search: "Headline - Outlet", credit the source
        head, sep, pub = t.rpartition(" - ")
        while sep and head.endswith(" - " + pub):  # the page's own title may carry the name too
            head = head[:-len(" - " + pub)]
        head = (head if sep else t).split(" | ")[0].strip().lstrip("- ")
        return head, source
    m = re.search(r"\s\(([^()]+)\)$", t)  # Memeorandum: "Headline (Author/Outlet)"
    if m and source in ("Memeorandum", "Techmeme"):
        return t[:m.start()].strip(), m.group(1).rpartition("/")[2].strip()
    if source in ("Google News", "AP", "Reuters"):  # "Headline - Publisher"
        head, sep, pub = t.rpartition(" - ")
        if sep:
            return head, pub
    return t, source


# One outlet under its different names, so a story counts each outlet once however many feeds carry it
# (a Reuters story in the Reuters feed, Google News and Techmeme is one outlet, not three).
OUTLET_ALIASES = {"associated press": "ap", "wsj": "wall street journal"}


def outlet(credit):
    """A key for the outlet behind a credit: "The New York Times" = "New York Times", "Bloomberg.com" =
    "Bloomberg Politics", "AP News" = "Associated Press", "BBC World" = "BBC"."""
    k = re.sub(r"\s+", " ", credit.lower()).strip()
    k = re.sub(r"^the ", "", k)
    k = re.sub(r"\.(com|org|net|co\.uk)$", "", k)
    k = OUTLET_ALIASES.get(k, k)
    while True:
        short = re.sub(r" (news|world|politics)$", "", k)
        if short == k or not short:
            break
        k = short
    return OUTLET_ALIASES.get(k, k)


# Google News search also finds an outlet's tag, archive and quote pages; they aren't stories.
NOT_A_STORY = re.compile(r"(^|\s)(Archives?|Edit)$|Stock Price, News, Quote|(Live|Box) Score|^Page \d|^Article$"
                         r"|^(Tags?|Topics?|Categor(y|ies)|Authors?|Archives?)\s*:", re.I)  # site index pages, not stories


def not_a_story(title):
    return len(title.split()) < 3 or bool(NOT_A_STORY.search(title))


# Outlets also put their own sales, memberships and sponsored posts in their feeds; those are ads, not stories.
PROMO = re.compile(r"\b(VIP|promo code|coupon code|use code|sponsored|paid content|partner content|advertorial)\b"
                   r"|\b(subscribe|join us|become a (member|subscriber|patron|supporter))\b"
                   r"|\bour\b[^.:?!]{0,40}\b(sale|discount|membership|subscription|newsletter|merch|store)s?\b"
                   r"|^the best\b[^:]{0,40}\bdeals\b|\bgift (of|an?) (truth|membership|subscription)\b", re.I)
PROMO_PATH = re.compile(r"/(sponsored|partner-content|paid-post|brandvoice|promotions?|deals?)/|-staff/", re.I)


def an_ad(title, link):
    return bool(PROMO.search(title) or PROMO_PATH.search(urlsplit(link).path))


def words(t):
    return {w for w in re.findall(r"[a-z0-9']+", t.lower()) if len(w) > 3 and w not in STOP}


def same_story(a, b):
    shared = len(a & b)
    return shared >= 3 or (shared >= 2 and shared / len(a | b) >= 0.3)


def load(now):
    conf = json.loads((HERE / "sources.json").read_text(encoding="utf-8"))
    sources = {s["name"]: s for s in conf["sources"]}
    never = {n.lower() for n in conf.get("never", [])}
    feeds = json.loads((HERE / "items.json").read_text(encoding="utf-8"))["feeds"]
    items = []
    for f in feeds:
        src = sources.get(f["name"])
        if not src:
            continue
        for it in f["items"]:
            link, date = it.get("link") or "", when(it.get("date"))
            if not link.startswith(("https://", "http://")) or not it.get("title"):
                continue
            age = (now - date).total_seconds() / 3600 if date else MAX_AGE_H / 2
            if age > MAX_AGE_H:
                continue
            title, credit = clean(it["title"], src["name"], src.get("via"))
            if src.get("via") == "google" and not_a_story(title):
                continue
            if an_ad(title, link):
                continue
            host = (urlsplit(link).hostname or "").removeprefix("www.")
            if credit.lower() in never or any(host == n or host.endswith("." + n) for n in never):
                continue
            items.append({"via": it.get("via"), "id": hashlib.sha1(link.encode()).hexdigest()[:8], "title": title, "credit": credit,
                          "source": src["name"], "link": link, "age": max(age, 0), "words": words(title),
                          "signal": src.get("signal", False) or title.endswith("..."),  # cut-off titles only rank
                          "home": src["section"]})
    return feeds, items


# Meaning fingerprints from embed.py (unit vectors, one per headline). Without them, headline words decide.
VECTORS = HERE / "vectors.json"
SAME_T = 0.74              # centred fingerprints this close (cosine) tell the same story
SHORT_W, SHORT_T = 4, 0.90  # headlines under 4 words must be this close to join anything
WORDS_T = 0.66             # sharing key words is enough when the meaning is at least this close
NEAR_K, NEAR_MIN, HOME_W = 12, 0.30, 0.6  # section: the home sections of a story's 12 nearest headlines, and its own


def load_vectors(max_age_h=6):
    """Fingerprints by headline, if embed.py ran recently; otherwise none.

    Raw fingerprints all point roughly the same way (any two headlines look ~0.8 alike), so the average
    fingerprint of the run is subtracted: what is left is what sets each headline apart, and unrelated
    headlines come out near 0 while reports of the same event stay above ~0.75.
    """
    try:
        d = json.loads(VECTORS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if datetime.now(timezone.utc).timestamp() - d.get("t", 0) > max_age_h * 3600:
        return {}
    return centered(d.get("by_title", {}))


def centered(raw):
    if not raw:
        return {}
    n, dims = len(raw), len(next(iter(raw.values())))
    mean = [0.0] * dims
    for v in raw.values():
        mean = list(map(operator.add, mean, v))
    mean = [x / n for x in mean]
    out = {}
    for t, v in raw.items():
        c = list(map(operator.sub, v, mean))
        size = math.sqrt(dot(c, c)) or 1.0
        out[t] = [x / size for x in c]
    return out


def dot(a, b):
    return sum(map(operator.mul, a, b))


def group_by_meaning(items):
    """Greedy grouping, newest first: an item joins the story whose fingerprint centroid it is closest to,
    if close enough, or one it shares key headline words with if the meaning is at least roughly close;
    items without a fingerprint fall back to shared words alone. A second pass then joins stories whose
    centroids match (the same event told two ways: "Fort Hood shooter" / "Nidal Hasan")."""
    groups = []  # [items, sum vector or None, its length, every item short]
    for it in sorted(items, key=lambda i: i["age"]):
        v, best, short = it.get("vec"), None, len(it["words"]) < SHORT_W  # "Thanksgiving" alone says too little
        if v:
            best_sim = -1.0
            for g in groups:
                if g[1] is None:
                    continue
                sim = dot(g[1], v) / g[2]
                need = SHORT_T if short or g[3] else SAME_T
                if sim < need and sim >= WORDS_T and not short and not g[3] \
                        and same_story(g[0][0]["words"], it["words"]):
                    need = WORDS_T  # shared key words, and meaning close enough to trust them
                if sim >= need and sim > best_sim:
                    best, best_sim = g, sim
        if best is None:
            best = next((g for g in groups if (g[1] is None or not v) and same_story(g[0][0]["words"], it["words"])), None)
        if best is None:
            groups.append([[it], list(v) if v else None, 1.0, short])
            continue
        best[0].append(it)
        best[3] = best[3] and short
        if v:
            best[1] = [a + b for a, b in zip(best[1], v)] if best[1] is not None else list(v)
            best[2] = math.sqrt(dot(best[1], best[1])) or 1.0
    return [g[0] for g in merge_close(groups)]


def merge_close(groups):
    """Join groups whose centroids are as close as SAME_T (single pass, union-find)."""
    vec = [i for i, g in enumerate(groups) if g[1] is not None and not g[3]]
    unit = {i: [x / groups[i][2] for x in groups[i][1]] for i in vec}
    root = list(range(len(groups)))

    def find(i):
        while root[i] != i:
            root[i] = root[root[i]]
            i = root[i]
        return i
    for n, i in enumerate(vec):
        for j in vec[n + 1:]:
            if dot(unit[i], unit[j]) >= SAME_T:
                root[find(j)] = find(i)
    merged = {}
    for i, g in enumerate(groups):
        r = find(i)
        if r in merged:
            m = merged[r]
            m[0].extend(g[0])
            if g[1] is not None:
                m[1] = list(map(operator.add, m[1], g[1])) if m[1] is not None else list(g[1])
        else:
            merged[r] = [list(g[0]), list(g[1]) if g[1] is not None else None, g[2], g[3]]
    for m in merged.values():
        m[0].sort(key=lambda i: i["age"])  # newest item first, as before
    return list(merged.values())


def section_by_meaning(lead, items, homes):
    """The section the closest headlines' outlets usually file under, with the lead outlet's own section counted
    HOME_W times: outlets' habits, not a keyword list, decide where a story goes. Meaning tells politics from
    culture but not one country from another, so a story only goes to U.S. News if a U.S. outlet carries it
    (homes: the sections of the outlets that do)."""
    v = lead.get("vec")
    if not v:
        return None
    if len(lead["words"]) < SHORT_W:  # "Thanksgiving" alone is too vague to move: it stays where its outlet files it
        return lead["home"]
    near = sorted(((dot(v, it["vec"]), it["home"]) for it in items
                   if it.get("vec") and it["source"] != lead["source"] and not it["signal"]), reverse=True)[:NEAR_K]
    votes = {lead["home"]: HOME_W}
    for sim, home in near:  # only how much closer than NEAR_MIN a neighbour is counts: vague headlines stay home
        if sim > NEAR_MIN:
            votes[home] = votes.get(home, 0) + sim - NEAR_MIN
    if "domestic" not in homes:
        votes.pop("domestic", None)
    return max(votes, key=votes.get) if votes else lead["home"]


def where_labels():
    """The tagger's "where" label per story id (us / abroad / both), when it has one."""
    out = {}
    for sid, terms in learn.read(learn.TAGS, {}).items():
        for x in terms:
            if x.startswith("where:"):
                out[sid] = x[6:]
    return out


def stories(items, vectors=None, where=None):
    """Group items that tell the same story; each story keeps its best shown item."""
    vectors = load_vectors() if vectors is None else vectors
    where = where_labels() if where is None else where
    for it in items:
        it["vec"] = vectors.get(it["title"])
    groups = group_by_meaning(items)
    out = []
    for g in groups:
        shown = [i for i in g if not i["signal"]]
        if not shown:
            continue
        lead = shown[0]
        # The same story elsewhere, one link per outlet. An outlet's own feed beats an aggregator's copy of it.
        direct = sorted(shown[1:], key=lambda i: outlet(i["source"]) != outlet(i["credit"]))
        seen, also = {outlet(lead["credit"])}, []
        for i in direct:
            if outlet(i["credit"]) not in seen:
                seen.add(outlet(i["credit"]))
                also.append({"credit": i["credit"], "link": i["link"], "title": i["title"], "age": i["age"]})
        also.sort(key=lambda a: [i["link"] for i in shown].index(a["link"]))  # back to newest first
        reach = len({outlet(i["credit"]) for i in g})  # independent outlets, not feeds
        fresh = math.exp(-lead["age"] / 18)
        section = section_by_meaning(lead, items, {i["home"] for i in g if not i["signal"]})
        if section is None:  # no fingerprint: the headline's own words can still move it
            every = set(re.findall(r"[a-z0-9]+", lead["title"].lower()))
            section = next((s for s in KEYWORDS if every & KEYWORDS[s]), None) or lead["home"]
        # Meaning can't tell one country from another; the tagger's "where" label can. It is trusted one way
        # only (a small model calls too much "us"): "abroad" moves a story out of U.S. News, never into it.
        if section == "domestic" and any(where.get(i["id"]) == "abroad" for i in g):
            section = "international"
        out.append({**{k: x for k, x in lead.items() if k != "vec"}, "links": {l for i in g for l in (i["link"], i["via"]) if l},
                    "first": max(i["age"] for i in g), "reach": reach, "score": reach + 2 * fresh,
                    "also": also, "section": section})
    return sorted(out, key=lambda s: -s["score"])


def approved_ids():
    p = HERE / "approvals.txt"
    lines = [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []
    return {l.lstrip("*") for l in lines}, next((l[1:] for l in lines if l.startswith("*")), None)


def age_label(h):
    return f"{int(h * 60) or 1}m" if h < 1 else f"{int(h)}h" if h < 48 else f"{int(h // 24)}d"


def support(text):
    """A plain link to the Ko-fi page: no widget, no script."""
    return f'<a class="kofi" href="https://ko-fi.com/{html.escape(KOFI, True)}" rel="noreferrer">{html.escape(text)}</a>'


def link(href, text, extra=""):
    return f'<a href="{html.escape(href, True)}" rel="noreferrer"{extra}>{text}</a>'  # same tab: Back returns here


def line(s):
    e = html.escape
    meta = e(s["credit"]) + (f" +{s['reach'] - 1}" if s["reach"] > 1 else "") + " · " + age_label(s["age"])
    return ('<li>'
            f'{link(s["link"], f"{e(s["title"])} <span class=\"m\">{meta}</span>", f" data-id=\"{s["id"]}\"")}'
            + "</li>")


# The masthead's 80s terminal face (DEC VT320), fetched only for the letters it uses.
FONT = "https://fonts.googleapis.com/css2?family=VT323&amp;text=Lossless%20Press&amp;display=swap"
# Cloudflare Web Analytics: cookie-free visit counts. The token is public (it is in the page); empty turns it off.
BEACON = "e863079132244538a471b2ffb0852d1b"
# The public code, linked under "What is this?" so anyone can check how the page is ranked; empty hides the link.
SOURCE = "https://github.com/mswihart/lossless-press"
# Ko-fi page name (the part after ko-fi.com/); empty hides the support links.
KOFI = "losslesspress"
# The Ko-fi link at the right of the "What is this?" row: a pixel cup in the masthead's terminal style,
# its steam flickering; "Support" appears beside it on hover or keyboard focus.
CUP = ('<a class="cup" href="https://ko-fi.com/{0}" rel="noreferrer" title="Support Lossless Press on Ko-fi" '
       'aria-label="Support Lossless Press on Ko-fi"><span>Support</span>'
       '<svg viewBox="0 0 13 12" shape-rendering="crispEdges" fill="currentColor" aria-hidden="true">'
       '<g class="st"><rect x="4" y="0" width="1" height="1"/><rect x="5" y="1" width="1" height="1"/><rect x="4" y="2" width="1" height="1"/></g>'
       '<g class="st s2"><rect x="7" y="0" width="1" height="1"/><rect x="6" y="1" width="1" height="1"/><rect x="7" y="2" width="1" height="1"/></g>'
       '<rect x="1" y="4" width="10" height="1"/><rect x="1" y="5" width="1" height="4"/><rect x="10" y="5" width="1" height="4"/>'
       '<rect x="2" y="9" width="8" height="1"/><rect x="2" y="6" width="8" height="3" opacity=".35"/>'
       '<rect x="11" y="5" width="1" height="1"/><rect x="12" y="6" width="1" height="2"/><rect x="11" y="8" width="1" height="1"/>'
       '<rect x="0" y="11" width="13" height="1"/></svg></a>')

# The GitHub mark (GitHub's own Octicon, in the page's grey) at the far right of the "What is this?" row,
# beside the Ko-fi cup: the usual place a site points to its code.
GH = ('<a class="gh" href="{0}" rel="noreferrer" title="Read the code on GitHub" aria-label="Read the code on GitHub">'
      '<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 0c4.42 0 8 3.58 8 8a8.013 8.013 0 0 1-5.45 7.59'
      'c-.4.08-.55-.17-.55-.38 0-.27.01-1.13.01-2.2 0-.75-.25-1.23-.54-1.48 1.78-.2 3.65-.88 3.65-3.95 0-.88-.31-1.59-.82-2.15'
      '.08-.2.36-1.02-.08-2.12 0 0-.67-.22-2.2.82-.64-.18-1.32-.27-2-.27-.68 0-1.36.09-2 .27-1.53-1.03-2.2-.82-2.2-.82'
      '-.44 1.1-.16 1.92-.08 2.12-.51.56-.82 1.28-.82 2.15 0 3.06 1.86 3.75 3.64 3.95-.23.2-.44.55-.51 1.07-.46.21-1.61.55-2.33-.66'
      '-.15-.24-.6-.83-1.23-.82-.67.01-.27.38.01.53.34.19.73.9.82 1.13.16.45.68 1.31 2.69.94 0 .67.01 1.3.01 1.49'
      ' 0 .21-.15.45-.55.38A7.995 7.995 0 0 1 0 8c0-4.42 3.58-8 8-8Z"/></svg></a>')

# A Santa hat on the masthead's P through December, drawn on VT323's own grid: each bar is one font pixel row
# (.08em) high in half-pixel columns (.04em), pill-ended like the letters. Red body, ink brim and pom-pom.
FUR = ' class="f"'
HAT = ('<svg class="cap" viewBox="0 0 19 16" aria-hidden="true">'
       + "".join(f'<rect x="{x}" y="{y * 2}" width="{w}" height="2" rx=".5" ry="1"{FUR if f else ""}/>'
                 for x, y, w, f in ((7, 0, 6, 0), (5, 1, 10, 0), (4, 2, 12, 0), (4, 3, 8, 0), (14, 3, 3, 0), (3, 4, 8, 0),
                                    (15, 4, 3, 1), (3, 5, 9, 0), (14, 5, 5, 1), (2, 6, 10, 0), (15, 6, 3, 1), (1, 7, 12, 1)))
       + '</svg>')

WHO = ("Every two hours we read hundreds of news outlets and gather each story under one headline. "
       "The page leans toward substantive reporting and away from outrage, rumor and clickbait; "
       "each story is weighed by tens of thousands of traits. "
       "The editor chooses the main story and the order.")
MARKS = ("Tap the wave beside a story to mark it signal, tap again for noise. "
         "Everyone’s marks retune those leanings each update, so the page learns what readers find worth their time.")
CSS = """
/* One column, one monospace face. Black is on, grey is off. */
:root{--paper:#fff;--ink:#0a0a0a;--off:#8a8a8a;--rule:#e6e6e6;--sig:#0fa47a;--noi:#e8435a;--sigt:#0b7d5d;--noit:#cf2c45;
--mono:ui-monospace,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace;
--term:"VT323",var(--mono);color-scheme:light}
/* Dark mode is the same page inverted. */
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--paper:#0a0a0a;--ink:#fff;--off:#757575;--rule:#1a1a1a;--sig:#4ff0b8;--noi:#ff5c74;--sigt:#4ff0b8;--noit:#ff5c74;color-scheme:dark}}
:root[data-theme="dark"]{--paper:#0a0a0a;--ink:#fff;--off:#757575;--rule:#1a1a1a;--sig:#4ff0b8;--noi:#ff5c74;--sigt:#4ff0b8;--noit:#ff5c74;color-scheme:dark}
body{background:var(--paper);color:var(--ink);font:13px/1.5 var(--mono);-webkit-text-size-adjust:100%}
.w{max-width:34rem;margin:0 auto;padding-block:28px 48px;
padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px));
display:grid;gap:36px}
header{display:grid;gap:6px}
/* The name is set so its first and last letters meet the edges of the screen below it, at any width: "Lossless Press"
   is 5.345em of ink in VT323, with .0714em of blank before the L. */
header{container-type:inline-size;grid-template-columns:minmax(0,1fr)}
h1{font:400 calc(100cqw/5.345)/.85 var(--term);margin:0 -.06em 0 -.0714em;letter-spacing:-.01em;position:relative}
/* Now and then the masthead glitches: a canvas copy takes its place for about a second. */
h1.g{color:transparent}h1 canvas{position:absolute;left:0;top:-.2em;width:100%;height:calc(100% + .4em);pointer-events:none}
/* The December hat sits on the P, its brim on the letter's top row and its pom-pom over the r. */
.hat{position:relative;display:inline-block}.cap{position:absolute;left:-.0825em;top:-.32em;width:.76em;height:.64em;fill:var(--noi);overflow:visible}.cap .f{fill:var(--ink)}
.pre{grid-area:1/1;color:var(--off);font-size:11px;margin:0}
[hidden]{display:none!important}
/* The cycle's signal percent, with its waveform: static when the cycle is noisy, a clean wave when it is signal. */
.dial{display:grid;gap:8px;margin:0;color:var(--off);font-size:10px;letter-spacing:.04em;text-transform:uppercase}
.dial b{color:var(--ink);font-weight:400}.dial .ct{display:flex;justify-content:space-between;gap:12px;white-space:nowrap}
@media (max-width:400px){.dial{letter-spacing:.02em}}
/* The oscilloscope: a dark screen in both themes, as wide as the page, so it brings its own colours. */
.wave{display:block;width:100%;height:132px;min-width:0;border-radius:6px;background:#0a0b0a;
color:#fff;--off:#757575;--sig:#4ff0b8;--noi:#ff5c74;--halo:5}
@media (min-width:600px){.wave{height:150px}}
/* Tap the wave (or its percent) and the scope opens to its readout: what moved this cycle off an even 50,
   one channel per category, each a segmented bar either side of the centre line, signal right, noise left. */
.scope{display:grid}
button.dial{font:inherit;font-size:10px;color:var(--off);background:none;border:0;padding:0;margin:0;width:100%;text-align:left;
cursor:pointer;-webkit-tap-highlight-color:transparent;touch-action:manipulation}
.dial .x::after{content:" +"}.dial[aria-expanded="true"] .x::after{content:" \\2212"}
.dial:hover .ct,.dial[aria-expanded="true"] .ct{color:var(--ink)}
.dial:focus-visible{outline:1px solid var(--ink);outline-offset:4px}
.why{margin-top:14px;padding:14px 0 2px;border-top:1px solid var(--rule);font-variant-numeric:tabular-nums}
.wh{display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin:0 0 6px;color:var(--off);
font-size:10px;letter-spacing:.06em;text-transform:uppercase}
.eq{white-space:nowrap;letter-spacing:.02em}.eq em{font-style:normal}.eq b{color:var(--ink);font-weight:400}
.why ol{list-style:none;margin:0;padding:0;display:grid}
.why li{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr) 4.5ch;grid-template-rows:auto auto;column-gap:14px;
opacity:0;transform:translateY(3px);transition:opacity .4s,transform .4s cubic-bezier(.2,.7,.2,1);transition-delay:calc(var(--i) * 55ms)}
.why.on li{opacity:1;transform:none}
.wn{grid-area:1/1;padding-top:9px;font-size:10px;letter-spacing:.06em;text-transform:uppercase;color:var(--ink);
overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.why small{grid-area:2/1/3/2;padding-bottom:9px;font-size:10px;line-height:1.45;color:var(--off)}
.wv2{grid-area:1/3;padding-top:9px;font-size:11px;text-align:right;color:var(--ink)}
/* The bar's cell spans both lines of the row, so the dashed centre line runs unbroken down the readout. */
.wb{grid-area:1/2/3/3;position:relative;min-height:28px}
.wb::before{content:"";position:absolute;left:50%;top:0;bottom:0;border-left:1px dashed var(--off);opacity:.55}
.wb i{position:absolute;top:15px;height:7px;width:calc(var(--v,0) * 50%);
background:repeating-linear-gradient(90deg,currentColor 0 3px,transparent 3px 4px);
transform:scaleX(0);transition:transform .7s cubic-bezier(.2,.7,.2,1),width .3s;transition-delay:calc(var(--i) * 55ms + 120ms)}
.why.on .wb i{transform:scaleX(1)}
.wb.up i{left:calc(50% + 2px);transform-origin:left;color:var(--sig)}
.wb.dn i{right:calc(50% + 2px);transform-origin:right;color:var(--noi)}
.why li.lv{border-top:1px dashed var(--rule)}.why li.ee .wn{color:var(--off)}
/* Signal bars in mint, noise bars in watermelon, as on the story waves. In the dark they glow a little, like a phosphor trace. */
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]) .wb i{filter:drop-shadow(0 0 2px currentColor)}}
:root[data-theme="dark"] .wb i{filter:drop-shadow(0 0 2px currentColor)}
@media (prefers-reduced-motion:reduce){.why li,.wb i{transition:none}}
h2{font:inherit;font-size:17px;color:var(--off);margin:0 0 10px;letter-spacing:.04em}
ul{list-style:none;margin:0;padding:0;display:grid;gap:10px}
a{color:var(--ink);text-decoration:none;display:block;transition:transform .08s}
a:hover{text-decoration:underline;text-underline-offset:3px}
a:active{transform:translateY(1px) scale(.995)}
a:focus-visible{outline:1px solid var(--ink);outline-offset:3px}
.m{color:var(--off);font-size:11px;white-space:nowrap}
.b a{font-size:clamp(23px,6.6vw,30px);line-height:1.2;font-weight:700;text-transform:uppercase;text-wrap:balance}
.b .m{display:block;margin-top:6px;text-transform:none;font-weight:400}
section+section{border-top:1px solid var(--rule);padding-top:24px}
footer{color:var(--off);font-size:10px}
/* "What is this?" under the masthead: one grey line, closed; it opens to what the page is and how it works. */
.intro,.how{color:var(--off);font-size:11px;letter-spacing:.04em;text-transform:uppercase}
.intro summary,.how summary{cursor:pointer;width:max-content;list-style:none}
.intro summary::-webkit-details-marker,.how summary::-webkit-details-marker{display:none}
.intro>summary::after,.how>summary::after{content:" +"}.intro[open]>summary::after,.how[open]>summary::after{content:" \\2212"}
.intro>summary:hover,.intro[open]>summary,.how>summary:hover,.how[open]>summary{color:var(--ink)}
.intro>div{display:grid;gap:8px;margin-top:10px;max-width:60ch;text-transform:none;letter-spacing:0}
.intro>div>p{margin:0 0 2px;color:var(--ink);font-size:12px;line-height:1.6}
.intro{grid-row:2;grid-column:1}
.ends{grid-row:2;grid-column:1;justify-self:end;align-self:start;display:flex;align-items:center;gap:12px}
.gh{display:block;color:var(--off);opacity:.75}.gh:hover,.gh:focus-visible{opacity:1}.gh:hover,.gh:focus-visible{color:var(--ink)}.gh svg{display:block;width:13px;height:13px}
.cup{display:flex;align-items:center;gap:6px;margin-top:0;
color:var(--off);font-size:11px;letter-spacing:.04em;text-transform:uppercase}
.cup:hover,.cup:focus-visible{color:var(--ink);text-decoration:none}
.cup svg{display:block;width:13px;height:12px}.cup span{opacity:0;transition:opacity .15s}.cup:hover span,.cup:focus-visible span{opacity:1}
.cup .st{animation:steam 1.6s steps(1) infinite}.cup .s2{animation-delay:.8s}@keyframes steam{50%{opacity:0}}
@media (prefers-reduced-motion:reduce){.cup .st{animation:none}}
a.kofi{display:inline;text-decoration:underline;text-underline-offset:3px}footer a.kofi{color:var(--off)}footer a.kofi:hover{color:var(--ink)}a.src{display:inline;text-decoration:underline;text-underline-offset:3px}
.how p{margin:6px 0 0;font-size:11px;line-height:1.6;letter-spacing:0;text-transform:none}
/* Each story's wave: Lossless's mark, gently alive. It tunes in as it scrolls into view and rings when tapped. */
section>ul>li{display:grid;grid-template-columns:minmax(0,1fr) auto;column-gap:14px}
.wv{grid-area:1/2;align-self:start;box-sizing:content-box;width:40px;height:20px;padding:12px 10px;margin:-11px -10px -12px;
border:0;background:none;cursor:pointer;color:var(--off);transition:color .25s,transform .12s;
touch-action:manipulation;-webkit-tap-highlight-color:transparent}
.wv canvas{display:block;width:100%;height:100%}
.wv:hover,.wv.ask{color:var(--ink)}
/* A reader's own marks in colour: mint for signal, watermelon for noise (the dial's readout uses the same two). */
.wv[data-mark="signal"]{color:var(--sig)}.wv[data-mark="noise"]{color:var(--noi)}
.wv:focus-visible{outline:1px solid var(--ink);outline-offset:-6px}
a[data-mark="noise"]{color:var(--off)}  /* a story the reader marked noise goes grey */
.wv:active{transform:scale(.92)}
/* A tapped wave answers: the word it now means sits under it for a moment (--sigt and --noit are its colours, dark enough to read). */
.wv{position:relative}.wv i{position:absolute;left:0;right:0;top:32px;font:11px/16px var(--mono);text-align:center;
white-space:nowrap;color:var(--off);pointer-events:none;animation:say .3s}
.wv[data-mark="signal"] i{color:var(--sigt)}.wv[data-mark="noise"] i{color:var(--noit)}@keyframes say{from{opacity:0;transform:translateY(-3px)}}
/* Back from a story, the page asks about it once, right under its headline. */
.q{grid-column:1/-1;display:flex;gap:8px;align-items:center;min-height:44px;margin-top:8px;-webkit-backface-visibility:hidden;backface-visibility:hidden;animation:say .3s}
.q button{flex:1;max-width:110px;min-height:44px;font:inherit;font-size:12px;background:none;border:1px solid;cursor:pointer;touch-action:manipulation;
-webkit-tap-highlight-color:transparent}.q [data-v="signal"]{color:var(--sigt)}.q [data-v="noise"]{color:var(--noit)}
.q button:hover{background:var(--rule)}.q button:focus-visible{outline:1px solid var(--ink);outline-offset:2px}
@media (prefers-reduced-motion:reduce){.wv i,.q{animation:none}}
.b>ul>li{grid-template-columns:minmax(0,1fr)}  /* the main headline stands alone, no wave */
/* Long-press a headline and it turns over like a card; its back holds signal, noise, share and back. */
a[data-id]{-webkit-touch-callout:none;-webkit-user-select:none;user-select:none}
section>ul{perspective:1200px}
section>ul>li{transform-style:preserve-3d;transition:transform .45s cubic-bezier(.2,.7,.2,1)}
section>ul>li>a,.bk{grid-area:1/1;-webkit-backface-visibility:hidden;backface-visibility:hidden}
.wv{-webkit-backface-visibility:hidden;backface-visibility:hidden}
.bk{grid-column:1/-1}
section>ul>li.f{transform:rotateX(180deg)}
section>ul>li.f>a,section>ul>li.f>.wv,section>ul>li:not(.f)>.bk{pointer-events:none}
.bk{transform:rotateX(180deg);display:grid;align-content:center;padding:12px;border:1px solid var(--ink);background:var(--paper)}
.k{display:flex;gap:6px}
.k button{flex:1;font:inherit;font-size:11px;letter-spacing:.04em;text-transform:uppercase;color:var(--ink);background:none;
border:1px solid var(--ink);padding:11px 0;cursor:pointer;transition:transform .08s}
.k button:active{transform:translateY(1px) scale(.98)}
.k button[aria-pressed="true"]{background:var(--ink);color:var(--paper)}
.k button[data-v="signal"][aria-pressed="true"]{background:var(--sig);border-color:var(--sig)}
.k button[data-v="noise"][aria-pressed="true"]{background:var(--noi);border-color:var(--noi)}
@media (prefers-reduced-motion:reduce){a,.wv,.k button,section>ul>li{transition:none}a:active,.wv:active,.k button:active{transform:none}}
"""


# The page's one script: the waves, the live percent, the next-cycle time, refresh on return, and the masthead glitch.
JS = """(()=>{
const sw=document.createElement("label");sw.hidden=true;sw.innerHTML='<input type="checkbox" switch>';document.body.append(sw);
const tick=()=>{try{navigator.vibrate&&navigator.vibrate(10)}catch(e){}sw.click()};
const still=matchMedia("(prefers-reduced-motion: reduce)");
// Readers' marks: tap a wave for signal, again for noise, again to clear. Kept in this browser and sent to the vote
// endpoint (worker/index.js); each rebuild, learn.py lets everyone's marks nudge the ranking and the cycle's signal.
const K="lp-marks",KEEP=7776e6,now=Date.now();let marks={};try{marks=JSON.parse(localStorage.getItem(K))||{}}catch(e){}
for(const k in marks){const m=marks[k];if(!m||!m.v||now-m.t>KEEP)delete marks[k]}
const api=!window.claude&&location.protocol==="https:"?"/api/vote":null;
const save=id=>{try{localStorage.setItem(K,JSON.stringify(marks))}catch(e){}
 if(api){const m=marks[id];return fetch(api,{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({id,v:m?m.v:""}),keepalive:true}).catch(()=>{})}};
const NEXT={"":"signal",signal:"noise",noise:""},
 SAY={"":"Mark signal","signal":"Marked signal. Tap to mark noise","noise":"Marked noise. Tap to clear"};
const paint=w=>{const m=(marks[w.id]||{}).v||"";w.m=m;
 for(const n of[w.link,w.b])if(m)n.dataset.mark=m;else delete n.dataset.mark;w.b.setAttribute("aria-label",SAY[m])};
// The percent under the masthead, live: everyone's marks since this page was built nudge it, at most 5 points either
// way, until the next rebuild folds them into the real figure. A reader's own tap moves it at once.
const dial=document.querySelector(".dial b"),dwv=document.querySelector(".dial .wave"),
 BUILT=Date.parse(document.querySelector("main").dataset.built)||now,BASE=+dwv.dataset.p*100;
let cnt={s:0,n:0},shown=Math.round(BASE),tt=0;
const side=v=>v==="signal"?"s":"n";
const show=()=>{const goal=Math.max(0,Math.min(100,Math.round(BASE+5*(cnt.s-cnt.n)/(cnt.s+cnt.n+4))));clearInterval(tt);
 tt=setInterval(()=>{if(shown===goal)return clearInterval(tt);shown+=Math.sign(goal-shown);
  dial.textContent=shown+"%";dwv.dataset.p=shown/100;readout()},still.matches?0:90)};
// The readout under the dial follows the live percent: its sum, and a row for marks since this update.
const why=document.getElementById("why"),db=document.querySelector("button.dial"),
 sg=v=>(v<0?"\u2212":"+")+Math.abs(v).toFixed(1);
const readout=()=>{if(!why)return;const d=shown-Math.round(BASE),lv=why.querySelector(".lv"),top=+why.querySelector("ol").dataset.top||1;
 why.querySelector(".wp").textContent=shown+"%";
 lv.hidden=!d;if(d){const b=lv.querySelector(".wb");b.className="wb "+(d>0?"up":"dn");
  b.firstChild.style.setProperty("--v",Math.min(1,Math.abs(d)/top));lv.querySelector(".wv2").textContent=sg(d)}};
{const t=why&&why.querySelector("time");if(t)t.textContent=new Intl.DateTimeFormat("en-US",{timeZone:"America/New_York",
 hour:"numeric",minute:"2-digit",timeZoneName:"short"}).format(new Date(t.getAttribute("datetime")))}
if(why)db.addEventListener("click",()=>{const open=why.hidden;why.hidden=!open;db.setAttribute("aria-expanded",open);tick();
 if(open)requestAnimationFrame(()=>requestAnimationFrame(()=>why.classList.add("on")));else why.classList.remove("on")});
const mine=()=>{const c={s:0,n:0};for(const k in marks)if(marks[k].t>BUILT)c[side(marks[k].v)]++;return c};
const pull=fresh=>{if(!api){cnt=mine();return show()}
 fetch("/api/pulse?since="+BUILT,fresh?{cache:"no-store"}:{}).then(r=>r.json())
  .then(j=>{if(j&&typeof j.s==="number"){cnt=j;show()}}).catch(()=>{})};
const nudge=(was,is)=>{if(was&&was.t>BUILT)cnt[side(was.v)]=Math.max(0,cnt[side(was.v)]-1);if(is)cnt[side(is.v)]++;show()};
pull();setInterval(()=>{if(!document.hidden)pull()},3e4);document.addEventListener("visibilitychange",()=>{if(!document.hidden)pull()});
// The waves: Lossless's mark beside each story, gently alive. Each eases toward its target, so every change glides:
// tuning in as it scrolls into view, brightening on hover, and the ring that runs through it when tapped.
const W=new Map(),vis=new Set();
const goal=w=>{if(!w.on)return[.12,0];const h=w.hov?.15:0;if(w.ask&&!w.m)return[.95,1];return w.m==="signal"?[.75+h,1]:w.m==="noise"?[.22+h,0]:[.55+h,1]};
const draw=w=>{const c=w.c,cw=c.clientWidth,ch=c.clientHeight;if(!cw)return false;const d=devicePixelRatio||1,x=w.x,calm=still.matches;
 if(c.width!==Math.round(cw*d)){c.width=Math.round(cw*d);c.height=Math.round(ch*d)}
 const[tA,tC]=goal(w),k=calm?1:.13;w.a+=(tA-w.a)*k;w.cl+=(tC-w.cl)*k;w.u=Math.max(0,w.u-(calm?1:.045));
 if(!calm)w.ph+=.1;
 w.b.classList.toggle("ask",w.ask&&!w.m);const col=getComputedStyle(w.b).color,mid=ch/2,room=mid-2.5,cyc=cw/(Math.PI*3.5),fl=Math.floor(w.ph*5);
 x.setTransform(d,0,0,d,0,0);x.clearRect(0,0,cw,ch);x.strokeStyle=col;x.lineJoin=x.lineCap="round";
 x.lineWidth=w.m==="signal"?1.6:1.3;x.shadowColor=col;x.shadowBlur=w.hov||w.m==="signal"||w.u>0?2+7*w.u:0;x.beginPath();
 for(let i=0;i<=cw;i+=1.5){const r=Math.sin(i*12.9898+fl*78.233)*43758.5453,n=(r-Math.floor(r))*2-1,sn=Math.sin(i/cyc-w.ph),
  q=i/cw-(1-w.u),ring=w.u*Math.exp(-q*q/.012)*Math.sin(i/2.2);
  const y=Math.max(-1,Math.min(1,(w.cl*sn+(1-w.cl)*n)*w.a+ring*.8));i?x.lineTo(i,mid+room*y):x.moveTo(i,mid+room*y)}
 x.stroke();return Math.abs(tA-w.a)+Math.abs(tC-w.cl)>.01||w.u>0};
let lt=0,on=false;
const loop=t=>{if(!vis.size){on=false;return}if(t-lt>=40){lt=t;let moving=false;for(const w of vis)moving=draw(w)||moving;
 if(still.matches&&!moving){on=false;return}}requestAnimationFrame(loop)};
const kick=()=>{if(!on){on=true;requestAnimationFrame(loop)}};
const io=new IntersectionObserver(es=>{let n=0;for(const e of es){const w=W.get(e.target);if(!w)continue;
 if(e.isIntersecting){vis.add(w);if(!w.on)setTimeout(()=>{w.on=true;kick()},still.matches?0:120+70*n++)}else vis.delete(w)}kick()});
// Set a story's mark ("" clears it), from its wave or its card: save, send, repaint, nudge the live percent.
const L=new Map();
// The wave answers with its word for a moment, and the ring runs on through the masthead's wave, whose percent it moves:
// mint for a signal mark, watermelon for noise, plain when a mark is cleared.
let ring=0,hue="";
const say=(w,t)=>{clearTimeout(w.st);w.b.querySelector("i")?.remove();const i=document.createElement("i");i.textContent=t;i.setAttribute("aria-hidden","true");
 w.b.append(i);w.st=setTimeout(()=>i.remove(),2600)};
// The question under the story just read, if one is showing; hush() takes it away.
let q=null;
const hush=()=>{if(!q)return;q.row.remove();const w=L.get(q.a);if(w)w.ask=false;q=null;try{sessionStorage.removeItem("lp-read")}catch(e){}};
const mark=(a,v)=>{const id=a.dataset.id,was=marks[id];if(v)marks[id]={v,t:Date.now()};else delete marks[id];
 const sent=save(id),w=L.get(a);if(q&&q.a===a)hush();if(!still.matches){ring=1;hue=v==="signal"?"--sig":v==="noise"?"--noi":""}if(w){paint(w);w.u=1;say(w,v||"clear");kick()}else if(v)a.dataset.mark=v;else delete a.dataset.mark;
 tick();nudge(was,marks[id]);if(sent)sent.then(()=>pull(true))};
document.querySelectorAll("section:not(.b) a[data-id]").forEach(a=>{const b=document.createElement("button"),c=document.createElement("canvas");
 b.type="button";b.className="wv";b.append(c);a.after(b);
 const w={id:a.dataset.id,link:a,b,c,x:c.getContext("2d"),a:.12,cl:0,ph:Math.random()*9,u:0,hov:false,on:false,m:""};
 w.ask=false;W.set(b,w);L.set(a,w);io.observe(b);paint(w);
 b.addEventListener("click",()=>mark(a,NEXT[w.m]));
 b.addEventListener("pointerenter",()=>{w.hov=true;kick()});b.addEventListener("pointerleave",()=>{w.hov=false;kick()})});
{const a=document.querySelector(".b a[data-id]"),m=a&&marks[a.dataset.id];if(m)a.dataset.mark=m.v}
// Long-press a headline (or right-click it, or press "m" on it) and its card turns over: signal, noise, share, back.
{const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text)n.textContent=text;return n};
 let cur=null,timer,fired=false,sx=0,sy=0;
 const close=()=>{if(!cur)return;const a=cur,li=a.parentElement,bk=li.querySelector(".bk");cur=null;
  li.classList.remove("f");a.focus({preventScroll:true});
  if(still.matches)bk.remove();else li.addEventListener("transitionend",()=>{if(!li.classList.contains("f"))bk.remove()},{once:true})};
 const open=a=>{if(cur===a)return;close();cur=a;const li=a.parentElement;li.querySelectorAll(".bk").forEach(n=>n.remove());
  const bk=el("div","bk"),k=el("div","k");bk.setAttribute("role","group");bk.setAttribute("aria-label","Options for this headline");
  for(const m of["signal","noise"]){const b=el("button","",m);b.type="button";b.dataset.v=m;b.setAttribute("aria-pressed",(marks[a.dataset.id]||{}).v===m);
   b.addEventListener("click",()=>{mark(a,(marks[a.dataset.id]||{}).v===m?"":m);close()});k.append(b)}
  const s=el("button","","share"),r=el("button","","back");s.type=r.type="button";
  s.addEventListener("click",async()=>{const t=a.firstChild.textContent.trim();try{await navigator.share({title:t,url:a.href});close()}catch(err){
   if(err&&err.name==="AbortError")return;try{await navigator.clipboard.writeText(t+" "+a.href);s.textContent="copied"}catch(e){s.textContent="can't copy"}}});
  r.addEventListener("click",close);k.append(s,r);bk.append(k);
  li.append(bk);requestAnimationFrame(()=>requestAnimationFrame(()=>li.classList.add("f")));k.firstChild.focus({preventScroll:true})};
 const stop=()=>clearTimeout(timer);
 document.addEventListener("pointerdown",e=>{const a=e.target.closest("a[data-id]");if(!a||e.button>0)return;
  fired=false;sx=e.clientX;sy=e.clientY;timer=setTimeout(()=>{fired=true;tick();open(a)},450)});
 ["pointerup","pointercancel","scroll"].forEach(n=>addEventListener(n,stop,true));
 addEventListener("pointermove",e=>{if(Math.hypot(e.clientX-sx,e.clientY-sy)>10)stop()},true);
 document.addEventListener("click",e=>{if(fired&&e.target.closest("a[data-id]")){e.preventDefault();e.stopPropagation();fired=false}},true);
 document.addEventListener("click",e=>{if(cur&&!e.target.closest(".bk"))close()});
 document.addEventListener("contextmenu",e=>{const a=e.target.closest("a[data-id]");if(a){e.preventDefault();stop();open(a)}});
 document.addEventListener("keydown",e=>{const a=document.activeElement;if(e.key==="Escape")close();else if(e.key==="m"&&a&&a.matches("a[data-id]"))open(a)})}
// Back from a story is when a reader has a view of it, so the page asks then: signal or noise, under that headline. It asks
// once per story read, only after a few seconds away, and never about a story already marked. The story read is kept for this tab
// alone, so the question survives the page being loaded again on the way back.
{const R="lp-read",get=()=>{try{return JSON.parse(sessionStorage.getItem(R))}catch(e){return null}},
  put=r=>{try{sessionStorage.setItem(R,JSON.stringify(r))}catch(e){}};
 document.addEventListener("click",e=>{const a=e.target.closest("a[data-id]");if(!a||e.defaultPrevented)return;
  hush();put({id:a.dataset.id,t:Date.now()})});
 const ask=()=>{const r=get(),t=Date.now();if(document.hidden||q||!r||t-r.t<3e3||t-r.t>72e5||(r.a&&t-r.a>3e4)||marks[r.id])return;
  const a=[...document.querySelectorAll("a[data-id]")].find(n=>n.dataset.id===r.id);if(!a)return;
  const row=document.createElement("div");row.className="q";row.setAttribute("role","group");row.setAttribute("aria-label","Was this story signal or noise?");
  for(const v of["signal","noise"]){const b=document.createElement("button");b.type="button";b.dataset.v=v;b.textContent=v;
   b.addEventListener("click",()=>{const w=L.get(a);mark(a,v);(w?w.b:a).focus({preventScroll:true})});row.append(b)}
  a.parentElement.append(row);q={a,row};put({...r,a:r.a||t});const w=L.get(a);if(w){w.ask=true;kick()}};
 addEventListener("pageshow",ask);addEventListener("focus",ask);document.addEventListener("visibilitychange",ask)}
// When the next cycle should be live, in New York time: rebuilds start at :07 past each even UTC hour
// (.github/workflows/rebuild.yml) and are published a few minutes later, so this shows :15.
{const nx=document.querySelector(".nx"),nb=document.querySelector(".next");if(nx&&nb){const P=72e5,OFF=9e5;
 const fm=new Intl.DateTimeFormat("en-US",{timeZone:"America/New_York",hour:"numeric",minute:"2-digit",timeZoneName:"short"});
 const set=()=>{nb.textContent=fm.format(Math.ceil((Date.now()-OFF)/P)*P+OFF)};set();nx.hidden=false;setInterval(set,3e4)}}
// Coming back to the page (home-screen app or a background tab): if a newer cycle has been published since it
// loaded, reload so the reader sees it. iPhone home-screen apps have no pull-to-refresh, so this is the refresh.
{const built=document.querySelector("main").dataset.built;let at=Date.now();
 const fresh=async()=>{if(window.claude||document.hidden||Date.now()-at<6e4)return;at=Date.now();
  try{const t=await(await fetch("/",{cache:"no-store"})).text(),m=t.match(/data-built="([^"]+)"/);
   if(m&&built&&m[1]!==built)location.reload()}catch(e){}};
 document.addEventListener("visibilitychange",fresh);addEventListener("pageshow",e=>{if(e.persisted)fresh()})}
const cv=document.querySelector(".wave"),cx=cv.getContext("2d");let ph=0,last=0,seen=true;
// The masthead's oscilloscope is drawn like a real one's screen, by a small shader: a beam sweeps left to right, the
// phosphor holds what it drew for a moment, the hottest part of the line burns nearly white, and it all glows. Where the
// browser can't run the shader, the plain wave below is drawn instead.
const VERT="attribute vec2 a;varying vec2 v;void main(){v=a*.5+.5;gl_Position=vec4(a,0,1);}",
 FADE="precision mediump float;varying vec2 v;uniform sampler2D now,was;uniform float keep;void main(){gl_FragColor=vec4(max(texture2D(now,v).rgb,texture2D(was,v).rgb*keep-.004),1.);}",
 BLUR=`precision mediump float;varying vec2 v;uniform sampler2D now;uniform vec2 dir;
vec3 at(float d){return texture2D(now,v+dir*d).rgb+texture2D(now,v-dir*d).rgb;}
void main(){gl_FragColor=vec4(texture2D(now,v).rgb*.1964+at(1.411)*.2969+at(3.294)*.0945+at(5.176)*.0104,1.);}`,
 GLASS=`precision mediump float;varying vec2 v;uniform sampler2D now,near,wide;
void main(){vec2 c=v*2.-1.;vec3 k=texture2D(now,v).rgb;float m=max(k.r,max(k.g,k.b)),red=step(k.g,k.r);
vec3 col=mix(k,vec3(m),mix(.8,.38,red)*smoothstep(.25,.95,m))+texture2D(near,v).rgb+texture2D(wide,v).rgb*1.4*smoothstep(0.,.3,.5-abs(v.y-.5));
vec3 g=mix(vec3(.105,.118,.104),vec3(.036,.041,.037),smoothstep(0.,1.1,dot(c,c)));
vec2 q=(c-vec2(.74,.5))*mat2(.93,-.36,.36,.93);g+=vec3(.08)*(1.-smoothstep(0.,1.,length(q/vec2(.2,.42))));
gl_FragColor=vec4(1.-(1.-g)*(1.-min(col,1.)),1.);}`;
const gc=document.createElement("canvas"),sc=document.createElement("canvas"),sx=sc.getContext("2d");let scope=null,head=0;
const setup=()=>{const gl=gc.getContext("webgl",{alpha:false,antialias:false});if(!gl)return null;
 const prog=f=>{const p=gl.createProgram();for(const[t,c]of[[gl.VERTEX_SHADER,VERT],[gl.FRAGMENT_SHADER,f]]){const o=gl.createShader(t);
   gl.shaderSource(o,c);gl.compileShader(o);gl.attachShader(p,o)}
  gl.bindAttribLocation(p,0,"a");gl.linkProgram(p);if(!gl.getProgramParameter(p,gl.LINK_STATUS))throw Error("shader");
  const at={};return{p,u:n=>n in at?at[n]:at[n]=gl.getUniformLocation(p,n)}};
 const tex=()=>{const t=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,t);for(const[k,v]of[[gl.TEXTURE_MIN_FILTER,gl.LINEAR],
  [gl.TEXTURE_MAG_FILTER,gl.LINEAR],[gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE],[gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE]])gl.texParameteri(gl.TEXTURE_2D,k,v);return t};
 const pane=(w,h)=>{w=Math.max(8,Math.round(w));h=Math.max(8,Math.round(h));const t=tex(),f=gl.createFramebuffer();
  gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,w,h,0,gl.RGBA,gl.UNSIGNED_BYTE,null);gl.bindFramebuffer(gl.FRAMEBUFFER,f);
  gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,t,0);gl.clearColor(0,0,0,1);gl.clear(gl.COLOR_BUFFER_BIT);return{t,f,w,h}};
 const F=prog(FADE),B=prog(BLUR),G=prog(GLASS);gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());
 gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);gl.enableVertexAttribArray(0);gl.vertexAttribPointer(0,2,gl.FLOAT,false,0,0);
 gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,true);const src=tex();let P=[];
 const bind=(i,t)=>{gl.activeTexture(gl.TEXTURE0+i);gl.bindTexture(gl.TEXTURE_2D,t)};
 const to=o=>{gl.bindFramebuffer(gl.FRAMEBUFFER,o?o.f:null);gl.viewport(0,0,o?o.w:gc.width,o?o.h:gc.height);gl.drawArrays(gl.TRIANGLES,0,3)};
 const blur=(a,b,x,y)=>{bind(0,a.t);gl.uniform2f(B.u("dir"),x/b.w,y/b.h);to(b)};
 // P: the phosphor now and a moment ago, then the halo (two panes) and the wide bloom (two, a quarter the size).
 return{draw(w,h,keep){gl.activeTexture(gl.TEXTURE0);
  if(!P.length||P[0].w!==gc.width||P[0].h!==gc.height){P.forEach(o=>{gl.deleteTexture(o.t);gl.deleteFramebuffer(o.f)});
   P=[pane(gc.width,gc.height),pane(gc.width,gc.height),pane(w,h),pane(w,h),pane(w/4,h/4),pane(w/4,h/4)]}
  bind(0,src);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,sc);
  [P[0],P[1]]=[P[1],P[0]];bind(1,P[1].t);gl.useProgram(F.p);gl.uniform1i(F.u("now"),0);gl.uniform1i(F.u("was"),1);gl.uniform1f(F.u("keep"),keep);to(P[0]);
  gl.useProgram(B.p);gl.uniform1i(B.u("now"),0);blur(P[0],P[2],1.3,0);blur(P[2],P[3],0,1.3);
  blur(P[3],P[4],1.5,0);blur(P[4],P[5],0,1.5);blur(P[5],P[4],1.5,0);blur(P[4],P[5],0,1.5);
  bind(0,P[0].t);bind(1,P[3].t);bind(2,P[5].t);gl.useProgram(G.p);["now","near","wide"].forEach((n,i)=>gl.uniform1i(G.u(n),i));to(null)}}};
const start=()=>{try{scope=setup()}catch(e){scope=null}gc.hidden=!scope;cv.hidden=!!scope};
gc.className="wave";gc.setAttribute("aria-hidden","true");cv.after(gc);start();
gc.addEventListener("webglcontextlost",e=>{e.preventDefault();scope=null;gc.hidden=true;cv.hidden=false});gc.addEventListener("webglcontextrestored",start);
// A noisy cycle makes the line unsteady: smooth noise that drifts, not scratches.
const rnd=n=>{const r=Math.sin(n*127.1)*43758.5453;return(r-Math.floor(r))*2-1},
 rough=(x,t)=>{const i=Math.floor(x),u=x-i,e=u*u*(3-2*u),k=Math.floor(t),z=t-k,f=s=>rnd(i+s)*(1-e)+rnd(i+1+s)*e;return f(k*57)*(1-z)+f((k+1)*57)*z};
const beam=(t,w,h,p)=>{const d=Math.min(2,devicePixelRatio||1),calm=still.matches,W=Math.round(w*d),H=Math.round(h*d);
 for(const c of[sc,gc])if(c.width!==W||c.height!==H){c.width=W;c.height=H}
 if(!calm){ph+=.066;head=(head+.016)%1.12}ring=Math.max(0,ring-.034);
 sx.setTransform(d,0,0,d,0,0);sx.fillStyle="#000";sx.fillRect(0,0,w,h);sx.lineCap="square";
 // The baseline and its tick marks.
 sx.strokeStyle="rgba(74,222,146,.42)";sx.lineWidth=1.6;sx.beginPath();sx.moveTo(0,h/2);sx.lineTo(w,h/2);sx.stroke();
 sx.strokeStyle="rgba(74,222,146,.3)";sx.lineWidth=1;sx.beginPath();
 for(let i=-Math.floor(w/12);i<=w/12;i++){const x=w/2+i*6,a=i%5?2.5:4;sx.moveTo(x,h/2-a);sx.lineTo(x,h/2+a)}sx.stroke();
 // The line is drawn in square cells, like the letters of the name above it, and a noisier cycle shakes more of them.
 const n=Math.max(2,Math.round(w/130)),snap=v=>h/2+Math.round((v-h/2)/n)*n,pts=[],hot=[];
 for(let x=0;x<=w;x+=n){const g=x/w-ring,k=ring?.6*Math.exp(-g*g/.008)*Math.sin(x/2.4):0,
  q=[x,snap(h/2+h*.44*Math.max(-1,Math.min(1,p*.85*Math.sin(x/13-ph)+(1-p)*(1-p)*(.35*rough(x/8,calm?0:t/170)+(calm?0:.8*(Math.random()-.5)))+k)))];
  pts.push(q);if(k&&hue&&Math.abs(g)<.17)hot.push(q)}
 const trace=(q,c)=>{sx.strokeStyle=c;sx.lineWidth=n;sx.beginPath();
  q.forEach((v,i)=>{if(!i)return sx.moveTo(v[0],v[1]);sx.lineTo(v[0],q[i-1][1]);sx.lineTo(v[0],v[1])});sx.stroke()};
 // Brightest where the beam has just passed, with its hot head in front.
 if(calm)trace(pts,"rgb(74,222,146)");
 else{for(let i=0;i<pts.length-1;i+=4){let b=head-pts[i][0]/w;if(b<0)b+=1.12;const a=.62+.38*Math.exp(-b*2.6);
   trace(pts.slice(i,i+5),"rgb("+[74,222,146].map(c=>Math.round(c*a))+")")}
  if(head<=1){const e=Math.round(head*(pts.length-1));trace(pts.slice(Math.max(0,e-6),e+1),"#dfffee")}}
 if(hot.length)trace(hot,hue==="--sig"?"rgb(110,255,190)":"rgb(255,70,92)");
 scope.draw(w,h,calm?0:.84)};
const wave=t=>{if(t-last<40&&t)return;last=t;if(scope)return gc.clientWidth?beam(t,gc.clientWidth,gc.clientHeight,+cv.dataset.p):0;const w=cv.clientWidth,h=cv.clientHeight,d=devicePixelRatio||1,p=+cv.dataset.p;
 if(cv.width!==Math.round(w*d)){cv.width=Math.round(w*d);cv.height=Math.round(h*d)}
 cx.setTransform(d,0,0,d,0,0);cx.clearRect(0,0,w,h);
 // An oscilloscope's centre line, dashed and grey, under the wave (as on the link-preview card).
 cx.strokeStyle=getComputedStyle(cv).getPropertyValue("--off");cx.lineWidth=1;cx.setLineDash([4,4]);
 cx.beginPath();cx.moveTo(0,Math.round(h/2)+.5);cx.lineTo(w,Math.round(h/2)+.5);cx.stroke();cx.setLineDash([]);
 // The trace has a faint green glow behind it, like an old scope's phosphor.
 const css=getComputedStyle(cv);cx.shadowBlur=d*(+css.getPropertyValue("--halo")||0);cx.shadowColor=css.getPropertyValue("--sig");
 cx.strokeStyle=css.color;cx.lineWidth=1.25;cx.lineJoin="round";
 const near=[];cx.beginPath();ph+=.12;ring=Math.max(0,ring-.03);for(let x=0;x<=w;x+=2){const g=x/w-ring,k=ring?.6*Math.exp(-g*g/.008)*Math.sin(x/2.4):0,
  y=h/2+(h/2-2)*Math.max(-1,Math.min(1,p*.85*Math.sin(x/11-ph)+.5*(1-p)*(1-p)*(Math.random()*2-1)+k));if(k&&Math.abs(g)<.17)near.push([x,y]);x?cx.lineTo(x,y):cx.moveTo(x,y)}cx.stroke();
 if(hue&&near.length){cx.strokeStyle=cx.shadowColor=css.getPropertyValue(hue);cx.lineWidth=1.6;cx.beginPath();
  near.forEach((q,i)=>i?cx.lineTo(q[0],q[1]):cx.moveTo(q[0],q[1]));cx.stroke()}
 cx.shadowBlur=0};
const run=t=>{if(!seen||still.matches)return;wave(t);requestAnimationFrame(run)};
new IntersectionObserver(([e])=>{const was=seen;seen=e.isIntersecting;if(seen&&!was)requestAnimationFrame(run)}).observe(db||cv.parentElement);
wave(0);requestAnimationFrame(run);
// The masthead glitch, every 8 to 14 seconds while it is on screen, in four beats: a one-frame flicker,
// bands of the word tear sideways over a faint echo, blocks scramble and a scanline drops, then a cursor
// sweeps left to right and repairs it. The real text stays in the page; it only hides while a copy plays.
{const h=document.querySelector("h1"),T=1400,STEP=55,TXT="Lossless Press";let c=null;
const rng=s=>()=>{s|=0;s=s+0x6D2B79F5|0;let t=Math.imul(s^s>>>15,1|s);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296};
const play=done=>{const fs=parseFloat(getComputedStyle(h).fontSize),L=h.clientHeight,d=devicePixelRatio||1,pad=.2*fs;
 if(L>fs*1.2)return done();
 if(!c){c=document.createElement("canvas");c.setAttribute("aria-hidden","true");h.append(c)}
 c.width=Math.round(h.clientWidth*d);c.height=Math.round((L+2*pad)*d);
 const W=c.width,H=c.height,x=c.getContext("2d"),src=document.createElement("canvas"),s=src.getContext("2d");
 src.width=W;src.height=H;s.font="400 "+fs*d+"px VT323";if("letterSpacing" in s)s.letterSpacing=-.01*fs*d+"px";
 s.fillStyle=getComputedStyle(document.documentElement).getPropertyValue("--ink").trim()||"#0a0a0a";
 const m=s.measureText(TXT),A=m.fontBoundingBoxAscent,D=m.fontBoundingBoxDescent;
 s.fillText(TXT,0,A?pad*d+(L*d-A-D)/2+A:H*.72);
 const r=rng(Date.now()),b=Math.max(2,Math.round(fs*d/13)),rows=Math.ceil(H/b),cols=Math.ceil(W/b);
 const bands=Array.from({length:2+r()*3|0},()=>({y:r()*rows|0,h:1+r()*3|0,s:(r()<.5?-1:1)*(2+r()*6)}));
 const echo=(r()<.5?-1:1)*(2+r()*3|0),t0=performance.now();
 const blit=(sx,sy,w,hh,dx,dy)=>{x.clearRect(dx,dy,w,hh);x.drawImage(src,sx,sy,w,hh,dx,dy,w,hh)};
 const end=()=>{x.clearRect(0,0,W,H);h.classList.remove("g");done()};
 const frame=()=>{const t=(performance.now()-t0)/T;if(t>=1||still.matches)return end();
  const e=t<.04?.6:t<.14?0:t<.3?(t-.14)/.16:1,sweep=t<.6?0:Math.round((t-.6)/.4*cols)*b,j=rng(r()*1e9|0);
  x.clearRect(0,0,W,H);
  if(e>.3){x.globalAlpha=.16*e;x.drawImage(src,echo*b,0);x.globalAlpha=1}
  x.drawImage(src,0,0);
  for(const k of bands){const o=Math.round(k.s*e*(.6+.4*j()))*b;
   if(o)blit(0,k.y*b,W,k.h*b,o,k.y*b),x.clearRect(o>0?0:W+o,k.y*b,Math.abs(o),k.h*b)}
  for(let y=0;y<rows;y++)for(let i=0;i<cols;i++)if(j()<.05*e)blit(Math.max(0,i+(j()*9|0)-4)*b,y*b,b,b,i*b,y*b);
  if(j()<e*.7)x.clearRect(0,(j()*rows|0)*b,W,Math.max(1,b/2|0));
  if(sweep){blit(0,0,sweep,H,0,0);x.fillStyle=s.fillStyle;x.globalAlpha=.5;x.fillRect(Math.min(sweep,W-b),0,Math.max(1,b/3|0),H);x.globalAlpha=1}
  h.classList.add("g");setTimeout(frame,STEP)};
 frame()};
const tick=()=>{const q=h.getBoundingClientRect();if(still.matches||document.hidden||q.bottom<0||q.top>innerHeight)return setTimeout(tick,2000);
 play(()=>setTimeout(tick,8000+Math.random()*6000))};
document.fonts.load("84px VT323",TXT).then(()=>setTimeout(tick,1500),()=>{})}
})();"""


HARD_NEWS, BANNER_REACH = ("domestic", "international"), 10  # what may lead the page by the ranking alone
EDITOR_LEADS = HARD_NEWS + ("tech",)  # ...and by the editor's choice, which can tell a turning point from a product launch


# The main headline shows the shortest way any outlet told the story, as long as it still tells it: a statement
# of at least BANNER_WORDS words, about as recent as the newest version, with no leftovers like "watch" or "live".
BANNER_WORDS, BANNER_STALE_H = 5, 6
LEFTOVER = re.compile(r"\b(watch|video|live( updates)?|photos?|opinion|analysis|explainer)\b\W*$|^(watch|live|opinion)\b|\.\.\.$|…$",
                      re.I)


def shortest_version(s):
    """The story told in its shortest usable headline: s itself, or a copy credited to the outlet that said it best."""
    versions = [{"title": s["title"], "credit": s["credit"], "link": s["link"], "age": s["age"]}]
    versions += [a for a in s.get("also", []) if a.get("title")]
    ok = [v for v in versions if trouble(v) <= trouble(s) and len(v["title"].split()) >= BANNER_WORDS and not LEFTOVER.search(v["title"])
          and not v["title"].rstrip(" ’”'\"").endswith("?") and not v["title"].isupper()
          and v.get("age", s["age"]) <= s["age"] + BANNER_STALE_H]
    best = min(ok, key=lambda v: len(v["title"]), default=None)
    if not best or best["link"] == s["link"]:
        return s
    also = [versions[0]] + [a for a in s["also"] if a["link"] != best["link"]]
    return {**s, "title": best["title"], "credit": best["credit"], "link": best["link"], "also": also}


# Which version of a story to link to: one a reader can open, straight from the outlet, if it tells the story as well.
PAYWALL = json.loads((HERE / "sources.json").read_text(encoding="utf-8")).get("paywall", {})
WALLS = {outlet(n): cost for kind, cost in (("closed", 3), ("limited", 2)) for n in PAYWALL.get(kind, [])}
MIDDLEMEN = ("news.google.com", "memeorandum.com", "techmeme.com")  # pages about a story, not the story
ALIKE = 0.5  # how much two headlines must overlap (0 to 1) to say about the same; below this, a swap changes the story told


def trouble(v):
    """How hard a version is to reach: 0 is free and direct."""
    at = urlsplit(v["link"])
    host = (at.hostname or "").removeprefix("www.")
    gift = re.search(r"(^|&)(unlocked_article_code|gift|giftCopy|accessToken|reflink)=", at.query)  # opened by the outlet itself
    return (0 if gift else WALLS.get(outlet(v["credit"]), 0)) + (host in MIDDLEMEN)


def alike(a, b):
    """How much two headlines say the same thing, 0 to 1, by the words they share (first five letters, so forms match)."""
    a, b = ({w[:5] for w in words(t)} for t in (a, b))
    return 2 * len(a & b) / ((len(a) + len(b)) or 1)


def open_version(s):
    """s, or a copy with the easiest version to open among outlets whose headline says about the same."""
    if not trouble(s):
        return s
    newest = min([s["age"]] + [a["age"] for a in s.get("also", []) if "age" in a])
    found = []
    for a in s.get("also", []):
        t = a.get("title") or ""
        same = alike(s["title"], t)
        if (trouble(a) < trouble(s) and same >= ALIKE and len(t.split()) >= BANNER_WORDS
                and not LEFTOVER.search(t) and not t.rstrip(" ’”'\"").endswith("?") and not t.isupper()
                and a.get("age", newest) <= newest + BANNER_STALE_H):
            found.append((trouble(a), -same, len(t), a["link"], a))
    if not found:
        return s
    best = min(found)[-1]
    also = [{k: s[k] for k in ("title", "credit", "link", "age")}] + [a for a in s["also"] if a is not best]
    return {**s, "title": best["title"], "credit": best["credit"], "link": best["link"], "also": also}


def shown(s, lead=False):
    """The story as the page tells it."""
    return open_version(shortest_version(s) if lead and not s.get("edited") else s)


def pick_banner(ranked, banner_id=None):
    """The main headline: a starred id in approvals.txt, or the highest-ranked story that can carry the page:
    U.S. or international news, told as a statement rather than a question, in at least BANNER_REACH outlets.
    On a slow cycle the outlet count is let go first, then the rest, so there is always a lead."""
    pinned = next((s for s in ranked if s["id"] == banner_id), None)
    if pinned:
        return pinned
    hard = [s for s in ranked if s["section"] in HARD_NEWS and not s["title"].rstrip(" ’”'\"").endswith("?")]
    wide = [s for s in hard if s["reach"] >= BANNER_REACH]
    return max(wide or hard or ranked, key=lambda s: (s["s"], s["score"]), default=None)


# The breakdown under the dial: tap the wave and it opens to what moved this cycle's percent off an even 50.
GROUP_NAMES = {"bias": "Readers’ baseline", "outlet": "Outlets", "section": "Sections", "reach": "Reach",
               "novel": "Newness of subject", "form": "Headline style", "w": "Headline words", "t:tone": "Tone",
               "t:basis": "Basis", "t:depth": "Depth", "t:focus": "Focus", "t:style": "Style", "t:topic": "Topic",
               "t:stakes": "Stakes", "t:newness": "Timeliness", "t:where": "Where", "t:free": "Subjects"}
GROUP_HINTS = {"bias": "how readers mark stories overall"}
FORM_NAMES = {"caps": "all caps", "question": "a question", "quote": "a quote", "number": "numbers", "loud": "loud words"}
WHY_ROWS = 6  # categories shown one by one; the rest share one line


def attr_label(x, credits):
    """A reader's name for an attribute: 'outlet:reuters' -> 'Reuters', 'w:tariff' -> '“tariff”', 't:tone:calm' -> 'calm'."""
    kind, _, rest = x.partition(":")
    if kind == "outlet":
        return credits.get(rest, rest)
    if kind == "section":
        return SECTIONS.get(rest, rest)
    if kind == "reach":
        return {"wide": "many outlets", "some": "two outlets", "one": "one outlet"}.get(rest, rest)
    if kind == "novel":
        return {"new": "new subjects", "known": "familiar subjects"}.get(rest, rest)
    if kind == "form":
        return FORM_NAMES.get(rest, rest)
    if kind == "w":
        return f"“{rest}”"
    return x.split(":")[-1].replace("-", " ")


# What a change in an attribute means, as a plural noun for "more ..." / "fewer ...": readers see
# "fewer stories from a single outlet", not "less one outlet".
NOUNS = {
    "reach:one": "stories from a single outlet", "reach:some": "stories carried by two outlets",
    "reach:wide": "widely carried stories", "novel:new": "stories on new subjects",
    "novel:known": "stories on familiar subjects", "form:number": "headlines with numbers",
    "form:caps": "all-caps headlines", "form:question": "headlines posed as questions",
    "form:quote": "headlines quoting someone", "form:loud": "headlines with loud words",
    "t:basis:fact": "fact-based reports", "t:basis:analysis": "analysis pieces", "t:basis:opinion": "opinion pieces",
    "t:basis:rumor": "rumor-based stories", "t:depth:long": "long reads", "t:depth:standard": "standard-length stories",
    "t:depth:quick": "quick hits", "t:focus:ideas": "stories about ideas", "t:focus:people": "stories about people",
    "t:style:plain": "plainly worded headlines", "t:style:clickbait": "clickbait headlines",
    "t:style:question": "question headlines", "t:style:quote": "quote headlines",
    "t:newness:developing": "developing stories", "t:newness:evergreen": "evergreen stories",
    "t:newness:followup": "follow-ups", "t:newness:breaking": "breaking stories",
    "t:stakes:local": "stories with local stakes", "t:stakes:national": "stories with national stakes",
    "t:stakes:global": "stories with global stakes", "t:where:us": "U.S. stories",
    "t:where:abroad": "stories from abroad", "t:where:both": "stories spanning the U.S. and abroad",
    "t:topic:culture-war": "culture-war stories", "t:topic:war-foreign": "war and foreign-affairs stories",
    "t:topic:other": "stories on other topics", "t:topic:economy": "economy stories",
}


def change_label(x, credits, more):
    """'more' or 'fewer', then what there is more or fewer of, in plain words."""
    kind, _, rest = x.partition(":")
    if x in NOUNS:
        noun = NOUNS[x]
    elif kind == "outlet":
        noun = f"stories from {credits.get(rest, rest)}"
    elif kind == "section":
        noun = f"{SECTIONS.get(rest, rest)} stories"
    elif kind == "w":
        noun = f"headlines with “{rest}”"
    elif x.startswith("t:tone:"):
        noun = f"{rest.split(':')[-1]} headlines"
    elif x.startswith("t:topic:"):
        noun = f"{rest.split(':')[-1]} stories"
    elif kind == "t" and ":" not in rest:
        noun = f"stories about {rest}"
    else:
        noun = f"{x.split(':')[-1].replace('-', ' ')} stories"
    return ("more " if more else "fewer ") + noun


def num(v):
    """Points, signed, with a true minus: +1.8, −0.4."""
    return ("+" if v >= 0 else "\u2212") + f"{abs(v):.1f}"


CYCLE = HERE / "cycle.json"  # the last cycle's percent and what moved it, so the next can show what changed


def last_cycle():
    try:
        d = json.loads(CYCLE.read_text(encoding="utf-8"))
        return d if isinstance(d.get("parts"), dict) and "pct" in d else None
    except (OSError, ValueError, AttributeError):
        return None


def save_cycle(ranked, pct, now):
    parts = {x: round(v, 3) for x, v in learn.drivers(ranked).items() if abs(v) >= .0005}
    names = {s["credit"].lower(): s["credit"] for s in ranked}  # outlets' own spelling, for next cycle's labels
    CYCLE.write_text(json.dumps({"t": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "pct": pct, "parts": parts, "names": names},
                                ensure_ascii=False, sort_keys=True), encoding="utf-8")


def why_panel(ranked, pct, prev=None):
    """What moved the percent since the last cycle: each category's change in points, adding up to the change
    in the dial. With no last cycle on record, what moved it off an even 50 instead."""
    parts, more = learn.drivers(ranked), {}
    if prev:
        old, now_ = prev["parts"], parts
        parts = {x: now_.get(x, 0.0) - old.get(x, 0.0) for x in now_.keys() | old.keys()}
        # An attribute's pull keeps its weight's sign, so a change that agrees with that sign means it got
        # more common: "less rumor" lifted the percent, "more outraged" lowered it.
        more = {x: (v > 0) == ((now_.get(x) or old.get(x, 0.0)) > 0) for x, v in parts.items()}
    credits = {**((prev or {}).get("names") or {}), **{s["credit"].lower(): s["credit"] for s in ranked}}
    groups = {}
    for x, v in parts.items():
        groups.setdefault("bias" if x == "bias" else learn.group(x), []).append((x, v))
    rows = sorted(((g, sum(v for _, v in xs), xs) for g, xs in groups.items()), key=lambda r: -abs(r[1]))
    shown, rest = [r for r in rows[:WHY_ROWS] if abs(r[1]) >= .05], rows[WHY_ROWS:]  # a tenth of a point or more shows
    if rest and abs(sum(r[1] for r in rest)) < .05:
        rest = []
    top = max([abs(v) for _, v, _ in shown] + [0.1])
    e = html.escape

    def row(i, name, v, detail="", cls=""):
        side = "up" if v >= 0 else "dn"
        return (f'<li{cls} style="--i:{i}"><span class="wn">{e(name)}</span>'
                f'<span class="wb {side}"><i style="--v:{abs(v) / top:.3f}"></i></span>'
                f'<span class="wv2">{num(v)}</span>' + (f'<small>{detail}</small>' if detail else "") + "</li>")

    items = []
    for i, (g, v, xs) in enumerate(shown):
        if g == "bias":
            detail = e(GROUP_HINTS["bias"])
        else:
            best = sorted((t for t in xs if abs(t[1]) >= .05), key=lambda t: -abs(t[1]))[:2]
            detail = " · ".join(f"{e(change_label(x, credits, more[x]) if more else attr_label(x, credits))} {num(t)}"
                                for x, t in best)
        items.append(row(i, GROUP_NAMES.get(g, g.split(":")[-1].title()), v, detail))
    if rest:
        v = sum(r[1] for r in rest)
        items.append(row(len(shown), "Everything else", v, e(", ".join(GROUP_NAMES.get(g, g) for g, _, _ in rest[:4])
                                                           + (" and more" if len(rest) > 4 else "")), ' class="ee"'))
    if not items:
        items.append('<li class="still" style="--i:0"><span class="wn">Nothing moved</span><small>'
                     'the same mix of stories as last time, give or take a tenth of a point</small></li>')
    items.append(f'<li class="lv" style="--i:{len(items)}" hidden><span class="wn">Marks since this update</span>'
                 '<span class="wb"><i></i></span><span class="wv2"></span><small>readers tapping waves right now</small></li>')
    if prev:
        head = (f'<span>Since <time datetime="{e(prev["t"])}">the last update</time></span>'
                f'<span class="eq">{int(prev["pct"])}% <em>\u2192</em> <b class="wp">{pct}%</b></span>')
    else:
        head = f'<span>What moved this cycle</span><span class="eq">50 <em>{num(pct - 50)}</em> = <b class="wp">{pct}%</b></span>'
    return (f'<div class="why" id="why" hidden><p class="wh">{head}</p>'
            f'<ol data-top="{top:.3f}">{"".join(items)}</ol>'
            '</div>')


def render(ranked, preview, banner_id, now, fragment, pct, prev=None):
    banner = pick_banner(ranked, banner_id)
    body = [f'<main class="w" data-built="{now.strftime("%Y-%m-%dT%H:%M:%SZ")}"><header>']
    if preview:
        body.append(f'<p class="pre">{html.escape(preview)}</p>')
    mast = f'Lossless <span class="hat">P{HAT}</span>ress' if now.month == 12 else "Lossless Press"
    body.append(f'<h1>{mast}</h1>'
                f'<details class="intro"><summary>What is this?</summary><div><p>{html.escape(WHO)}</p><p>{html.escape(MARKS)}</p>'
                + (f'<p>The code is public: <a class="src" href="{html.escape(SOURCE, True)}" rel="noreferrer">read exactly how stories are ranked</a>.</p>' if SOURCE else "")
                + (f'<p class="kofi">{support("Support Lossless Press on Ko-fi")}</p>' if KOFI else "")
                + '</div></details>'
                + ('<span class="ends">' + (CUP.format(html.escape(KOFI, True)) if KOFI else "")
                   + (GH.format(html.escape(SOURCE, True)) if SOURCE else "") + '</span>' if KOFI or SOURCE else "")
                + '</header>'
                f'<div class="scope"><button type="button" class="dial" aria-expanded="false" aria-controls="why" title="What moved this cycle">'
                f'<canvas class="wave" data-p="{pct / 100}" aria-hidden="true"></canvas><span class="ct"><span>This cycle: <b>{pct}%</b> signal<span class="x" aria-hidden="true"></span></span>'
                '<span class="nx" hidden>Next cycle <b class="next"></b></span></span></button>' + why_panel(ranked, pct, prev) + '</div>')
    if banner:
        body.append(f'<section class="b"><ul>{line(shown(banner, lead=True))}</ul></section>')
    for key, name in SECTIONS.items():
        picked = sorted((s for s in ranked if s is not banner and s["section"] == key), key=lambda s: -s["s"])
        if picked:
            rows = "".join(line(shown(s)) for s in picked[:PER_SECTION])
            body.append(f'<section><h2>{html.escape(name)}</h2><ul>{rows}</ul></section>')
    body.append(f'<footer>Updates every two hours. Tap a story’s wave to mark it signal, again for noise. Hold a headline to share it.'
                + f'<br>© {now.year} Lossless Press. Headlines belong to their publishers; every story links to the original.'
                + (f'<br>{support("Support Lossless Press on Ko-fi")}' if KOFI else "")
                + f'</footer></main><script>{JS}</script>')
    head = ('<title>Lossless Press</title><meta name="claude:viewport-fit-sides" content="cover">'
            f'<link rel="stylesheet" href="{FONT}"><style>{CSS}</style>')
    if fragment:
        return head + "".join(body)
    head = APP_HEAD + head
    sha = base64.b64encode(hashlib.sha256(JS.encode()).digest()).decode()
    beacon, cf_script, cf_connect = "", "", ""
    if BEACON:
        beacon = ('<script defer src="https://static.cloudflareinsights.com/beacon.min.js" '
                  f'data-cf-beacon=\'{{"token": "{html.escape(BEACON, True)}"}}\'></script>')
        cf_script, cf_connect = " https://static.cloudflareinsights.com", " https://cloudflareinsights.com"
    csp = (f"default-src 'none'; script-src 'sha256-{sha}'{cf_script}; style-src 'unsafe-inline' https://fonts.googleapis.com; "
           f"font-src https://fonts.gstatic.com; connect-src 'self'{cf_connect}; img-src 'self'; manifest-src 'self'; "
           "base-uri 'none'; form-action 'none'")
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
            '<meta name="referrer" content="no-referrer">' + head + "</head><body>" + "".join(body) + beacon + "</body></html>")


SITE = "https://press.lossless-news.workers.dev"

# Home-screen app: a manifest, icons and the tags that point to them, written next to index.html on every build.
APP_HEAD = ('<link rel="manifest" href="/manifest.webmanifest"><link rel="icon" type="image/png" href="/icon-192.png">'
            '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
            '<meta name="theme-color" content="#ffffff" media="(prefers-color-scheme: light)">'
            '<meta name="theme-color" content="#0a0a0a" media="(prefers-color-scheme: dark)">'
            '<meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-capable" content="yes">'
            '<meta name="apple-mobile-web-app-title" content="Lossless">'
            # What a shared link shows in messages and social apps.
            f'<meta name="description" content="{html.escape(WHO)}">'
            '<meta property="og:type" content="website"><meta property="og:site_name" content="Lossless Press">'
            f'<meta property="og:title" content="Lossless Press"><meta property="og:url" content="{SITE}/">'
            f'<meta property="og:description" content="{html.escape(WHO)}">'
            f'<meta property="og:image" content="{SITE}/card.png"><meta property="og:image:width" content="1200">'
            '<meta property="og:image:height" content="630">'
            '<meta property="og:image:alt" content="A white pixel wave above the words Lossless Press, on black">'
            '<meta name="twitter:card" content="summary_large_image">')
MANIFEST = {"name": "Lossless Press", "short_name": "Lossless", "description": WHO,
            "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#0a0a0a", "theme_color": "#0a0a0a",
            "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]}


def icon_cells(n=32):
    """The icon's lit cells: one clean period of the page's signal wave, in the masthead's pixel style,
    kept inside the middle 60% so a phone's round or squircle mask never clips it."""
    lit, prev = set(), None
    for x in range(7, 25):
        y = round(n / 2 - 5 * math.sin(2 * math.pi * (x - 7) / 17))
        for yy in range(min(y, prev), max(y, prev) + 1) if prev is not None else [y]:
            lit.add((x, yy))
        lit.add((x, y))
        prev = y
    return lit


def grid_png(lit, cols, rows_, cell, faint=lambda px, py: False):
    """A PNG of a pixel grid (white lit cells on black), written with the standard library only.
    faint(px, py) marks pixels drawn dim grey beneath the lit cells."""
    import struct, zlib
    w, h, rows = cols * cell, rows_ * cell, bytearray()
    for py in range(h):
        rows.append(0)
        for px in range(w):
            rows += (b"\xff\xff\xff" if (px // cell, py // cell) in lit
                     else b"\x6e\x6e\x6e" if faint(px, py) else b"\x0a\x0a\x0a")
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


def icon_png(size, n=32):
    lit = icon_cells(n)

    def axis(px, py):  # the oscilloscope's centre line, as on the card: grey dashes through the wave's middle
        u, v = px * n / size, py * n / size
        return 16.3 <= v < 16.7 and 6.25 <= u < 25.75 and (u - 6.25) % 3 < 1.5

    if size % n == 0:
        return grid_png(lit, n, n, size // n, axis)
    # Sizes that aren't a multiple of the grid: sample each pixel's cell.
    return grid_png({(x, y) for x in range(size) for y in range(size) if (x * n // size, y * n // size) in lit},
                    size, size, 1, axis)


# Link preview (og:image): the icon's wave over the name in 5x7 pixel letters, 1200x630.
GLYPHS = {"L": "10000" * 6 + "11111", "O": "01110" + "10001" * 5 + "01110",
          "S": "01111" "10000" "10000" "01110" "00001" "00001" "11110",
          "E": "11111" "10000" "10000" "11110" "10000" "10000" "11111",
          "P": "11110" "10001" "10001" "11110" "10000" "10000" "10000",
          "R": "11110" "10001" "10001" "11110" "10100" "10010" "10001", " ": "0" * 35}


def card_png(text="LOSSLESS PRESS", cols=120, rows=63):
    lit, prev = set(), None
    for x in range(40, 81):  # one period of the wave, 41 cells wide, centred
        y = round(24 - 10 * math.sin(2 * math.pi * (x - 40) / 40))
        for yy in range(min(y, prev), max(y, prev) + 1) if prev is not None else [y]:
            lit |= {(x, yy), (x, yy + 1)}
        prev = y
    left = (cols - (6 * len(text) - 1)) // 2
    for i, ch in enumerate(text):
        g = GLYPHS[ch]
        lit |= {(left + 6 * i + k % 5, 44 + k // 5) for k in range(35) if g[k] == "1"}
    # An oscilloscope's centre line: faint, dashed, through the middle of the wave's stroke (y = 250px).
    axis = lambda px, py: 248 <= py < 252 and 340 <= px < 875 and (px - 340) % 30 < 15
    return grid_png(lit, cols, rows, 10, axis)


def write_app_files(folder):
    (folder / "manifest.webmanifest").write_text(json.dumps(MANIFEST, ensure_ascii=False), encoding="utf-8")
    for name, size in (("icon-192.png", 192), ("icon-512.png", 512), ("apple-touch-icon.png", 180)):
        (folder / name).write_bytes(icon_png(size))
    (folder / "card.png").write_bytes(card_png())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "site" / "index.html"))
    ap.add_argument("--fragment", action="store_true", help="page body only, for hosts that add their own <head>")
    args = ap.parse_args()
    now = datetime.now(timezone.utc)
    feeds, items = load(now)
    ranked = stories(items)
    learned, _ = learn.place(ranked)
    ok, banner_id = approved_ids()
    if ok:
        ranked = [s for s in ranked if s["id"] in ok]
    preview = None  # no "Preview" label: the page goes out with every story unless approvals.txt narrows it
    # The editor's last look (review.py): fold doubled headlines together and move misfiled ones.
    # Only a pinned banner is protected from it; otherwise the banner is picked afterwards, from the corrected sections.
    pinned = next((s for s in ranked if s["id"] == banner_id), None)
    import review
    review.review(ranked, pinned, list(SECTIONS), STOP)
    # The front page editor's picks (picks.py): main story, order, sections and headlines, when there are recent ones.
    if not ok:
        import picks
        before = copy.deepcopy(ranked)
        try:
            banner_id = picks.apply(ranked, now)
        except Exception as e:  # the page still goes out, ranked as it was
            print(f"editor: not used, {type(e).__name__}: {str(e)[:200]}")
            ranked = before
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    pct = learn.cycle(ranked)
    out.write_text(render(ranked, preview, banner_id, now, args.fragment, pct, last_cycle()), encoding="utf-8")
    save_cycle(ranked, pct, now)
    banner = pick_banner(ranked, banner_id)
    if banner:  # in the run's log: the masthead as built, the version shown, and every outlet's version of it
        print(f"masthead: {shown(banner, lead=True)['title']} (built as: {banner['title']}, {banner['credit']})")
        for a in banner["also"]:
            print(f"  also: {a.get('title', '?')} ({a['credit']}, {age_label(a.get('age', 0))})")
    if not args.fragment:
        write_app_files(out.parent)
    failed = [f["name"] for f in feeds if not f["ok"]]
    print(f"{len(ranked)} stories, {pct}% signal, {learned} attributes with weights, from {len(feeds) - len(failed)}/{len(feeds)} feeds -> {out}")
    if failed:
        print("failed:", ", ".join(failed))


if __name__ == "__main__":
    main()
