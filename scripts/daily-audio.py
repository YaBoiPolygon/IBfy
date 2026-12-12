#!/usr/bin/env python3
"""
Daily IBfy audio job (free tier friendly).

Order: the Physics D.3/D.4/E.1-E.4 batch first, then the rest of Physics HL,
then Chemistry HL, then Math AA HL.

Each run:
  1. Builds the queue of episodes that have a transcript but no MP3 yet.
  2. Renames old MAYA/JONAH hosts to SOFIA/LUCAS in those transcripts.
  3. Generates MP3s until the free daily quota of each TTS model runs out
     (10/day on gemini-3.8-flash-lite-tts + 10/day on gemini-3.8-flash-tts).
  4. Prints a status report (what's done, what's left, transcripts still missing).

Usage:
  python scripts/daily-audio.py            # generate
  python scripts/daily-audio.py --status   # report only
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "src" / "content"
SUBJECT_ORDER = ["physics-hl", "chemistry-hl", "math-aa-hl"]
PRIORITY_PLAYLISTS = [
    "phy-charges-in-fields",
    "phy-induction",
    "phy-atomic-structure",
    "phy-photoelectric",
    "phy-matter-waves",
    "phy-radioactive-decay",
    "phy-fission",
]
MODELS = ["gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"]


def ordered_episodes():
    """Return [(subject, playlist_id, track_id)] in the order we want audio made."""
    out = []
    for sid in SUBJECT_ORDER:
        sdir = CONTENT / sid
        subject = yaml.safe_load((sdir / "subject.yaml").read_text(encoding="utf-8"))
        topic_rank = {t["id"]: i for i, t in enumerate(subject.get("topics", []))}
        pls = []
        for f in (sdir / "playlists").glob("*.yaml"):
            p = yaml.safe_load(f.read_text(encoding="utf-8"))
            pls.append(p)
        def rank(p):
            pri = PRIORITY_PLAYLISTS.index(p["id"]) if p["id"] in PRIORITY_PLAYLISTS else 999
            return (pri, topic_rank.get(p.get("topic"), 999), p.get("order", 999), p["id"])
        for p in sorted(pls, key=rank):
            for t in p.get("tracks") or []:
                out.append((sid, p["id"], t["id"]))
    return out


def paths(sid, tid):
    return CONTENT / sid / "transcripts" / f"{tid}.txt", CONTENT / sid / "audio" / f"{tid}.mp3"


def rename_hosts(tx: Path):
    s = tx.read_text(encoding="utf-8")
    s2 = re.sub(r"^MAYA:", "SOFIA:", s, flags=re.M)
    s2 = re.sub(r"^JONAH:", "LUCAS:", s2, flags=re.M)
    s2 = re.sub(r"\bMaya\b", "Sofia", s2)
    s2 = re.sub(r"\bJonah\b", "Lucas", s2)
    if s2 != s:
        tx.write_text(s2, encoding="utf-8")


def status(eps):
    total = len(eps)
    have_audio = [e for e in eps if paths(e[0], e[2])[1].exists()]
    have_tx = [e for e in eps if paths(e[0], e[2])[0].exists()]
    queue = [e for e in eps if paths(e[0], e[2])[0].exists() and not paths(e[0], e[2])[1].exists()]
    missing_tx = [e for e in eps if not paths(e[0], e[2])[0].exists()]
    print("=== IBfy audio status ===")
    for sid in SUBJECT_ORDER:
        se = [e for e in eps if e[0] == sid]
        a = sum(1 for e in se if paths(sid, e[2])[1].exists())
        t = sum(1 for e in se if paths(sid, e[2])[0].exists())
        print(f"  {sid:14s} episodes={len(se):4d}  transcripts={t:4d}  audio={a:4d}")
    print(f"  TOTAL audio {len(have_audio)}/{total}, ready-to-voice queue={len(queue)}, transcripts missing={len(missing_tx)}")
    if missing_tx:
        print("  Next transcripts to write (in order):")
        for sid, pid, tid in missing_tx[:25]:
            print(f"    {sid}/{pid} -> {tid}")
    return queue, missing_tx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    eps = ordered_episodes()
    queue, _ = status(eps)
    if args.status or not queue:
        return

    for model in MODELS:
        queue = [e for e in eps if paths(e[0], e[2])[0].exists() and not paths(e[0], e[2])[1].exists()]
        if not queue:
            break
        batch = queue[:10]
        for sid, _, tid in batch:
            rename_hosts(paths(sid, tid)[0])
        print(f"\n=== {model}: voicing up to {len(batch)} episodes ===")
        cmd = [sys.executable, str(ROOT / "scripts" / "generate-audio.py"),
               "--model", model, "--delay", "22", "--max-dollars", "100000",
               *[str(paths(sid, tid)[0]) for sid, _, tid in batch]]
        subprocess.run(cmd)  # stops by itself when the model's daily quota is used up

    print()
    status(eps)


if __name__ == "__main__":
    main()
