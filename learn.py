"""Reader marks teach the page what is signal. No curator.

Every story gets attributes: its outlet, section, how widely it is carried, how new its subject is, the
shape of its headline, its main words, and any terms tagger.py added. Readers
mark stories signal or noise. Those marks become weights on the attributes, and
a story's signal score is the average of its attributes' weights, read as a
chance of being signal. The cycle's signal percent is the average of those.

Guards against a few loud readers (brigading):
- one mark per reader per story (the page keeps one record per reader);
- each reader counts at most once per attribute: their marks on it are netted
  and clipped to +1 or -1, so marking fifty stories from one outlet counts once;
- marks fade with a 30-day half-life;
- every weight starts from an even prior, so an attribute moves only after
  several readers agree.
"""
import json
import math
import re
import time
from pathlib import Path

HERE = Path(__file__).parent
LEDGER = HERE / "attrs.json"  # attributes of every story shown lately, so older marks still count
VOTES = HERE / "votes.json"   # readers' marks, exported from the page's shared store
TAGS = HERE / "tags.json"     # optional terms from tagger.py
VOCAB = HERE / "vocab.json"   # which of those terms count (tagger.py keeps it)
HALF_LIFE_D, PRIOR, KEEP_D = 30, 3.0, 90
NOVEL_H, NOVEL_LIFT = 72, 2.0  # novelty looks back three days; its lift matches freshness, below readers' marks
LOUD = set("slams blasts rips torches destroys erupts meltdown shocking unhinged furious outrage humiliates "
           "owned epic insane brutal".split())


def read(p, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def attributes(s, tags):
    t = s["title"]
    a = {"outlet:" + s["credit"].lower(), "section:" + s["section"],
         "reach:" + ("wide" if s["reach"] > 2 else "some" if s["reach"] > 1 else "one")}
    if t.rstrip().endswith("?"):
        a.add("form:question")
    if re.search(r"\b[A-Z]{4,}\b", t):
        a.add("form:caps")
    if re.search(r"[“\"][^”\"]+[”\"]|‘[^’]+’", t):
        a.add("form:quote")
    if re.search(r"\d", t):
        a.add("form:number")
    if s["words"] & LOUD:
        a.add("form:loud")
    a.add("novel:" + ("new" if s.get("novelty", 0) >= .5 else "known"))  # readers' marks learn whether newness matters
    a |= {"w:" + w for w in s["words"]}
    a |= {"t:" + x for x in tags.get(s["id"], [])}
    return sorted(a)


def novelty(stories, ledger, now):
    """Information is surprise over time: the share of a story's words the page hasn't already shown.

    Words that appeared in two or more headlines of the last three days are known, so
    new subjects get a gentle lift and the tenth update on the same one does not.
    """
    current = {s["id"] for s in stories}
    seen = {}
    for k, v in ledger.items():
        if k not in current and now - v["t"] < NOVEL_H * 3600:
            for a in v["a"]:
                if a.startswith("w:"):
                    seen[a[2:]] = seen.get(a[2:], 0) + 1
    for s in stories:
        w = s["words"]
        s["novelty"] = round(sum(seen.get(x, 0) < 2 for x in w) / len(w), 3) if w else 0.5
        s["score"] += NOVEL_LIFT * s["novelty"]


def live(tags, vocab):
    """Only terms the vocabulary marks active count; new and retired ones wait."""
    terms = vocab.get("tags", {})
    return {k: [x for x in v if terms.get(x, {}).get("state") == "active"] for k, v in tags.items()}


def evidence(ledger, votes, now):
    """Faded signal and noise for each attribute, each reader counted once (net, clipped to ±1)."""
    sig, noise = {}, {}
    for marks in votes.values():
        net = {}
        for sid, m in marks.items():
            if sid not in ledger or not isinstance(m, dict) or m.get("v") not in ("signal", "noise"):
                continue
            age_d = max(now - (m.get("t") or 0) / 1000, 0) / 86400
            v = 0.5 ** (age_d / HALF_LIFE_D) * (1 if m["v"] == "signal" else -1)
            for a in ledger[sid]["a"]:
                net[a] = net.get(a, 0) + v
        for a, v in net.items():
            v = max(-1.0, min(1.0, v))
            (sig if v > 0 else noise)[a] = (sig if v > 0 else noise).get(a, 0) + abs(v)
    return sig, noise


def weights(ledger, votes, now):
    """Smoothed log odds of signal over noise for each attribute."""
    sig, noise = evidence(ledger, votes, now)
    return {a: math.log((sig.get(a, 0) + PRIOR) / (noise.get(a, 0) + PRIOR)) for a in sig.keys() | noise.keys()}


def place(stories):
    """Score each story and return (attributes with weights, the cycle's signal percent).

    s["p"] is the chance readers would mark the story signal: the average log odds of
    its attributes, so a story with no marked traits sits at 50%. s["s"] is its rank,
    0 (noisiest) to 1 (most signal); coverage, freshness and novelty break ties, so
    before any marks the top is recent news on subjects the page hasn't worn out.
    """
    now = time.time()
    tags = live(read(TAGS, {}), read(VOCAB, {}))
    ledger = {k: v for k, v in read(LEDGER, {}).items() if now - v["t"] < KEEP_D * 86400}
    for k, v in ledger.items():  # the vocabulary changes, so older stories take today's terms
        v["a"] = sorted({x for x in v["a"] if not x.startswith("t:")} | {"t:" + x for x in tags.get(k, [])})
    novelty(stories, ledger, now)
    for s in stories:
        ledger[s["id"]] = {"a": attributes(s, tags), "t": now}
    LEDGER.write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    w = weights(ledger, read(VOTES, {}), now)
    for s in stories:
        a = ledger[s["id"]]["a"]
        s["p"] = round(1 / (1 + math.exp(-sum(w.get(x, 0) for x in a) / len(a))), 4)
    ordered = sorted(stories, key=lambda s: (s["p"], s["score"]))
    n = max(len(ordered) - 1, 1)
    for i, s in enumerate(ordered):
        s["s"] = round(i / n, 3)
    return len(w), cycle(stories)


def cycle(stories):
    """The cycle's signal percent: the average of its stories' chances of being signal."""
    return round(100 * sum(s["p"] for s in stories) / len(stories)) if stories else 50
