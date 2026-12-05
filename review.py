"""The editor's last look: before the page is published, a small model reads the headlines about to go out and
says which two are the same news event and which sit in the wrong section. build.py folds each double into the
higher-ranked headline (its outlets join that headline's count) and moves misfiled ones.

It can only merge or move headlines already on the page; it never writes or rewords anything. Answers that
don't check out are ignored, and if the model is unavailable the page goes out exactly as built.
Every change is kept in review.json (the last seven days) so its calls can be checked.

LP_REVIEW_DRY=true (the Rebuild workflow's "dry_review" box) logs what it would do without changing the page.

Needs CF_ACCOUNT_ID and CF_API_TOKEN (the same Workers AI token as tagger.py); without them it does nothing.
"""
import copy
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
LOG = HERE / "review.json"
LOOK = 12            # headlines per section the model sees: the ten shown plus two that step up after a merge
MAX_CHANGES = 6      # of each kind per run; an answer with more than that has lost the thread and is set aside
MODEL = "@cf/meta/llama-3.1-8b-instruct"
SECTION_HELP = {
    "domestic": "U.S. News: American politics, government, courts, crime, weather, health and people in the U.S.",
    "international": "International News: other countries, wars, diplomacy, and the U.S. abroad",
    "tech": "Tech & Business: technology, science, companies, markets, jobs and the economy",
    "culture": "Arts & Culture: film, TV, music, books, art, religion, sports, food, family and ideas",
}
SYSTEM = ("You are the night editor of a news front page. You check the page before it is published. "
          "Be conservative: only report what you are sure of. Answer in JSON.")
SCHEMA = {"type": "object", "properties": {
    "same": {"type": "array", "items": {"type": "array", "items": {"type": "integer"}}},
    "move": {"type": "array", "items": {"type": "object", "properties": {
        "n": {"type": "integer"}, "to": {"type": "string", "enum": list(SECTION_HELP)}}, "required": ["n", "to"]}}},
    "required": ["same", "move"]}


def words(title, stop):
    return {w for w in re.findall(r"[a-z0-9]+", title.lower().replace("’", "'")) if len(w) > 3 and w not in stop}


def prompt(shown):
    secs = "\n".join(f"- {k}: {v}" for k, v in SECTION_HELP.items())
    lines = "\n".join(f"{n}. [{s['section']}] {s['title']}" for n, s in enumerate(shown, 1))
    return (f"Sections:\n{secs}\n\nHeadlines, numbered, each with its section:\n{lines}\n\n"
            "1. same: pairs of numbers whose headlines report the SAME specific news event (the same announcement, "
            "verdict, death, speech or report, told by two outlets). Not merely the same person, company or topic: "
            "two different developments in one ongoing story are NOT the same.\n"
            "2. move: headlines plainly in the wrong section, with the section they belong in. Almost every headline "
            "is already where it belongs; usually none or one or two are wrong. A story about the U.S. that touches "
            "business, tech or another country can stay where it is. Only list one a reader would find out of place.\n"
            "Return empty lists if nothing is wrong.")


def apply(ranked, shown, ans, stop, outlet):
    """Fold doubles into the higher-ranked headline and move misfiled ones. Returns what changed."""
    changes, gone = [], set()
    for k in ("same", "move"):
        if len(ans.get(k) or []) > MAX_CHANGES:
            print(f"review: set aside {len(ans[k])} '{k}' answers: too many to be right")
            ans[k] = []
    for pair in ans.get("same") or []:
        if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(n, int) and 1 <= n <= len(shown) for n in pair)):
            continue
        a, b = (shown[n - 1] for n in pair)
        if a is b or a["id"] in gone or b["id"] in gone:
            continue
        if not words(a["title"], stop) & words(b["title"], stop):
            print(f"review: refused same {pair}: no shared word")
            continue  # no shared name or word: too likely a guess
        keep, drop = sorted((a, b), key=lambda s: (-s["s"], -s["score"]))
        have = {outlet(keep["credit"])} | {outlet(x["credit"]) for x in keep["also"]}
        for x in [{"credit": drop["credit"], "link": drop["link"]}] + drop["also"]:
            if outlet(x["credit"]) not in have:
                have.add(outlet(x["credit"]))
                keep["also"].append(x)
        keep["reach"] = max(keep["reach"], drop["reach"], len(have))
        gone.add(drop["id"])
        changes.append({"merge": drop["title"], "into": keep["title"]})
    for mv in ans.get("move") or []:
        n, to = (mv.get("n"), mv.get("to")) if isinstance(mv, dict) else (None, None)
        if not (isinstance(n, int) and 1 <= n <= len(shown) and to in SECTION_HELP):
            continue
        s = shown[n - 1]
        if s["id"] in gone or s["section"] == to:
            continue
        changes.append({"move": s["title"], "from": s["section"], "to": to})
        s["section"] = to
    ranked[:] = [s for s in ranked if s["id"] not in gone]
    return changes


def review(ranked, banner, sections, stop, outlet):
    """Check the headlines about to be shown; change ranked in place. Quietly does nothing without a model."""
    if not (os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN")):
        return []
    import tagger  # its Workers AI call; imported here so build.py runs without it
    shown = [banner] if banner else []
    for key in sections:
        shown += sorted((s for s in ranked if s is not banner and s["section"] == key), key=lambda s: -s["s"])[:LOOK]
    cf = (os.environ["CF_ACCOUNT_ID"], os.environ["CF_API_TOKEN"])
    models = [m.strip() for m in (os.environ.get("LP_REVIEW_MODEL") or MODEL).split(",") if m.strip()]
    ask = lambda m: tagger.ask(cf, SYSTEM, prompt(shown), {"name": "review", "schema": SCHEMA}, model=m, max_tokens=1000)
    if os.environ.get("LP_REVIEW_DRY", "").lower() == "true":
        print("review (dry run, page unchanged). Headlines it saw:")
        for n, s in enumerate(shown, 1):
            print(f"  {n}. [{s['section']}] {s['title']}")
        for m in models:  # each model on the same page; nothing changes
            before = dict(tagger.USED)
            try:
                ans = ask(m)
            except Exception as e:
                print(f"== {m}: unavailable: {type(e).__name__}: {str(e)[:300]}")
                continue
            print(f"== {m} (tokens in {tagger.USED['in'] - before['in']}, out {tagger.USED['out'] - before['out']})")
            print("answer:", json.dumps(ans))
            r2, at = copy.deepcopy(ranked), {id(s): i for i, s in enumerate(ranked)}
            for c in apply(r2, [r2[at[id(s)]] for s in shown], ans, stop, outlet):
                print("would:", json.dumps(c, ensure_ascii=False))
        return []
    try:
        ans = ask(models[0])
    except Exception as e:  # the page goes out as built
        print(f"review unavailable: {type(e).__name__}: {str(e)[:200]}")
        return []
    changes = apply(ranked, shown, ans, stop, outlet)
    for c in changes:
        print("review:", json.dumps(c, ensure_ascii=False))
    print(f"review: {len(changes)} changes")
    now = datetime.now(timezone.utc)
    try:
        log = json.loads(LOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log = []
    cut = (now - timedelta(days=7)).isoformat(timespec="seconds")
    log = [r for r in log if r.get("at", "") >= cut]
    if changes:
        log.append({"at": now.isoformat(timespec="seconds"), "changes": changes})
    LOG.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    return changes
