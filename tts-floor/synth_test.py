#!/usr/bin/env python3
"""OSS TTS floor benchmark (B-3).

Synthesises a real production script (units.json) against a VOICEVOX-compatible
engine API (VOICEVOX Engine :50021 / AivisSpeech Engine :10101) and measures:
  - per-unit synthesis wall time and audio duration
  - total synthesis time vs total audio duration (RTF)
  - concatenated full sample for the primary speaker
  - short samples for additional speakers
Stdlib only. Results are written to <out>/results.json.
"""
import argparse, io, json, os, sys, time, urllib.request, urllib.parse, wave


def http(method, url, body=None, ctype=None, timeout=600):
    req = urllib.request.Request(url, method=method)
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        if ctype:
            req.add_header("Content-Type", ctype)
    with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
        return r.read()


def get_json(url):
    return json.loads(http("GET", url).decode("utf-8"))


def wav_duration(data: bytes) -> float:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnframes() / w.getframerate()


def synth(base, speaker_id, text):
    q = urllib.parse.urlencode({"text": text, "speaker": speaker_id})
    query = http("POST", f"{base}/audio_query?{q}", body=b"", ctype="application/json")
    return http("POST", f"{base}/synthesis?speaker={speaker_id}",
                body=query, ctype="application/json")


def concat_wavs(wav_list, out_path, gap_sec=0.25):
    params = None
    frames = []
    silence = b""
    for data in wav_list:
        with wave.open(io.BytesIO(data), "rb") as w:
            if params is None:
                params = w.getparams()
                silence = b"\x00" * int(w.getframerate() * gap_sec) * w.getsampwidth() * w.getnchannels()
            frames.append(w.readframes(w.getnframes()))
    with wave.open(out_path, "wb") as w:
        w.setparams(params)
        for i, f in enumerate(frames):
            if i:
                w.writeframes(silence)
            w.writeframes(f)


def pick_style(speaker, prefer=("ノーマル", "normal")):
    for st in speaker["styles"]:
        if st["name"] in prefer:
            return st
    return speaker["styles"][0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--units", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--primary", default="", help="primary speaker name; empty = first speaker")
    ap.add_argument("--samples", default="", help="comma-separated extra speaker names")
    ap.add_argument("--sample-units", type=int, default=6)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    units = json.load(open(args.units, encoding="utf-8"))
    total_chars = sum(len(u) for u in units)

    version = http("GET", f"{args.base}/version").decode("utf-8").strip()
    speakers = get_json(f"{args.base}/speakers")
    json.dump(speakers, open(os.path.join(args.out, "speakers.json"), "w"),
              ensure_ascii=False, indent=1)
    print(f"engine version: {version}; speakers: {len(speakers)}")
    for s in speakers:
        print("  speaker:", s["name"], [st["name"] for st in s["styles"]])

    by_name = {s["name"]: s for s in speakers}
    result = {"engine_version": version, "n_speakers": len(speakers),
              "units": len(units), "total_chars": total_chars, "speakers": {}}
    if not speakers:
        result["error"] = "no speakers/models loaded"
        json.dump(result, open(os.path.join(args.out, "results.json"), "w"),
                  ensure_ascii=False, indent=1)
        print("NO SPEAKERS - engine has no model")
        return 0

    primary = by_name.get(args.primary) or speakers[0]
    targets = [(primary, len(units), True)]
    for name in [n.strip() for n in args.samples.split(",") if n.strip()]:
        sp = by_name.get(name)
        if sp is None:
            print(f"sample speaker not found: {name}")
            result["speakers"][name] = {"error": "not found"}
            continue
        if sp["name"] != primary["name"]:
            targets.append((sp, args.sample_units, False))

    for sp, n_units, is_primary in targets:
        style = pick_style(sp)
        sid = style["id"]
        use_units = units[:n_units]
        wavs, per_unit = [], []
        t_all = time.perf_counter()
        for i, text in enumerate(use_units):
            t0 = time.perf_counter()
            data = synth(args.base, sid, text)
            dt = time.perf_counter() - t0
            dur = wav_duration(data)
            per_unit.append({"i": i, "chars": len(text), "synth_sec": round(dt, 3),
                             "audio_sec": round(dur, 3)})
            wavs.append(data)
            print(f"[{sp['name']}] unit {i+1}/{len(use_units)} chars={len(text)} "
                  f"synth={dt:.2f}s audio={dur:.2f}s")
        total_synth = time.perf_counter() - t_all
        total_audio = sum(p["audio_sec"] for p in per_unit)
        safe = sp["name"].replace("/", "_")
        out_wav = os.path.join(args.out, ("sample_full.wav" if is_primary else f"sample_{safe}.wav"))
        concat_wavs(wavs, out_wav)
        result["speakers"][sp["name"]] = {
            "style": style["name"], "style_id": sid, "units": len(use_units),
            "chars": sum(len(u) for u in use_units),
            "total_synth_sec": round(total_synth, 2),
            "total_audio_sec": round(total_audio, 2),
            "rtf_audio_per_synth": round(total_audio / total_synth, 3) if total_synth else None,
            "synth_time_per_audio_min": round(total_synth / (total_audio / 60.0), 2) if total_audio else None,
            "per_unit": per_unit, "file": os.path.basename(out_wav),
        }
        print(f"== {sp['name']}: synth {total_synth:.1f}s -> audio {total_audio:.1f}s "
              f"(x{total_audio/total_synth:.2f} realtime)")

    json.dump(result, open(os.path.join(args.out, "results.json"), "w"),
              ensure_ascii=False, indent=1)
    print("wrote", os.path.join(args.out, "results.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
