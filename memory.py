"""What the front page editor remembers and what it has learned.

Each editor run starts from nothing, so everything it should carry from one day to the next is kept here, in four layers:

- taste.md (on main): the publisher's own rulings. The editor reads them and can never change them.
- trial/choices.enc (on main, locked; see pairs.py): which of two stories the publisher said matters more, and why. The one check
  on the editor's judgment that comes from outside it.
- trial/claude/lessons.json: rules of judgment the editor worked out from its own past calls. A new one is on trial
  until later days bear it out; one that is contradicted, or that nothing ever confirms, is dropped.
- trial/claude/journal.json: every call of the last KEEP_D days, with the reason given, so a run can see how
  its earlier calls look now.

`python3 trial.py --brief` prints all of it for the editor to read before it judges; trial.py --editor records the new
calls and applies what the run learned, by the rules below. No AI here: this is only the bookkeeping.
"""
import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import build
from picks import value

HERE = Path(__file__).parent
TASTE = HERE / "taste.md"
CHOICES = HERE / "trial" / "choices.enc"
JOURNAL = HERE / "trial" / "claude" / "journal.json"
LESSONS = HERE / "trial" / "claude" / "lessons.json"
KEEP_D = 14            # days of calls remembered
SHOW_LEADS = 8         # past main stories shown in the brief
GREW_BY, GREW_TO = 4, 6  # a story passed over that gained this many outlets, to at least this many, is worth a second look
LOW, HIGH = 6.5, 9.0   # what counts as passed over, and as pushed (picks.value: the most is about 12.6)
DIFFERED, AGREED = 30, 8  # the publisher's latest choices shown in the brief: against the editor's scores, and with them
MOST, MOST_NEW = 20, 1  # lessons kept at once, and new ones a run may propose
PROVEN = 2             # later days that must bear a lesson out before it counts as proven
TRIAL_D, IDLE_D = 10, 45  # a lesson on trial, or a proven one, is dropped after this many days without support


def read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def when(at):
    return datetime.strptime(at, "%Y-%m-%dT%H%MZ").replace(tzinfo=timezone.utc)


def days(a, b):
    return (when(b) - when(a)).total_seconds() / 86400


def key(link):
    return hashlib.sha1(link.encode()).hexdigest()[:8]  # the same short id a story gets from its link


def journal(at):
    """Past runs, oldest first, before `at`. Before there is a journal, the last picks sent to the page stand in for one."""
    runs = read(JOURNAL, None)
    if runs is None:
        d = read(JOURNAL.with_name("latest.json"), None)
        runs = [{"at": d["at"], "lead": d["lead"], "lead_why": d["lead_why"], "look_back": "", "stories": [
            {"id": p["id"], "title": p["title"], "section": p["section"], "why": p["why"], "reach": len(p["links"]), "keys": sorted(map(key, p["links"])),
             "total": value({"reach": len(p["links"]), "age": 0}, p)} for p in d["stories"]]}] if d else []
    return sorted((r for r in runs if r["at"] < at and days(r["at"], at) <= KEEP_D), key=lambda r: r["at"])


def same(old, s):
    """Is a story from the journal the one on today's list? By a shared article, or by most of a headline's words."""
    if old["keys"] & s["keys"]:
        return True
    shared = old["words"] & s["words"]
    return len(shared) >= 4 or (len(shared) == 3 and 3 / min(len(old["words"]), len(s["words"])) >= 0.6)


def threads(runs, today):
    """[(past call, today's story)] for the past calls that are still in the news, the latest call on each story."""
    out = {}
    for r in runs:
        for c in r["stories"]:
            old = {"keys": set(c["keys"]), "words": build.words(c["title"])}
            hit = next((s for s in today if s["keys"] & old["keys"]), None) or next((s for s in today if same(old, s)), None)
            if hit:
                first = out.get(hit["id"], (None, None, r["at"], 0))
                out[hit["id"]] = ({**c, "at": r["at"], "lead": c["id"] == r["lead"]}, hit, first[2], first[3] + 1)
    return list(out.values())


def lessons(at):
    """The lessons still standing at `at`."""
    d = read(LESSONS, {"next": 1, "lessons": [], "dropped": []})
    keep = []
    for x in d["lessons"]:
        last = max([x["since"]] + [e["at"] for e in x["for"]])
        proven = len({e["at"][:10] for e in x["for"]}) >= PROVEN
        why = None
        if len({e["at"][:10] for e in x["against"]}) > len({e["at"][:10] for e in x["for"]}):
            why = "contradicted"
        elif days(last, at) > (IDLE_D if proven else TRIAL_D):
            why = "never borne out" if not proven else "no longer comes up"
        if why:
            d["dropped"].append({"rule": x["rule"], "why": why, "at": at})
        else:
            keep.append({**x, "proven": proven})
    d["lessons"], d["dropped"] = keep, d["dropped"][-30:]
    return d


def choices():
    """The publisher's choices, if there are any and LP_DESK_KEY opens them. They are private: nothing about one may be written down."""
    from pairs import unlock
    none, key = {"score": {}, "choices": []}, os.environ.get("LP_DESK_KEY", "").strip()
    if not CHOICES.exists():
        return none
    if not key:
        return {**none, "locked": "LP_DESK_KEY is not set"}
    try:
        return unlock(CHOICES.read_bytes(), key)
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        return {**none, "locked": f"LP_DESK_KEY did not open them ({type(e).__name__})"}


def told(a):
    """Problems with answers that give away a private choice. The answers are published with the code."""
    said = " ".join(json.dumps(a, ensure_ascii=False).lower().split())
    return [f"{c['id']}: Max's reason is private; don't repeat it anywhere in your answers" for c in choices()["choices"]
            if len(c["why"].split()) >= 4 and json.dumps(c["why"], ensure_ascii=False)[1:-1].lower() in said]


def check(a, at, today):
    """Problems with the learning part of the editor's answers. today: the ids on this run's list. A model agreeing with
    itself is not evidence, so every point for or against a lesson must name what shows it: a story in today's news, or a
    choice of the publisher's, which can count only once for each lesson."""
    bad, standing = told(a), {x["id"]: x for x in lessons(at)["lessons"]}
    known, chosen = set(standing), {c["id"] for c in choices()["choices"]}
    spent = {(i, e.get("choice")) for i, x in standing.items() for k in ("for", "against") for e in x[k]}
    if not isinstance(a.get("look_back"), str) or not a["look_back"].strip():
        bad.append("look_back: missing (one or two plain sentences)")
    got = a.get("lessons") or {}
    if not isinstance(got, dict):
        return bad + ["lessons: must be an object"]
    new = got.get("new") or []
    if not isinstance(new, list) or len(new) > MOST_NEW or not all(
            isinstance(x, dict) and all(isinstance(x.get(k), str) and x[k].strip() for k in ("rule", "because")) for x in new):
        bad.append(f"lessons.new: at most {MOST_NEW}, each with rule and because")
    elif new and len(known) >= MOST:
        bad.append(f"lessons.new: there are already {MOST}; add none until one is dropped")
    elif any(len(x["rule"]) > 220 for x in new):
        bad.append("lessons.new: keep the rule under 220 characters")
    for k in ("for", "against"):
        for x in got.get(k) or []:
            if not (isinstance(x, dict) and x.get("id") in known
                    and (x.get("story") in today or x.get("story") in chosen and (x["id"], x["story"]) not in spent)
                    and isinstance(x.get("because"), str) and x["because"].strip()
                    and (x["story"] not in chosen or x["because"] == "private")):
                bad.append(f"lessons.{k}: each needs the id of a lesson in the brief, the story on today's list or the choice of the publisher's that shows it (a choice counts once for each lesson), and because (for a choice, only \"private\")")
                break
    return bad


def record(data, judged, named, lead, a, total):
    """Save this run's calls and apply what it learned. Running it twice for the same list changes nothing more."""
    at, line = data["at"], lambda t: " ".join(t.split())
    a_lasts = {x["id"]: x.get("lasts") for x in a["stories"]}
    calls = [{"id": s["id"], "title": named[s["id"]][0], "section": judged[s["id"]]["section"], "total": total(s, judged[s["id"]]),
              "why": judged[s["id"]]["why"], "lasts": a_lasts.get(s["id"]), "reach": s["reach"], "keys": sorted(map(key, s["links"]))}
             for s in data["stories"] if s["id"] in judged]
    runs = journal(at)
    write(JOURNAL, runs + [{"at": at, "lead": lead, "lead_why": line(a["lead_why"])[:300],
                            "look_back": line(a["look_back"])[:500],
                            # what this run was working from, so a change in its judgment can be traced to its cause
                            "brief": hashlib.sha1((HERE / "editor.md").read_bytes() + (TASTE.read_bytes() if TASTE.exists() else b"")).hexdigest()[:8],
                            "lessons": [x["id"] for x in lessons(at)["lessons"]], "model": line(str(a.get("model") or "?"))[:40],
                            "stories": calls}])
    titles = {s["id"]: s["title"] for s in data["stories"] + data.get("more", [])}
    picked = {c["id"]: "a private choice of the publisher's" for c in choices()["choices"]}
    d = lessons(at)
    if d.get("at") == at:
        return
    got, note = a.get("lessons") or {}, lambda x: {
        "at": at, "story": titles.get(x["story"]) or picked.get(x["story"]), "because": line(x["because"])[:240],
        **({"choice": x["story"]} if x["story"] in picked else {})}
    for x in d["lessons"]:
        for k in ("for", "against"):
            x[k] += [note(e) for e in got.get(k) or [] if e["id"] == x["id"]][:1]
    for x in got.get("new") or []:
        d["lessons"].append({"id": f"L{d['next']}", "rule": line(x["rule"]), "since": at, "because": line(x["because"])[:240],
                             "for": [], "against": []})
        d["next"] += 1
    d["at"] = at
    write(LESSONS, d)


def chosen(d):
    """The publisher's choices between two stories, for the brief: the ones that went against the editor first."""
    if d.get("locked"):
        return ["## The publisher's choices between two stories", "", f"Locked: {d['locked']}. Judge without them, and say so in your last message.", ""]
    if not d["choices"]:
        return []
    def tell(c):
        a, b = c["chose"], c["over"]
        why = f" Max's reason: {c['why']}" if c["why"] else ""
        if c["equal"]:
            return f"- {c['id']}: \"{a['title']}\" (you gave {a['total']}) and \"{b['title']}\" ({b['total']}) matter about equally.{why}"
        return (f"- {c['id']}: \"{a['title']}\" (you gave {a['total']}: {a['why']}) matters more than \"{b['title']}\" ({b['total']}: {b['why']}).{why}")
    differed = [c for c in d["choices"] if c["agreed"] is False or c["equal"] and c["why"]][:DIFFERED]
    # Agreement teaches less, unless it comes with a reason.
    agreed = sorted((c for c in d["choices"] if c["agreed"]), key=lambda c: not c["why"])[:AGREED]
    n = [sum(x) for x in zip(*d["score"].values())] or [0, 0]
    last = list(d["score"].items())[-1] if d["score"] else None
    return ["## The publisher's choices between two stories", "",
            "Max saw both stories without your scores and said which matters more. Look for the reasoning several of them share; "
            "don't favor their topics, people or sides.", "",
            "These are private, and everything you write is public: never quote, describe or hint at a choice or its reason in any file, "
            "commit or message.", "",
            f"Your scores agreed with Max on {n[0]} of {n[1]}" + (f", and on {last[1][0]} of {last[1][1]} in the latest set." if last else "."), "",
            "Against your scores:", "", *([tell(c) for c in differed] or ["None."]), "",
            "With your scores:", "", *([tell(c) for c in agreed] or ["None."]), ""]


def brief(data):
    """Everything the editor should know before judging today's list, as plain text."""
    at, runs, d = data["at"], journal(data["at"]), lessons(data["at"])
    today = [{**s, "keys": set(map(key, s["links"])), "words": build.words(s["title"])} for s in data["stories"] + data.get("more", [])]
    out = ["# Before you judge", "", "## The publisher's rulings (these come first, always)", "",
           TASTE.read_text(encoding="utf-8").strip() if TASTE.exists() else "None yet.", "",
           *chosen(choices()), "## Lessons from your own past calls", ""]
    for x in d["lessons"]:
        out.append(f"- {x['id']} ({'proven' if x['proven'] else 'on trial'}, {len(x['for'])} for, {len(x['against'])} against): {x['rule']}"
                   f" First seen: {x['because']}")
    if not d["lessons"]:
        out.append("None yet.")
    if d["dropped"]:
        out += ["", "Dropped, don't propose again without new evidence: " + "; ".join(f"{x['rule']} ({x['why']})" for x in d["dropped"][-8:])]
    seen = threads(runs, today)
    now_of = {(c["at"], c["id"]): s for c, s, _, _ in seen}
    out += ["", "## Your last main stories", "",
            "These are your own calls, not proven right. Don't repeat one because you made it before.", ""]
    for r in runs[-SHOW_LEADS:]:
        c = next((c for c in r["stories"] if c["id"] == r["lead"]), None)
        if not c:
            continue
        s = now_of.get((r["at"], c["id"])) or next((s for s in today if same({"keys": set(c["keys"]), "words": build.words(c["title"])}, s)), None)
        out.append(f"- {r['at'][:10]} {r['at'][11:13]}h: {c['title']}. Why then: {r['lead_why']} "
                   + (f"Now ({s['id']}, {c['reach']} outlets then, {s['reach']} now): {s['title']}" if s else "Now: not on today's list."))
    if not runs:
        out.append("This is your first run with a memory.")
    grew = [x for x in seen if x[0]["total"] < LOW and x[1]["reach"] >= max(GREW_TO, x[0]["reach"] + GREW_BY)]
    out += ["", "## Passed over, but grew since", "",
            "Being carried more widely doesn't prove you wrong. Ask whether the story turned out to matter.", ""]
    out += [f"- {s['id']}: you gave \"{c['title']}\" {c['total']} on {c['at'][:10]} (\"{c['why']}\"), {c['reach']} outlets then, {s['reach']} now: {s['title']}"
            for c, s, _, _ in grew] or ["None."]
    out += ["", "## Still running", "", "A story you have pushed before earns its place again only with something new.", ""]
    out += [f"- {s['id']}: judged {n} time{'s' * (n != 1)} since {first[:10]}, last {c['total']}{', as the main story' if c['lead'] else ''}{', and you said it would last: ' + c['lasts'] if c.get('lasts') else ''}: {c['title']}"
            for c, s, first, n in sorted(seen, key=lambda x: -x[0]["total"]) if c["total"] >= HIGH] or ["None."]
    if runs and runs[-1].get("look_back"):
        out += ["", "## Your note to yourself last time", "", runs[-1]["look_back"]]
    marks = [(s, s.get("marks")) for s in today if s.get("marks")]
    out += ["", "## Readers' marks on today's stories", "", "Few readers mark stories, so take these as a hint, not a verdict.", ""]
    out += [f"- {s['id']}: {m['signal']} signal, {m['noise']} noise: {s['title']}" for s, m in marks] or ["None."]
    return "\n".join(out) + "\n"
