"""The editor's last look: before the page is published, a model reads the headlines about to go out and
answers two narrow questions: are these two headlines (found by shared names and words) the same news event,
and which section does each headline belong in? build.py folds each double into the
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
MAX_CHANGES = 6      # merges per run; an answer with more than that has lost the thread and is set aside
MAX_MOVES = 12       # moves per run, the same way (the page's own filing is rougher than its grouping)
MODEL = "@cf/mistralai/mistral-small-3.1-24b-instruct"  # the 8B model and Llama 70B both judged poorly in trials
SECTION_HELP = {
    "domestic": "U.S. News: American politics, government, courts, crime, weather, health and people in the U.S.",
    "international": "International News: other countries, wars, diplomacy, and the U.S. abroad",
    "tech": "Tech & Business: technology, science, companies, markets, jobs and the economy",
    "culture": "Arts & Culture: film, TV, music, books, art, religion, sports, food, family and ideas",
}
SYSTEM = "You are the night editor of a news front page, checking it before it is published. Answer in JSON."
PAIRS = 25           # most candidate pairs asked about per run
SAME_SCHEMA = {"type": "object", "properties": {"answers": {"type": "array", "items": {"type": "object", "properties": {
    "pair": {"type": "integer"}, "same": {"type": "boolean"}}, "required": ["pair", "same"]}}}, "required": ["answers"]}
FILE_SCHEMA = {"type": "object", "properties": {"sections": {"type": "array", "items": {"type": "object", "properties": {
    "n": {"type": "integer"}, "section": {"type": "string", "enum": list(SECTION_HELP)}}, "required": ["n", "section"]}}},
    "required": ["sections"]}


def words(title, stop):
    return {w for w in re.findall(r"[a-z0-9]+", title.lower().replace("’", "'")) if len(w) > 3 and w not in stop}


def candidates(shown, stop):
    """Pairs worth asking about: headlines sharing a rare name or word, or two words of any kind. A name that is in
    half the news (Trump) doesn't make a pair on its own."""
    ws = [words(s["title"], stop) for s in shown]
    common = {w for w in set().union(*ws) if sum(w in x for x in ws) > 4}
    out = []
    for i in range(len(shown)):
        for j in range(i + 1, len(shown)):
            both = ws[i] & ws[j]
            if len(both) >= 2 or both - common:
                out.append((len(both - common), len(both), i, j))
    return [(i, j) for *_, i, j in sorted(out, reverse=True)[:PAIRS]]


def same_prompt(shown, pairs):
    lines = "\n".join(f"Pair {k}:\n  A: {shown[i]['title']}\n  B: {shown[j]['title']}" for k, (i, j) in enumerate(pairs, 1))
    return ("For each pair of headlines, answer same=true only if A and B report the SAME specific news event "
            "(the same announcement, ruling, death, speech, report or incident, told by two outlets). Sharing a person, "
            "company or topic is not enough: two different developments in one ongoing story are same=false.\n\n" + lines)


def file_prompt(shown):
    secs = "\n".join(f"- {k}: {v}" for k, v in SECTION_HELP.items())
    lines = "\n".join(f"{n}. {s['title']}" for n, s in enumerate(shown, 1))
    return (f"Put each headline in the one section a reader would look for it in.\nSections:\n{secs}\n\n"
            f"Headlines:\n{lines}")


def merge(ranked, a, b, outlet, gone, changes):
    keep, drop = sorted((a, b), key=lambda s: (-s["s"], -s["score"]))
    have = {outlet(keep["credit"])} | {outlet(x["credit"]) for x in keep["also"]}
    for x in [{"credit": drop["credit"], "link": drop["link"]}] + drop["also"]:
        if outlet(x["credit"]) not in have:
            have.add(outlet(x["credit"]))
            keep["also"].append(x)
    keep["links"] |= drop["links"]
    keep["first"] = max(keep["first"], drop["first"])
    keep["reach"] = max(keep["reach"], drop["reach"], len(have))
    gone.add(drop["id"])
    changes.append({"merge": drop["title"], "into": keep["title"]})


def apply(ranked, shown, pairs, same, filed, banner_id):
    """Fold doubles into the higher-ranked headline and move misfiled ones. Returns what changed."""
    from build import outlet
    changes, gone = [], set()
    yes = [pairs[a["pair"] - 1] for a in (same or {}).get("answers", [])
           if isinstance(a, dict) and a.get("same") is True and isinstance(a.get("pair"), int) and 1 <= a["pair"] <= len(pairs)]
    if len(yes) > MAX_CHANGES:
        print(f"review: set aside {len(yes)} doubles: too many to be right")
        yes = []
    for i, j in yes:
        if shown[i]["id"] not in gone and shown[j]["id"] not in gone:
            merge(ranked, shown[i], shown[j], outlet, gone, changes)
    moves = []
    for f in (filed or {}).get("sections", []):
        n, to = (f.get("n"), f.get("section")) if isinstance(f, dict) else (None, None)
        if isinstance(n, int) and 1 <= n <= len(shown) and to in SECTION_HELP:
            s = shown[n - 1]
            if s["section"] != to and s["id"] not in gone and s["id"] != banner_id and all(m[0] is not s for m in moves):
                moves.append((s, to))
    if len(moves) > MAX_MOVES:
        print(f"review: set aside {len(moves)} moves: too many to be right:",
              "; ".join(f"{m[0]['title'][:60]} -> {m[1]}" for m in moves))
        moves = []
    for s, to in moves:
        changes.append({"move": s["title"], "from": s["section"], "to": to})
        s["section"] = to
    ranked[:] = [s for s in ranked if s["id"] not in gone]
    return changes


def review(ranked, banner, sections, stop):
    """Check the headlines about to be shown; change ranked in place. Quietly does nothing without a model."""
    if not (os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN")):
        return []
    import tagger  # its Workers AI call; imported here so build.py runs without it
    shown = [banner] if banner else []
    for key in sections:
        shown += sorted((s for s in ranked if s is not banner and s["section"] == key), key=lambda s: -s["s"])[:LOOK]
    cf = (os.environ["CF_ACCOUNT_ID"], os.environ["CF_API_TOKEN"])
    models = [m.strip() for m in (os.environ.get("LP_REVIEW_MODEL") or MODEL).split(",") if m.strip()]
    pairs = candidates(shown, stop)
    bid = banner["id"] if banner else None

    def ask(m):
        same = tagger.ask(cf, SYSTEM, same_prompt(shown, pairs), {"name": "same", "schema": SAME_SCHEMA},
                          model=m, max_tokens=900) if pairs else {}
        filed = tagger.ask(cf, SYSTEM, file_prompt(shown), {"name": "sections", "schema": FILE_SCHEMA},
                           model=m, max_tokens=1500)
        return same, filed

    if os.environ.get("LP_REVIEW_DRY", "").lower() == "true":
        print("review (dry run, page unchanged). Headlines it saw:")
        for n, s in enumerate(shown, 1):
            print(f"  {n}. [{s['section']}] {s['title']}")
        print("review pairs asked:", [(i + 1, j + 1) for i, j in pairs])
        for m in models:  # each model on the same page; nothing changes
            before = dict(tagger.USED)
            try:
                same, filed = ask(m)
            except Exception as e:
                print(f"== {m}: unavailable: {type(e).__name__}: {str(e)[:300]}")
                continue
            print(f"== {m} (tokens in {tagger.USED['in'] - before['in']}, out {tagger.USED['out'] - before['out']})")
            r2, at = copy.deepcopy(ranked), {id(s): i for i, s in enumerate(ranked)}
            for c in apply(r2, [r2[at[id(s)]] for s in shown], pairs, same, filed, bid):
                print("would:", json.dumps(c, ensure_ascii=False))
        return []
    try:
        same, filed = ask(models[0])
    except Exception as e:  # the page goes out as built
        print(f"review unavailable: {type(e).__name__}: {str(e)[:200]}")
        return []
    changes = apply(ranked, shown, pairs, same, filed, bid)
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
