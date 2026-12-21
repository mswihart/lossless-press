"""Reader marks teach the page what is signal. No curator, but a stated starting point.

Every story gets attributes: its outlet, section, how widely it is carried, how new its subject is, the
shape of its headline, its main words, and the labels tagger.py adds (tone, basis, depth, focus, ...).

The model: a story's chance of being signal is a logistic function of its attributes. Attributes come in
groups (outlet, tone, depth, words, ...), and each group contributes the average weight of the story's
attributes in it, so a headline's eight words count as much as its one outlet, not eight times as much.
Weights are fitted to readers' marks, so attributes share the credit for a mark instead of each taking
all of it, and the ones that consistently predict marks end up carrying the weight.

Starting assumptions (STARTING): the page leans toward edifying reporting and away from slop before
anyone marks a story: calm, factual, analytical, in-depth, about ideas over rage, rumor, clickbait and
mockery. They are where each weight starts, not a rule: readers' marks pull weights away from them, and
the more readers agree, the further. Groups with many sparse values (words, free tags) need much more
agreement to move than broad ones (tone, depth).

Guards against a few loud readers (brigading):
- one mark per reader per story (the vote endpoint keeps one row per reader and story);
- a reader's marks are scaled so their total pull grows with the square root of how many they make,
  so marking a hundred stories counts about ten times one mark, not a hundred;
- marks fade with a 30-day half-life and are dropped after 90 days;
- every weight is held toward its starting point, so it takes several readers agreeing to move one.

Ranking within the page adds freshness, reach and novelty to the signal estimate, so the front page
stays a news page: a fresh, widely carried story outranks an equally edifying one from last week.
"""
import json
import math
import re
import time
from pathlib import Path

HERE = Path(__file__).parent
LEDGER = HERE / "attrs.json"  # attributes of every story shown lately, so older marks still count
VOTES = HERE / "votes.json"   # readers' marks, exported from the vote endpoint
TAGS = HERE / "tags.json"     # optional terms from tagger.py
VOCAB = HERE / "vocab.json"   # which of those terms count (tagger.py keeps it)
HALF_LIFE_D, PRIOR, KEEP_D = 30, 3.0, 90
NOVEL_H, NOVEL_LIFT = 72, 2.0  # novelty looks back three days
LOUD = set("slams blasts rips torches destroys erupts meltdown shocking unhinged furious outrage humiliates "
           "owned epic insane brutal".split())

# Where weights start (log-odds of signal; 0 is neutral). Edifying leans up, slop leans down.
STARTING = {
    # slop
    "t:style:clickbait": -0.4, "t:tone:outraged": -0.35, "t:basis:rumor": -0.35, "t:tone:mocking": -0.3,
    "form:loud": -0.3, "t:topic:culture-war": -0.15, "t:depth:quick": -0.15, "t:focus:people": -0.1,
    "t:style:question": -0.1, "form:caps": -0.1, "t:tone:urgent": -0.05,
    # edifying
    "t:depth:long": 0.3, "t:basis:analysis": 0.25, "t:focus:ideas": 0.2, "t:basis:fact": 0.15,
    "t:tone:calm": 0.15, "t:newness:evergreen": 0.1, "t:topic:science": 0.1, "t:stakes:global": 0.05,
}
# How firmly each group's weights are held to where they start (higher = needs more readers to move).
HOLD = {"outlet": 1.0, "section": 2.0, "reach": 2.0, "novel": 2.0, "form": 2.0, "w": 8.0, "t:free": 3.0}
HOLD_TAG_FAMILY, HOLD_BIAS = 1.5, 0.5
# Ranking extras on top of the signal estimate (in log-odds): newer, wider and newer-subject stories rise.
FRESH_LIFT, FRESH_H, REACH_LIFT, NOVELTY_LIFT = 1.5, 18, 1.0, 0.4  # reach: outlets carrying the story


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


def group(a):
    """The group an attribute belongs to: its prefix, or its tag family ('t:tone'), or 't:free'."""
    if a.startswith("t:"):
        parts = a.split(":")
        return "t:" + parts[1] if len(parts) >= 3 else "t:free"
    return a.split(":", 1)[0]


def hold(g):
    return HOLD.get(g, HOLD_TAG_FAMILY if g.startswith("t:") else 2.0)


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
    """Faded signal and noise for each attribute, each reader counted once (net, clipped to ±1).

    tagger.py uses this to decide which tags readers' marks lean on.
    """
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
    """The previous method (smoothed log odds per attribute), kept for comparison in eval_learn.py."""
    sig, noise = evidence(ledger, votes, now)
    return {a: math.log((sig.get(a, 0) + PRIOR) / (noise.get(a, 0) + PRIOR)) for a in sig.keys() | noise.keys()}


def examples(ledger, votes, now):
    """(attributes, 1 for signal / 0 for noise, weight) for every usable mark."""
    out = []
    for marks in votes.values():
        usable = [(sid, m) for sid, m in marks.items() if sid in ledger and isinstance(m, dict)
                  and m.get("v") in ("signal", "noise")]
        if not usable:
            continue
        per = 1 / math.sqrt(len(usable))  # a reader's total pull grows with the square root of their marks
        for sid, m in usable:
            age_d = max(now - (m.get("t") or 0) / 1000, 0) / 86400
            out.append((ledger[sid]["a"], 1.0 if m["v"] == "signal" else 0.0, per * 0.5 ** (age_d / HALF_LIFE_D)))
    return out


def logit(a, w, bias):
    """A story's log-odds of signal: the bias plus, for each group, the average weight of its attributes there."""
    groups = {}
    for x in a:
        groups.setdefault(group(x), []).append(w.get(x, STARTING.get(x, 0.0)))
    return bias + sum(sum(v) / len(v) for v in groups.values())


def shares(a, w):
    """Each attribute's part of a story's log-odds: its weight over the number of attributes in its group."""
    groups = {}
    for x in a:
        groups.setdefault(group(x), []).append(x)
    return {x: w.get(x, STARTING.get(x, 0.0)) / len(v) for v in groups.values() for x in v}


def fit(data, steps=400, rate=0.05):
    """Weights that best explain the marks while staying near their starting points (Adam on the penalized loss)."""
    w = dict(STARTING)
    for a, _, _ in data:
        for x in a:
            w.setdefault(x, STARTING.get(x, 0.0))
    bias = 0.0
    if not data:
        return w, bias
    keys = list(w)
    m1, m2, bm1, bm2 = dict.fromkeys(keys, 0.0), dict.fromkeys(keys, 0.0), 0.0, 0.0
    for step in range(1, steps + 1):
        g, gb = {x: 2 * hold(group(x)) * (w[x] - STARTING.get(x, 0.0)) for x in keys}, 2 * HOLD_BIAS * bias
        for a, y, c in data:
            z = logit(a, w, bias)
            err = c * (1 / (1 + math.exp(-max(-30, min(30, z)))) - y)
            gb += err
            sizes = {}
            for x in a:
                sizes[group(x)] = sizes.get(group(x), 0) + 1
            for x in a:
                g[x] += err / sizes[group(x)]
        for x in keys:
            m1[x] = .9 * m1[x] + .1 * g[x]
            m2[x] = .999 * m2[x] + .001 * g[x] ** 2
            w[x] -= rate * (m1[x] / (1 - .9 ** step)) / (math.sqrt(m2[x] / (1 - .999 ** step)) + 1e-8)
        bm1, bm2 = .9 * bm1 + .1 * gb, .999 * bm2 + .001 * gb ** 2
        bias -= rate * (bm1 / (1 - .9 ** step)) / (math.sqrt(bm2 / (1 - .999 ** step)) + 1e-8)
    return w, bias


def rank_key(s, z):
    return (z + FRESH_LIFT * math.exp(-s["age"] / FRESH_H) + REACH_LIFT * math.log(max(s["reach"], 1))
            + NOVELTY_LIFT * s.get("novelty", 0.5))


def place(stories):
    """Score each story and return (weights moved by readers, the cycle's signal percent).

    s["p"] is the chance readers would mark the story signal. s["s"] is its rank on the page,
    0 (lowest) to 1 (highest): the signal estimate plus freshness, reach and novelty.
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
    w, bias = fit(examples(ledger, read(VOTES, {}), now))
    z = {}
    for s in stories:
        z[s["id"]] = logit(ledger[s["id"]]["a"], w, bias)
        s["p"] = round(1 / (1 + math.exp(-z[s["id"]])), 4)
        s["why"] = {"bias": bias, **shares(ledger[s["id"]]["a"], w)}  # for drivers(): what moved this story's chance
    ordered = sorted(stories, key=lambda s: rank_key(s, z[s["id"]]))
    n = max(len(ordered) - 1, 1)
    for i, s in enumerate(ordered):
        s["s"] = round(i / n, 3)
    moved = sum(abs(v - STARTING.get(x, 0.0)) > 1e-3 for x, v in w.items())
    return moved, cycle(stories)


def cycle(stories):
    """The cycle's signal percent: the average of its stories' chances of being signal."""
    return round(100 * sum(s["p"] for s in stories) / len(stories)) if stories else 50


def drivers(stories):
    """What moved the cycle's signal percent away from an even 50, by attribute and by group, in percentage points.

    Each story's distance from 50% (p - 0.5) is shared among its attributes in proportion to their part of its
    log-odds (the exact split along the straight path from neutral, since p - .5 = z * (p - .5) / z). Averaged over
    the cycle's stories, the parts add up to the percent minus 50, so the breakdown always sums to the dial.
    Returns {"bias": points, attribute: points, ...}.
    """
    out, n = {}, len(stories)
    for s in stories:
        why = s.get("why") or {}
        z = sum(why.values())
        k = (s["p"] - .5) / z if abs(z) > 1e-6 else .25  # σ'(0) = 1/4
        for x, c in why.items():
            out[x] = out.get(x, 0.0) + 100 * k * c / n
    return out
