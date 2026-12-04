"""Meaning fingerprints: a small model turns every headline into a list of numbers (an embedding),
so build.py can tell which articles tell the same story, and which section a story belongs in,
by what they mean rather than which words they share.

Run it between fetch and build (it reads items.json, writes vectors.json):

    python3 fetch.py && python3 embed.py && python3 tagger.py && python3 build.py

Runs on Cloudflare Workers AI (EmbeddingGemma: a few dozen of the free daily 10,000 neurons per run),
standard library only. Needs CF_ACCOUNT_ID and CF_API_TOKEN, like tagger.py. Without them, or if the
model is down, build.py falls back to matching headline words.
"""
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import build

HERE = Path(__file__).parent
VECTORS = HERE / "vectors.json"
MODEL, DIMS, BATCH = "@cf/google/embeddinggemma-2", 256, 64
PREFIX = "task: clustering | query: "  # EmbeddingGemma's prompt for grouping texts by meaning


def account():
    acct, token = os.environ.get("CF_ACCOUNT_ID", ""), os.environ.get("CF_API_TOKEN", "")
    if not re.fullmatch(r"[0-9a-f]{32}", acct) or not token:
        sys.exit("embed skipped: set CF_ACCOUNT_ID and CF_API_TOKEN")
    return acct, token


def unit(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def embed(cf, texts):
    """One call: unit-length vectors for up to BATCH texts, in order."""
    body = {"input": [PREFIX + t for t in texts], "dimensions": DIMS}
    req = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{cf[0]}/ai/run/{MODEL}",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {cf[1]}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        out = json.load(r)
    if not out.get("success", True):
        raise RuntimeError("; ".join(str(e.get("message", e)) for e in out.get("errors", [])) or "failed")
    res = out.get("result", out)
    data = res.get("data")
    if isinstance(data, list) and data and isinstance(data[0], dict):  # OpenAI shape
        data = [d["embedding"] for d in sorted(data, key=lambda d: d.get("index", 0))]
    if not isinstance(data, list) or len(data) != len(texts):
        raise RuntimeError(f"unexpected answer: {str(res)[:200]}")
    return [unit(v) for v in data], (res.get("usage") or {}).get("prompt_tokens", 0)


def main():
    cf = account()
    _, items = build.load(datetime.now(timezone.utc))
    titles = sorted({it["title"] for it in items})
    vectors, tokens, failed, last = {}, 0, 0, ""
    for i in range(0, len(titles), BATCH):
        part = titles[i:i + BATCH]
        for attempt in range(3):
            try:
                got, used = embed(cf, part)
                vectors.update({t: [round(x, 4) for x in v] for t, v in zip(part, got)})
                tokens += used or 0
                break
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}: {e.read()[:300]!r}"
                if e.code in (401, 403):
                    sys.exit(f"embed unavailable: {last}")
                time.sleep(2 * (attempt + 1))
            except (urllib.error.URLError, RuntimeError, ValueError, KeyError, TypeError, TimeoutError) as e:
                last = f"{type(e).__name__}: {str(e)[:300]}"
                time.sleep(2 * (attempt + 1))
        else:
            failed += len(part)
            if failed == len(part) and not vectors:  # the first batch failed three times: say why, stop early
                print("first batch failed:", last)
                break
    VECTORS.write_text(json.dumps({"model": MODEL, "dims": DIMS, "t": time.time(), "by_title": vectors}),
                       encoding="utf-8")
    print(f"{len(vectors)} headlines embedded, {failed} failed; tokens {tokens}")


if __name__ == "__main__":
    main()
