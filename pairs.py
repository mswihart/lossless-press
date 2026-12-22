"""Story pairs for Max to judge: which of two matters more? The answers teach the front page editor, and measure it.

    python3 pairs.py          make this round's pairs from the editor's latest judgments (site/desk.html, site/pairs.json)
    python3 pairs.py --pull   download the answers into trial/choices.enc, for the editor's brief (memory.py)

The answers are private and this repository is not, so they are kept here locked: anyone can lock with desk.pem, but only
the editor's scheduled task has the key that opens them (LP_DESK_KEY).

Every answer first tests the editor, which scored both stories before Max saw them, and then teaches it. One in HOLD is
kept back: it counts in the score, but never appears in this repository, where the editor could read it. Those stay in
the site's database as an exam for comparing models or instructions. No AI here.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import random
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import build
from picks import WORTH, value

HERE = Path(__file__).parent
JUDGED = HERE / "judged.json"          # the list the editor judged (from its branch), and picks.json, what it made of it
CHOICES = HERE / "trial" / "choices.enc"
LOCK = HERE / "desk.pem"
KINDS = (("lead", 1), ("contested", 4), ("close", 6), ("any", 4))  # pairs per round; the mix stays fixed so rounds compare
HOLD = 5
CLOSE = 1.5                            # points apart, of about 12.6, that count as a close call
TOP, FIELD = 24, 40                    # the best stories, from which close calls, and the unsorted pairs, are drawn


def stories(picks, judged):
    """The stories the editor judged, best first, as a pair shows them. Doubles are left out."""
    seen = {s["id"]: s for s in judged["stories"] + judged.get("more", [])}
    out = []
    for p in picks["stories"]:
        s = seen.get(p["id"])
        if not s or p.get("same_as"):
            continue
        said = next((c["summary"] for c in s.get("coverage", []) if c.get("summary")), "")
        mine = next((c["summary"] for c in s.get("coverage", []) if c["headline"] == p["title"] and c.get("summary")), said)
        out.append({"id": p["id"], "title": p["title"], "link": p["link"], "summary": mine[:320], "section": p["section"],
                    "reach": s["reach"], "why": p["why"], "total": value(s, p), "scores": {q: p[q] for q in WORTH}})
    return sorted(out, key=lambda s: -s["total"])


def make(picks, judged):
    """This round's pairs. The same judgments always give the same pairs, and no story is in two of them."""
    rng, pool, used, out = random.Random(picks["at"]), stories(picks, judged), set(), []

    def add(kind, a, b):
        used.update((a["id"], b["id"]))
        a, b = rng.sample((a, b), 2)  # which one is on top must say nothing
        out.append({"id": hashlib.sha1(f"{picks['at']} {a['id']} {b['id']}".encode()).hexdigest()[:10],
                    "at": picks["at"], "kind": kind, "a": a, "b": b})

    free = lambda of: [s for s in of if s["id"] not in used]
    lead = next((s for s in pool if s["id"] == picks["lead"]), None)
    rivals = [s for s in pool if s is not lead and s["section"] in build.EDITOR_LEADS][:4]
    if lead and rivals:
        add("lead", lead, rng.choice(rivals))
    count = dict(KINDS)
    # Contested: the editor put one far above the other, but far more outlets carry the other.
    place = {s["id"]: n for n, s in enumerate(sorted(pool, key=lambda s: -s["reach"]))}
    gap = {s["id"]: place[s["id"]] - n for n, s in enumerate(pool)}  # above 0: the editor rates it higher than its coverage
    for _ in range(count["contested"]):
        left = sorted(free(pool), key=lambda s: -gap[s["id"]])
        if len(left) > 1 and gap[left[0]["id"]] > 0 > gap[left[-1]["id"]]:
            add("contested", left[0], left[-1])
    for _ in range(count["close"]):
        left = free(pool[:TOP])
        near = [(a, b) for i, a in enumerate(left) for b in left[i + 1:] if 0 < a["total"] - b["total"] <= CLOSE]
        if near:
            add("close", *rng.choice(near))
    for _ in range(count["any"]):
        left = free(pool[:FIELD])
        if len(left) > 1:
            add("any", *rng.sample(left, 2))
    rng.shuffle(out)
    return out


def held(pair_id, secret):
    """Is this pair part of the exam? Keyed, so the repository can't tell which are."""
    return int(hmac.new(secret.encode(), pair_id.encode(), "sha256").hexdigest(), 16) % HOLD == 0


def agrees(c):
    """Did the editor's scores put Max's choice first? None when either saw no difference."""
    a, b = c["pair"]["a"]["total"], c["pair"]["b"]["total"]
    return None if c["pick"] == "same" or a == b else (c["pick"] == "a") == (a > b)


def score(answers):
    """{round: [agreed, of]}, over every answer, the exam included."""
    out = {}
    for c in answers:
        if (ok := agrees(c)) is not None:
            n = out.setdefault(c["pair"]["at"], [0, 0])
            n[0], n[1] = n[0] + ok, n[1] + 1
    return dict(sorted(out.items()))


def taught(answers, secret):
    """The answers the editor may learn from, newest first, in short form."""
    out = []
    for c in sorted(answers, key=lambda c: -c["t"]):
        if held(c["id"], secret):
            continue
        p, first = c["pair"], c["pick"] != "b"
        won, lost = (p["a"], p["b"]) if first else (p["b"], p["a"])
        brief = lambda s: {k: s[k] for k in ("title", "section", "total", "why")}
        out.append({"id": "C" + c["id"][:6], "at": p["at"], "equal": c["pick"] == "same", "chose": brief(won), "over": brief(lost),
                    "agreed": agrees(c), "why": " ".join(c["why"].split())[:500]})
    return out


def lock(data):
    return subprocess.run(["openssl", "cms", "-encrypt", "-binary", "-aes256", "-outform", "PEM", str(LOCK)],
                          input=json.dumps(data, ensure_ascii=False).encode(), capture_output=True, check=True).stdout


def unlock(locked, key):
    """The answers, opened with the short form of the private key: its 32 bytes, in URL-safe base64."""
    raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
    der = bytes.fromhex("30310201010420") + raw + bytes.fromhex("a00a06082a8648ce3d030107")  # as OpenSSL reads a P-256 key
    pem = "-----BEGIN EC PRIVATE KEY-----\n" + base64.encodebytes(der).decode() + "-----END EC PRIVATE KEY-----\n"
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "key").touch(0o600)
        (Path(d) / "key").write_text(pem)
        done = subprocess.run(["openssl", "cms", "-decrypt", "-binary", "-inform", "PEM", "-inkey", f"{d}/key", "-recip", str(LOCK)],
                              input=locked, capture_output=True, check=True)
    return json.loads(done.stdout)


def pull():
    url, secret = os.environ.get("LP_VOTES_URL"), os.environ.get("LP_EXPORT_TOKEN")
    if not (url and secret):
        return print("pairs: no address or token, answers not collected")
    req = urllib.request.Request(url.replace("/api/votes", "/api/choices"),
                                 headers={"Authorization": f"Bearer {secret}", "User-Agent": "lossless-press"})
    with urllib.request.urlopen(req, timeout=30) as r:
        answers = json.loads(r.read(50_000_000))
    CHOICES.parent.mkdir(exist_ok=True)
    CHOICES.write_bytes(lock({"score": score(answers), "choices": taught(answers, secret)}))
    print(f"pairs: {len(answers)} answers so far")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pull", action="store_true", help="download the answers instead")
    if ap.parse_args().pull:
        return pull()
    from picks import PICKS
    site = HERE / "site"
    (site / "desk.html").write_text((HERE / "desk.html").read_text(encoding="utf-8"), encoding="utf-8")
    picks, judged = (json.loads(p.read_text(encoding="utf-8")) for p in (PICKS, JUDGED))
    if picks["at"] != judged["at"]:
        raise SystemExit(f"pairs: the picks ({picks['at']}) and the list ({judged['at']}) are from different runs")
    pairs = make(picks, judged)
    (site / "pairs.json").write_text(json.dumps({"made": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%MZ"), "at": picks["at"], "pairs": pairs}, ensure_ascii=False), encoding="utf-8")
    print(f"pairs: {len(pairs)} for {picks['at']}: " + ", ".join(f"{k} {sum(p['kind'] == k for p in pairs)}" for k, _ in KINDS))


if __name__ == "__main__":
    main()
