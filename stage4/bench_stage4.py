#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage4 A/B harness (CI専用・検証用)。

対象: 写真ズーム生成 make_zoom（video-14 prod/render.py の本番関数）。
本番 make_zoom は 1920x1080 の cover PNG を scale=3840:2160 してから
zoompan（z: 1 -> 1.05, 中心固定, d=frames, s=1920x1080）で全フレームを
生成し、libx264 veryfast/CRF16 で中間エンコードする。

候補 variant（チャンク並列 zoompan + 単一エンコード）:
  zoompan の出力フレーム j は入力静止画と j のみの純関数である
  （z/x/y 式は on=j と iw/ih のみで決まる）。そこで全フレームを K 本の
  チャンクに割り、各チャンクは z 式を (on+offset) に置換して同一の
  式評価を再現し、rawvideo (yuv420p) で書き出す。チャンクを順に連結し、
  本番と同一設定（libx264 / veryfast / CRF16）で 1 回だけエンコードする。
  フィルタ段は構成上同一、エンコード段は同一入力フレーム列＋同一設定
  なので、x264 の決定性が成てば出力はフレーム単位で一致するはずであり、
  それを framemd5 で全フレーム検証する。

比較対象シーン: video-14 SCENE_SPEC の写真セグメント 2 件
  si=0  jerusalem_dome.jpg        (units 0-3,  seg 15.433s)
  si=2  constantinople_walls.jpg  (units 6-10, seg 25.842s)
make_zoom への引数 dur は本番どおり seg_dur + 0.1。

切り分け: filter-only（同一 vf を rawvideo で /dev/null へ）も測り、
make_zoom 内のフィルタ段／エンコード段の内訳を出す。
"""
import json, platform, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).parent
PROD = HERE / "prod"
sys.path.insert(0, str(HERE / "pipeline"))
sys.path.insert(0, str(PROD))

import render as R  # 本番モジュール（video-14 prod/render.py）

OUT = HERE / "bench_out"
OUT.mkdir(exist_ok=True)
RESULTS = HERE / "results"
RESULTS.mkdir(exist_ok=True)

units, starts, ends = R.units, R.starts, R.ends

# --- scene_defs を R.main() / Stage2 ハーネスと同一手順で再構築 ---
scene_defs = []
for si, (stages, (a, b)) in enumerate(R.SCENE_SPEC):
    s0 = starts[a]
    s1 = ends[b] + (units[b]["gap_after"] if si < len(R.SCENE_SPEC) - 1 else 0.5)
    scene_defs.append({"stages": stages, "units": list(range(a, b + 1)),
                       "start": s0, "dur": round(s1 - s0, 3)})

TEST_SIS = [0, 2]


def photo_seg(si):
    """シーン si の写真セグメント (fname, seg_dur) を main() と同一計算で返す。"""
    s = scene_defs[si]
    stages = s["stages"]
    for k, (u0, vis) in enumerate(stages):
        seg_start = starts[u0] - s["start"]
        seg_end = (starts[stages[k + 1][0]] - s["start"]) if k + 1 < len(stages) else s["dur"]
        if vis[0] == "photo":
            return vis[1], round(seg_end - seg_start, 3)
    raise ValueError(f"scene {si} has no photo segment")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("FAILED:", " ".join(map(str, cmd))[:300], flush=True)
        print(r.stderr[-1500:], flush=True)
        raise RuntimeError("command failed")
    return r


def zoom_vf(frames, offset=0, chunk_len=None):
    """本番 make_zoom の vf を再現。offset/chunk_len は variant 用。"""
    if chunk_len is None:
        z = f"1+0.05*on/{frames}"
        d = frames
    else:
        z = f"1+0.05*(on+{offset})/{frames}"
        d = chunk_len
    return (f"scale=3840:2160,zoompan=z='{z}':x='iw/2-(iw/zoom/2)':"
            f"y='ih/2-(ih/zoom/2)':d={d}:s=1920x1080:fps=30,"
            f"format=yuv420p,setrange=tv")


def filter_only(png_path, dur):
    """同一 vf を rawvideo で捨てる（フィルタ段のみの時間）。"""
    frames = max(2, int(dur * 30))
    run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(png_path),
         "-vf", zoom_vf(frames), "-frames:v", str(frames),
         "-f", "rawvideo", "/dev/null"])


def make_zoom_v2(png_path, dur, out, chunks=4):
    """チャンク並列 zoompan + 単一エンコード（候補 variant）。"""
    frames = max(2, int(dur * 30))
    bounds = []
    for i in range(chunks):
        m = i * frames // chunks
        e = (i + 1) * frames // chunks
        if e > m:
            bounds.append((m, e))
    tmpdir = Path(str(out) + f".k{chunks}.parts")
    if tmpdir.exists():
        shutil.rmtree(tmpdir)
    tmpdir.mkdir(parents=True)
    procs, raws = [], []
    for ci, (m, e) in enumerate(bounds):
        ln = e - m
        raw = tmpdir / f"part{ci}.raw"
        cmd = ["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(png_path),
               "-vf", zoom_vf(frames, offset=m, chunk_len=ln),
               "-frames:v", str(ln), "-f", "rawvideo", str(raw)]
        procs.append(subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True))
        raws.append(raw)
    for p in procs:
        _, err = p.communicate()
        if p.returncode != 0:
            print("CHUNK FAILED:", err[-1500:], flush=True)
            raise RuntimeError("chunk zoompan failed")
    allraw = tmpdir / "all.raw"
    with open(allraw, "wb") as w:
        for raw in raws:
            with open(raw, "rb") as rf:
                shutil.copyfileobj(rf, w, 1024 * 1024)
    for raw in raws:
        raw.unlink()
    run(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p",
         "-s", "1920x1080", "-r", "30", "-i", str(allraw),
         "-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "16", str(out)])
    shutil.rmtree(tmpdir)
    return out


def framemd5(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path),
                        "-map", "0:v:0", "-f", "framemd5", "-"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return {"error": r.stderr[-500:]}
    hashes = [l.split(",")[-1].strip() for l in r.stdout.splitlines()
              if l and not l.startswith("#")]
    return {"n_frames": len(hashes), "hashes": hashes}


def compare(ref, other):
    if "hashes" not in ref or "hashes" not in other:
        return {"identical": False, "error": "framemd5 failed"}
    a, b = ref["hashes"], other["hashes"]
    if len(a) != len(b):
        return {"identical": False, "n_ref": len(a), "n_other": len(b),
                "error": "frame count differs"}
    diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    if diffs:
        return {"identical": False, "n_frames": len(a),
                "n_diff_frames": len(diffs), "first_diff_frame": diffs[0]}
    return {"identical": True, "n_frames": len(a), "n_diff_frames": 0}


def psnr(ref_path, other_path):
    r = subprocess.run(["ffmpeg", "-v", "info", "-i", str(ref_path),
                        "-i", str(other_path), "-lavfi", "psnr", "-f", "null", "-"],
                       capture_output=True, text=True)
    for line in r.stderr.splitlines():
        if "PSNR" in line and "average" in line:
            return line.strip()
    return "psnr parse failed"


def timed(fn, *args):
    t0 = time.time()
    fn(*args)
    return time.time() - t0


def main():
    info = {
        "ffmpeg": subprocess.run(["ffmpeg", "-version"], capture_output=True,
                                 text=True).stdout.splitlines()[0],
        "python": platform.python_version(),
        "nproc": subprocess.run(["nproc"], capture_output=True,
                                text=True).stdout.strip(),
        "cpu": subprocess.run(["grep", "-m1", "model name", "/proc/cpuinfo"],
                              capture_output=True, text=True).stdout.strip(),
        "scenes": {},
    }
    print(json.dumps({k: info[k] for k in ("ffmpeg", "nproc", "cpu")},
                     ensure_ascii=False), flush=True)
    for si in TEST_SIS:
        fname, seg_dur = photo_seg(si)
        dur_in = seg_dur + 0.1  # 本番 main() と同一
        frames = max(2, int(dur_in * 30))
        t0 = time.time()
        cover = R.prep_photo(fname)
        prep_sec = round(time.time() - t0, 2)
        rec = {"photo": fname, "seg_dur": seg_dur, "zoom_dur_in": round(dur_in, 3),
               "frames": frames, "prep_photo_sec": prep_sec, "runs": {}}
        print(f"=== scene {si:02d} photo={fname} seg={seg_dur}s "
              f"zoom_in={dur_in:.3f}s frames={frames} ===", flush=True)

        # baseline x2（本番 make_zoom そのまま）
        base_outs = []
        for run_i in (1, 2):
            out = OUT / f"s{si:02d}_base{run_i}.mp4"
            sec = timed(R.make_zoom, cover, dur_in, out)
            rec["runs"][f"base{run_i}"] = {"sec": round(sec, 2), "file": out.name}
            base_outs.append(out)
            print(f"  base{run_i}: {sec:.2f}s", flush=True)
        ref = framemd5(base_outs[1])
        rec["framemd5_base"] = {"n_frames": ref.get("n_frames")}
        rec["base_repeat"] = compare(framemd5(base_outs[0]), ref)
        base_best = min(rec["runs"]["base1"]["sec"], rec["runs"]["base2"]["sec"])

        # filter-only x2（内訳切り分け）
        fsecs = []
        for run_i in (1, 2):
            sec = timed(filter_only, cover, dur_in)
            fsecs.append(round(sec, 2))
            print(f"  filter_only{run_i}: {sec:.2f}s", flush=True)
        rec["filter_only_sec"] = fsecs
        rec["filter_only_best"] = min(fsecs)
        rec["encode_est_sec"] = round(base_best - min(fsecs), 2)

        # variant: K=4（主候補）, K=2（参考）
        for k in (4, 2):
            tag = f"v2k{k}"
            times, last_out = [], None
            for run_i in (1, 2):
                out = OUT / f"s{si:02d}_{tag}_{run_i}.mp4"
                sec = timed(make_zoom_v2, cover, dur_in, out, k)
                times.append(round(sec, 2))
                last_out = out
                print(f"  {tag} run{run_i}: {sec:.2f}s", flush=True)
            best = min(times)
            cmp_res = compare(ref, framemd5(last_out))
            entry = {"sec": times, "best": best,
                     "speedup_vs_base_best": round(base_best / best, 3),
                     "vs_base": cmp_res}
            if not cmp_res.get("identical"):
                entry["psnr_vs_base"] = psnr(base_outs[1], last_out)
            rec["runs"][tag] = entry

        info["scenes"][f"{si:02d}"] = rec
        (RESULTS / "results.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
