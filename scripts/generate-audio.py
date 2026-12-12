#!/usr/bin/env python3
"""Generate two-host MP3 podcast audio from IBfy .txt transcripts via Gemini TTS."""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import imageio_ffmpeg

ROOT = Path(__file__).resolve().parent.parent
USAGE_LOG = ROOT / "scripts" / ".audio-usage.local.json"

DEFAULT_VOICES = {
    "SOFIA": "Erinome",
    "LUCAS": "Ludo",
    "MAYA": "Erinome",
    "JONAH": "Ludo",
}

MODEL_RATES = {
    "gemini-3.8-flash-tts": {"in_per_m": 0.50, "out_per_m": 9.00},
    "gemini-3.8-flash-lite-tts": {"in_per_m": 0.50, "out_per_m": 6.00},
    "gemini-3.1-flash-tts-preview": {"in_per_m": 0.50, "out_per_m": 10.00},
    "gemini-2.5-flash-preview-tts": {"in_per_m": 0.50, "out_per_m": 10.00},
}

STYLE_PROMPT = (
    "You are recording an engaging, friendly IB revision podcast episode between Sofia and Lucas. "
    "Speak naturally like real podcast hosts talking to each other—clear pacing, warm conversational tone, "
    "natural pauses on key formulas and definitions, and genuine enthusiasm without sounding rushed or robotic."
)


def load_api_key() -> str:
    env_file = ROOT / ".env.local"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("GEMINI_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Missing GEMINI_API_KEY in .env.local or environment")
    return key


def parse_dialogue(path: Path) -> tuple[list[tuple[str, str]], list[str]]:
    turns: list[tuple[str, str]] = []
    speakers_seen: list[str] = []
    cur_speaker: str | None = None
    cur_lines: list[str] = []
    speaker_re = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 _'-]{0,24}?)\s*:\s*(.+)$")

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = speaker_re.match(line)
        if m:
            if cur_speaker and cur_lines:
                turns.append((cur_speaker, " ".join(cur_lines)))
            cur_speaker = m.group(1).strip().upper()
            if cur_speaker not in speakers_seen:
                speakers_seen.append(cur_speaker)
            cur_lines = [m.group(2).strip()]
        elif cur_speaker:
            cur_lines.append(line)
    if cur_speaker and cur_lines:
        turns.append((cur_speaker, " ".join(cur_lines)))

    if not turns:
        raise ValueError(f"No SPEAKER: dialogue turns parsed in {path}")
    return turns, speakers_seen


def chunk_turns(turns: list[tuple[str, str]], max_words: int = 1200) -> list[list[tuple[str, str]]]:
    chunks: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    words = 0
    for spk, txt in turns:
        w = len(txt.split())
        if cur and words + w > max_words:
            chunks.append(cur)
            cur = []
            words = 0
        cur.append((spk, txt))
        words += w
    if cur:
        chunks.append(cur)
    return chunks


def call_tts(key: str, model: str, turns: list[tuple[str, str]], speakers: list[str]) -> tuple[bytes, dict, str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    def speak_text(t: str) -> str:
        return re.sub(r"\bIBfy\b", "IB-fy", t)
    parts = [{"text": speak_text(txt), "speechMetadata": {"speaker": spk}} for spk, txt in turns]
    speaker_configs = []
    for spk in speakers:
        vname = DEFAULT_VOICES.get(spk)
        if not vname:
            raise ValueError(f"No voice mapped for speaker '{spk}'")
        speaker_configs.append({
            "speaker": spk,
            "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": vname}},
        })

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "multiSpeakerVoiceConfig": {
                    "speakerVoiceConfigs": speaker_configs
                }
            },
        },
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        res = json.loads(resp.read().decode("utf-8"))

    cand = res["candidates"][0]
    finish = cand.get("finishReason", "UNKNOWN")
    audio_b64 = None
    for p in cand.get("content", {}).get("parts", []):
        if "inlineData" in p:
            audio_b64 = p["inlineData"]["data"]
            break
    if not audio_b64:
        raise RuntimeError(f"No audio returned (finishReason={finish}): {res}")
    return base64.b64decode(audio_b64), res.get("usageMetadata", {}), finish


def wavs_to_mp3(wav_chunks: list[bytes], out_mp3: Path) -> float:
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        wav_paths = []
        for idx, raw in enumerate(wav_chunks):
            p = tmp_dir / f"part_{idx}.wav"
            p.write_bytes(raw)
            wav_paths.append(p)
        if len(wav_paths) == 1:
            src_arg = ["-i", str(wav_paths[0])]
        else:
            lst = tmp_dir / "concat.txt"
            lst.write_text("\n".join(f"file '{p.as_posix()}'" for p in wav_paths), encoding="utf-8")
            src_arg = ["-f", "concat", "-safe", "0", "-i", str(lst)]

        cmd = [
            ffmpeg, "-y",
            *src_arg,
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-ac", "1",
            "-ar", "24000",
            "-c:a", "libmp3lame",
            "-b:a", "64k",
            str(out_mp3),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed:\n{proc.stderr}")

    probe = subprocess.run([ffmpeg, "-i", str(out_mp3)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", probe.stderr)
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def load_usage() -> dict:
    if USAGE_LOG.exists():
        return json.loads(USAGE_LOG.read_text(encoding="utf-8"))
    return {"total_dollars": 0.0, "runs": []}


def save_usage(data: dict):
    USAGE_LOG.write_text(json.dumps(data, indent=2), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("transcripts", nargs="+", help="Transcript .txt paths")
    ap.add_argument("--model", default="gemini-3.8-flash-tts")
    ap.add_argument("--max-dollars", type=float, default=5.0)
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--delay", type=float, default=2.0)
    args = ap.parse_args()

    key = load_api_key()
    usage_data = load_usage()
    rates = MODEL_RATES[args.model]

    for idx, tpath_str in enumerate(args.transcripts):
        tpath = Path(tpath_str).resolve()
        # ../transcripts/<id>.txt -> ../audio/<id>.mp3
        out_mp3 = tpath.parent.parent / "audio" / f"{tpath.stem}.mp3"
        if out_mp3.exists() and not args.overwrite:
            print(f"[SKIP] {out_mp3.name} already exists")
            continue

        if usage_data["total_dollars"] >= args.max_dollars:
            print(f"[STOP] Cumulative estimated cost ${usage_data['total_dollars']:.2f} reached cap ${args.max_dollars:.2f}")
            sys.exit(2)

        turns, speakers = parse_dialogue(tpath)
        chunks = chunk_turns(turns)
        wav_chunks: list[bytes] = []
        ep_in = 0
        ep_out = 0

        print(f"[{idx+1}/{len(args.transcripts)}] Generating {tpath.stem} ({len(turns)} turns, {len(chunks)} chunk(s), voices={[DEFAULT_VOICES[s] for s in speakers]})...")
        for c_i, ch in enumerate(chunks):
            for attempt in range(3):
                try:
                    wav, meta, finish = call_tts(key, args.model, ch, speakers)
                    break
                except urllib.error.HTTPError as e:
                    body = e.read().decode("utf-8", errors="replace")
                    if e.code == 429 and "PerDay" not in body and attempt < 2:
                        print(f"[RATE] 429 RPM limit hit on {tpath.stem}, waiting 30s to retry...")
                        time.sleep(30)
                        continue
                    print(f"[ERROR] HTTP {e.code} on {tpath.stem}: {body}")
                    sys.exit(1)
            if finish not in ("STOP", "UNKNOWN"):
                print(f"[WARN] finishReason={finish} on {tpath.stem} chunk {c_i+1}")
            wav_chunks.append(wav)
            ep_in += meta.get("promptTokenCount", 0)
            ep_out += meta.get("candidatesTokenCount", 0)

        dur = wavs_to_mp3(wav_chunks, out_mp3)
        cost = (ep_in / 1e6) * rates["in_per_m"] + (ep_out / 1e6) * rates["out_per_m"]
        usage_data["total_dollars"] += cost
        usage_data["runs"].append({
            "id": tpath.stem,
            "model": args.model,
            "in_tokens": ep_in,
            "out_tokens": ep_out,
            "duration_sec": round(dur, 1),
            "size_kb": round(out_mp3.stat().st_size / 1024, 1),
            "est_dollars": round(cost, 4),
            "finish": finish,
        })
        save_usage(usage_data)
        print(f"  -> Saved {out_mp3.name} ({dur:.1f}s, {out_mp3.stat().st_size/1024:.0f} KB, est ${cost:.4f}, cumulative ${usage_data['total_dollars']:.4f}, finish={finish})")

        if idx + 1 < len(args.transcripts) and args.delay > 0:
            time.sleep(args.delay)


if __name__ == "__main__":
    main()
