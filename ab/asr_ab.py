# -*- coding: utf-8 -*-
"""ASR A/B test: current production config vs candidate config.

Current production (pipeline/asr_check.py, identical in all current bundles):
  faster-whisper, model=small, device=cpu, compute_type=int8,
  transcribe(language="ja", beam_size=1, vad_filter=False)
Candidate (only variable changed = compute_type):
  faster-whisper, model=small, device=cpu, compute_type=float32,
  transcribe(language="ja", beam_size=1, vad_filter=False)

Outputs ab_result.json + transcript_int8.txt + transcript_fp32.txt and
prints a summary. Word-level check: Japanese has no spaces, so in addition
to raw/normalized equality we report per-unit character-bigram Dice
between the two engines (the same similarity family the production audit
uses) and list every differing unit verbatim.
"""
import argparse, json, re, subprocess, sys, time, unicodedata
from pathlib import Path

import numpy as np


def norm(s):
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"[\s、。，．・「」『』（）()!！?？:：;；/／\-—ー~～%％]", "", s)
    return s


def bigrams(x):
    return {x[j:j + 2] for j in range(len(x) - 1)} or {x}


def dice(a, e):
    A, E = bigrams(a), bigrams(e)
    return 2 * len(A & E) / (len(A) + len(E)) if (len(A) + len(E)) else 1.0


def levenshtein(a, b):
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def load_pcm(wav):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav),
                          "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def run_engine(WhisperModel, model_name, compute_type, units, audio_dir):
    t0 = time.time()
    model = WhisperModel(model_name, device="cpu", compute_type=compute_type)
    load_sec = time.time() - t0
    texts, per_unit = [], []
    t0 = time.time()
    for u in units:
        tu = time.time()
        segs, _info = model.transcribe(load_pcm(audio_dir / u["file"]),
                                       language="ja", beam_size=1,
                                       vad_filter=False)
        texts.append("".join(s.text for s in segs))
        per_unit.append(round(time.time() - tu, 3))
    return {"compute_type": compute_type, "load_sec": round(load_sec, 2),
            "transcribe_sec": round(time.time() - t0, 2),
            "texts": texts, "per_unit_sec": per_unit}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio-dir", required=True)
    ap.add_argument("--units", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="small")
    args = ap.parse_args()

    from faster_whisper import WhisperModel
    import faster_whisper, ctranslate2
    print(f"faster-whisper {faster_whisper.__version__} / ctranslate2 {ctranslate2.__version__}")

    audio_dir = Path(args.audio_dir)
    units = json.loads(Path(args.units).read_text(encoding="utf-8"))
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    audio_total = round(sum(u.get("speech_dur", 0) for u in units), 1)
    print(f"units: {len(units)}, speech_dur total: {audio_total}s")

    a = run_engine(WhisperModel, args.model, "int8", units, audio_dir)
    print(f"int8 (current):  load {a['load_sec']}s, transcribe {a['transcribe_sec']}s")
    b = run_engine(WhisperModel, args.model, "float32", units, audio_dir)
    print(f"fp32 (candidate): load {b['load_sec']}s, transcribe {b['transcribe_sec']}s")

    diffs = []
    for i, (ta, tb) in enumerate(zip(a["texts"], b["texts"])):
        if ta != tb:
            diffs.append({"unit": i, "file": units[i]["file"],
                          "int8": ta, "fp32": tb,
                          "raw_equal": ta == tb,
                          "norm_equal": norm(ta) == norm(tb),
                          "bigram_dice_ab": round(dice(norm(ta), norm(tb)), 4)})
    na = norm("".join(a["texts"])); nb = norm("".join(b["texts"]))
    result = {
        "model": args.model, "language": "ja", "beam_size": 1, "vad_filter": False,
        "units": len(units), "audio_speech_dur_sec": audio_total,
        "int8_current": {"load_sec": a["load_sec"], "transcribe_sec": a["transcribe_sec"]},
        "fp32_candidate": {"load_sec": b["load_sec"], "transcribe_sec": b["transcribe_sec"]},
        "speed_ratio_transcribe_int8_over_fp32": round(a["transcribe_sec"] / b["transcribe_sec"], 3) if b["transcribe_sec"] else None,
        "concat_raw_equal": "".join(a["texts"]) == "".join(b["texts"]),
        "concat_norm_equal": na == nb,
        "concat_norm_len_int8": len(na), "concat_norm_len_fp32": len(nb),
        "concat_norm_levenshtein": levenshtein(na, nb),
        "units_differing": len(diffs),
        "diffs": diffs,
    }
    (out / "ab_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "transcript_int8.txt").write_text("\n".join(a["texts"]), encoding="utf-8")
    (out / "transcript_fp32.txt").write_text("\n".join(b["texts"]), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "diffs"}, ensure_ascii=False))
    print(f"differing units: {len(diffs)}")
    for d in diffs:
        print(f"  unit {d['unit']} dice={d['bigram_dice_ab']} int8={d['int8']!r} fp32={d['fp32']!r}")


if __name__ == "__main__":
    main()
