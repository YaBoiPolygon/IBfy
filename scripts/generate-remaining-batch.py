#!/usr/bin/env python3
"""Resume generating remaining Sofia & Lucas MP3s for the Physics D.3/D.4 + E.1-E.4 batch."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TX_DIR = ROOT / "src" / "content" / "physics-hl" / "transcripts"
AU_DIR = ROOT / "src" / "content" / "physics-hl" / "audio"

PLAYLISTS = [
    "phy-charges-in-fields",
    "phy-atomic-structure",
    "phy-photoelectric",
    "phy-matter-waves",
    "phy-radioactive-decay",
    "phy-fission",
]

pending = []
for pid in PLAYLISTS:
    for tx in sorted(TX_DIR.glob(f"{pid}-*.txt")):
        mp3 = AU_DIR / f"{tx.stem}.mp3"
        if not mp3.exists():
            pending.append(tx)

if not pending:
    print("All target episodes already have audio!")
    sys.exit(0)

print(f"{len(pending)} episodes remaining.")
# Use up to 10/day on flash-lite-tts, then flash-tts for the next 10/day.
for model in ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"):
    rem = [p for p in pending if not (AU_DIR / f"{p.stem}.mp3").exists()]
    if not rem:
        break
    print(f"\n=== Running up to quota on {model} ({len(rem)} left) ===")
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "generate-audio.py"),
        "--model", model,
        "--delay", "22",
        "--max-dollars", "5.0",
        *[str(p) for p in rem],
    ]
    proc = subprocess.run(cmd)
    if proc.returncode == 0:
        break
    print(f"{model} stopped (code {proc.returncode}); continuing with next model if available...")
