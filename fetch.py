"""Pull every feed in sources.json and write items.json.

Standard library only. Run every two hours:  python3 fetch.py && python3 build.py
"""
import gzip
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

HERE = Path(__file__).parent
AGENT = "LosslessPress/0.1 (+feed reader)"
MAX_BYTES = 5_000_000
PER_FEED = 15
MAX_SUMMARY = 500  # characters of the feed's own summary kept, for trial.py to judge a story by


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read(MAX_BYTES)
        if body[:2] == b"\x1f\x8b":  # some servers send gzip unasked (Middle East Eye)
            body = gzip.decompress(body)[:MAX_BYTES]
        return body.decode(r.headers.get_content_charset() or "utf-8", "replace")


def newest_first(items):
    """Google News search lists by relevance; keep its newest headlines, not its likeliest."""
    def stamp(i):
        try:
            return parsedate_to_datetime(i["date"]).timestamp()
        except (TypeError, ValueError):
            return 0
    return sorted(items, key=stamp, reverse=True)


def local(tag):
    return tag.rsplit("}", 1)[-1]


def plain(text):
    """A feed's summary as plain text: no markup, one line, cut short."""
    t = re.sub(r"<[^>]*>", " ", html.unescape(re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", (text or "")[:20_000])))
    return re.sub(r"\s+", " ", html.unescape(t)).strip()[:MAX_SUMMARY]


# Aggregators whose feeds link to their own page about a story; the original's address is in the item's text.
AGGREGATORS = ("memeorandum.com", "techmeme.com")


def original(text, title):
    """The story's own address in an aggregator's item: the link whose text is the headline, or None."""
    key = lambda t: re.sub(r"[^a-z0-9]+", "", re.sub(r"\s\([^()]*\)$", "", plain(t)).lower())
    want = key(title or "")
    if len(want) < 12:
        return None
    text = html.unescape(re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", (text or "")[:40_000]))
    for href, said in re.findall(r"<a\b[^>]*?\bhref=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", text, re.I | re.S):
        host = (urlsplit(href).hostname or "").removeprefix("www.")
        said = key(said)
        if href.startswith(("https://", "http://")) and host not in AGGREGATORS and len(said) >= 12 \
                and (want.startswith(said[:60]) or said.startswith(want[:60])):
            return html.unescape(href)
    return None


def parse_xml(text):
    root = ElementTree.fromstring(text.encode())
    out = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        f = {local(c.tag): c for c in el}
        link = f.get("link")
        href = (link.get("href") or link.text) if link is not None else None
        date = next((f[k].text for k in ("pubDate", "published", "updated", "date") if k in f), None)
        title = f["title"].text if "title" in f else None
        about = next((t for k in ("description", "summary", "encoded", "content") if k in f
                      and (t := plain("".join(f[k].itertext())))), "")
        out.append({"title": title, "link": href, "date": date, "summary": about})
        if (urlsplit(href or "").hostname or "").removeprefix("www.") in AGGREGATORS:
            own = next((u for k in ("description", "encoded") if k in f and (u := original("".join(f[k].itertext()), title))), None)
            if own:  # the aggregator's page stays on as "via", so a story keeps its identity across the change
                out[-1].update(link=own, via=href)
    return out


def parse_loose(text):
    """For feeds with broken XML: pull fields with patterns instead."""
    def field(block, *names):
        for n in names:
            m = re.search(rf"<(?:\w+:)?{n}[^>]*?(?:href=\"([^\"]+)\")?[^>]*>(.*?)</(?:\w+:)?{n}>", block, re.S)
            if m:
                return m.group(1) or re.sub(r"^<!\[CDATA\[|\]\]>$", "", m.group(2).strip())
        return None
    blocks = re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", text, re.S)
    return [{"title": field(b, "title"), "link": field(b, "link"),
             "date": field(b, "pubDate", "published", "updated", "date"),
             "summary": plain(field(b, "description", "summary"))} for b in blocks]


def pull(src):
    out = {"name": src["name"], "url": src["url"], "ok": False, "error": None, "items": []}
    try:
        text = get(src["url"])
        if src.get("format") == "json":
            json.loads(text)  # markets: reachability only for now
            out["ok"] = True
            return out
        try:
            items = parse_xml(text)
        except ElementTree.ParseError:
            items = parse_loose(text)
        items = [i for i in items if i["title"] and i["link"]]
        out["items"] = (newest_first(items) if src.get("via") == "google" else items)[:PER_FEED]
        out["ok"] = bool(out["items"])
        out["error"] = None if out["ok"] else "no items"
    except urllib.error.HTTPError as e:
        out["error"] = f"HTTP {e.code}"
    except Exception as e:  # one bad feed never stops the run
        out["error"] = type(e).__name__
    return out


def pull_votes():
    """Download readers' marks from the vote endpoint (worker/index.js) into votes.json, if configured."""
    url, token = os.environ.get("LP_VOTES_URL", ""), os.environ.get("LP_EXPORT_TOKEN", "")
    if not (url.startswith("https://") and token):
        return
    try:
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "User-Agent": "lossless-press"})
        with urllib.request.urlopen(req, timeout=20) as r:
            votes = json.loads(r.read(20_000_000))
        if isinstance(votes, dict):
            (HERE / "votes.json").write_text(json.dumps(votes), encoding="utf-8")
            print(f"{len(votes)} readers' marks")
    except Exception as e:  # the page still builds with the last marks
        print(f"votes unavailable: {type(e).__name__}")


def main():
    pull_votes()
    sources = json.loads((HERE / "sources.json").read_text(encoding="utf-8"))["sources"]
    with ThreadPoolExecutor(8) as pool:
        feeds = list(pool.map(pull, sources))
    data = {"fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"), "feeds": feeds}
    (HERE / "items.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [f"{f['name']} ({f['error']})" for f in feeds if not f["ok"]]
    print(f"{len(feeds) - len(bad)}/{len(feeds)} feeds ok", *(["failed: " + ", ".join(bad)] if bad else []), sep="\n")


if __name__ == "__main__":
    sys.exit(main())
