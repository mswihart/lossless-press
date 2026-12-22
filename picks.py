"""The front page editor's picks, applied to the live page.

A scheduled Claude task judges the stories in trial/input.json (editor.md is its brief) and trial.py --editor checks
its answers and saves them as trial/claude/latest.json on the branch claude/front-page-editor. The Rebuild workflow
copies that file here as picks.json, and build.py calls apply() just before it lays out the page.

The editor chooses the main story, each story's section, the order, and which outlet's headline is shown. It can only
choose: a pick is matched to today's stories by its links, and the headline shown is always read from our own feeds.
Without a picks.json, or with one older than MAX_AGE_H, or with LP_EDITOR set to "off", the page is ranked as before.
"""
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import learn

PICKS = Path(__file__).parent / "picks.json"
JUDGED = PICKS.with_name("judged.json")  # the list the editor judged
MAX_AGE_H = 14       # the editor runs every twelve hours; one late run is fine, a missed one is not
HEADLINE_H = 6       # a headline chosen this long before the story's newest one may be out of date
NEW_SLOTS = (2, 5, 8)  # places in a section (from 0) kept for stories that broke after the editor looked
NEW_REACH = 3        # outlets a story needs to take one of those places
GROWN_REACH = 5      # ...or this many, for an older story the editor never saw because it was small then
WEAK = 4.5           # a judged story worth less than this only fills space (the most is about 12.6)
NEW_LEAD_REACH = 15  # ...and to become the main headline (it must also be more widely carried than the editor's)

# What each answer (0-3) is worth, and the little that coverage and freshness add.
WORTH = {"consequence": 1.0, "substance": 0.8, "insight": 0.9, "new": 0.5, "clarity": 0.4}
CREDIBLE = {1: 0.0, 2: 0.5}      # outlets carrying it; three or more all count the same
CREDIBLE_MAX, FRESH = 0.8, 1.0
RISING = 0.5         # a nudge for a story outlets are picking up right now (rising.py): it settles close calls, no more


def value(s, j):
    return round(sum(w * j[q] for q, w in WORTH.items()) + CREDIBLE.get(s["reach"], CREDIBLE_MAX)
                 + FRESH * math.exp(-s["age"] / learn.FRESH_H), 2)


def load(now):
    """(the picks, their age in hours), or (None, why not)."""
    if os.environ.get("LP_EDITOR", "on").strip().lower() == "off":
        return None, "switched off"
    try:
        d = json.loads(PICKS.read_text(encoding="utf-8"))
        at = datetime.strptime(d["at"], "%Y-%m-%dT%H%MZ").replace(tzinfo=timezone.utc)
        for p in d["stories"]:
            if not (p["links"] and isinstance(p["link"], str) and p["section"] in ("domestic", "international", "tech", "culture")
                    and all(isinstance(p[q], (int, float)) and 0 <= p[q] <= 3 for q in WORTH)):
                raise ValueError("a pick is incomplete")
    except OSError:
        return None, "no picks"
    except (ValueError, KeyError, TypeError) as e:
        return None, f"unreadable picks ({type(e).__name__}: {e})"
    try:  # which outlet wrote each headline it chose
        listed = json.loads(JUDGED.read_text(encoding="utf-8"))
        wrote = {h["title"]: h["credit"] for s in listed["stories"] + listed.get("more", []) for h in s.get("headlines") or [s]}
    except (OSError, ValueError, KeyError, TypeError):
        wrote = {}
    for p in d["stories"]:
        p["credit"] = wrote.get(p.get("title"))
    age = (now - at).total_seconds() / 3600
    if not -0.5 <= age <= MAX_AGE_H:
        return None, f"picks are {age:.0f}h old"
    return d, max(age, 0)


def match(ranked, picks):
    """{story id: pick}: each pick goes to the story sharing the most links with it. A story's id is its newest
    link's, so it changes as outlets update; the links it shares with this morning's version don't."""
    pairs = sorted(((len(s["links"] & set(p["links"])), -n, s["id"]) for n, p in enumerate(picks) for s in ranked), reverse=True)
    out, used = {}, set()
    for shared, n, sid in pairs:
        if not shared:
            break
        if sid not in out and n not in used:
            out[sid] = picks[-n]
            used.add(n)
    return out


def headline(s, p, seen):
    """Show the outlet's headline the editor chose (p), seen hours ago, unless it is out of date: the story has news well
    after the editor looked. However old the article, the editor chose it knowing what was out by then. One that has only
    left its outlet's feed is still there to read. Failing that, take the remaining headline that says about the same:
    otherwise the newest outlet's wording, however loaded, would take over."""
    from build import ALIKE, alike
    old = {k: s[k] for k in ("title", "credit", "link", "age")}
    newest = min([s["age"]] + [a["age"] for a in s["also"] if "age" in a])
    v = next((a for a in [old] + s["also"] if a["link"] == p["link"] and a.get("title")), None)
    title = p.get("title", "")
    if not v and title and p.get("credit") and seen <= newest + HEADLINE_H:
        v = {"title": title, "credit": p["credit"], "link": p["link"], "age": seen}
    if not v:
        near = [a for a in [old] + s["also"] if a.get("title") and a.get("age", newest) <= newest + HEADLINE_H]
        v = max(near, key=lambda a: alike(title, a["title"]), default=None)
        if not v or alike(title, v["title"]) < ALIKE:
            return False
    if min(v["age"], seen) > newest + HEADLINE_H:
        return False
    if v is not old:
        s["also"] = [old] + [a for a in s["also"] if a is not v]
        s.update({k: v[k] for k in ("title", "credit", "link")})  # the age shown stays the story's own
    s["edited"] = True
    return True


def apply(ranked, now):
    """Reorder ranked in place by the editor's picks. Returns the main story's id, or None to choose it as before."""
    from build import HARD_NEWS, PER_SECTION, SECTIONS
    d, age = load(now)
    if not d:
        print("editor: not used,", age)
        return None
    got = match(ranked, d["stories"])
    if len(got) < 5:
        print(f"editor: not used, only {len(got)} of its stories are still running")
        return None
    by_id = {s["id"]: s for s in ranked}
    for sid, p in got.items():
        by_id[sid]["section"] = p["section"]
    doubles = {sid for sid, p in got.items() if p.get("same_as") and any(q["id"] == p["same_as"] for q in got.values())}
    ranked[:] = [s for s in ranked if s["id"] not in doubles]
    titled = sum(headline(by_id[sid], p, age) for sid, p in got.items() if sid not in doubles)
    lead = next((sid for sid, p in got.items() if p["id"] == d["lead"] and sid not in doubles), None)

    fresh = [s for s in ranked if s["id"] not in got and s["reach"] >= (NEW_REACH if s["first"] < age else GROWN_REACH)]
    big = max((s for s in fresh if s["section"] in HARD_NEWS and s["reach"] >= NEW_LEAD_REACH
               and not s["title"].rstrip(" ’”'\"").endswith("?")), key=lambda s: s["reach"], default=None)
    if big and (not lead or big["reach"] > by_id[lead]["reach"]):
        print(f"editor: a bigger story broke since: {big['title']}")
        lead = big["id"]
    order = []
    for key in SECTIONS:
        here = [s for s in ranked if s["section"] == key and s["id"] != lead]
        judged = sorted((s for s in here if s["id"] in got), key=lambda s: -value(s, got[s["id"]]) - RISING * bool(s.get("rising")))
        weak = lambda s: value(s, got[s["id"]]) < WEAK
        live = sorted((s for s in here if s["id"] not in got), key=lambda s: -s["s"])
        new = sorted((s for s in live if s in fresh), key=lambda s: not s.get("rising"))[:len(NEW_SLOTS)]  # rising ones first
        row = [s for s in judged if not weak(s)]
        for at, s in zip(NEW_SLOTS, new):
            row.insert(at, s)
        # What's left fills the section: unjudged stories in the usual order, then those the editor thought little of.
        row += [s for s in live if s not in new] + [s for s in judged if weak(s)]
        order.append(row)
        print(f"editor: {key}: {sum(s['id'] in got for s in row[:PER_SECTION])} of {len(row[:PER_SECTION])} shown are its picks, "
              f"{sum(s in new for s in row[:PER_SECTION])} newer")
    # s["s"] is a story's rank on the page (see learn.place): restate it so each section comes out in this order.
    for row in order:
        for i, s in enumerate(row):
            s["s"] = round(1 - i / max(len(row), 1), 5)
    if lead:
        by_id[lead]["s"] = 1.0
    print(f"editor: picks from {d['at']} ({age:.1f}h ago), {len(got)}/{len(d['stories'])} still running, "
          f"{titled} headlines chosen, {len(doubles)} doubles dropped, main story {'kept' if lead else 'gone'}")
    return lead
