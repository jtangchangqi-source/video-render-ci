#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage2 A/B harness (CI専用・検証用)。

video-14 の本番 prod/render.py のモジュールをそのまま import し、本番と
同一手順で代表4シーン（0=写真ズームclip / 3=地図アニメclip / 8=静止画
データカードimg / 15=freeze）の scene dict を構築する。その上で:
  - baseline: pipeline/render_scene.py（本番コードそのまま）
  - v2a: scale スキップ（素材が 1920x1080 のときだけ）
  - v2b: オーバーレイ単一フレーム入力
  - v2ab: a+b
  - v2c: img 背景の loop フィルタ化（img シーンのみ）
  - v2ac: a+c（img シーンのみ）
  - 切り分け用 ablation（baseline から ovl 除去 / ass 除去 / 両方除去）
を描き、全出力の framemd5 を baseline と全フレーム比較する。
結果は results/results.json に書く。
"""
import copy, json, platform, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).parent
PROD = HERE / "prod"
sys.path.insert(0, str(HERE / "pipeline"))
sys.path.insert(0, str(PROD))

import render as R  # 本番モジュール（video-14 prod/render.py）
from render_scene import render_scene as render_base
from render_scene_v2 import render_scene2
from scene_spec import tile_frames

TEST_SCENES = [0, 3, 8, 15]
OUT = HERE / "bench_out"
OUT.mkdir(exist_ok=True)
RESULTS = HERE / "results"
RESULTS.mkdir(exist_ok=True)

units, starts, ends = R.units, R.starts, R.ends

# --- scene_defs を R.main() と同一手順で再構築 ---
scene_defs = []
for si, (stages, (a, b)) in enumerate(R.SCENE_SPEC):
    s0 = starts[a]
    s1 = ends[b] + (units[b]["gap_after"] if si < len(R.SCENE_SPEC) - 1 else 0.5)
    scene_defs.append({"stages": stages, "units": list(range(a, b + 1)),
                       "start": s0, "dur": round(s1 - s0, 3)})
tiles = tile_frames(scene_defs, R.TOTAL)
for s, tf in zip(scene_defs, tiles):
    s["tile_frames"] = tf


def build_scene(si):
    """R.main() のシーン構築ブロックと同一処理。prep の内訳時間も返す。"""
    s = scene_defs[si]
    dur = s["dur"]
    bg, ovl = [], []
    stages = s["stages"]
    chapter = R.CHAPTERS[units[s["units"][0]]["chapter"]]
    era = R.SCENE_ERA[si]
    prep = {}
    for k, (u0, vis) in enumerate(stages):
        seg_start = starts[u0] - s["start"]
        seg_end = (starts[stages[k + 1][0]] - s["start"]) if k + 1 < len(stages) else dur
        seg_dur = round(seg_end - seg_start, 3)
        cap = src = None
        if vis[0] == "gfx":
            bg.append(["img", str(R.GFXD / vis[1]), seg_dur])
        elif vis[0] == "photo":
            _, fname, cap, src = vis
            bgv = R.BGVID / f"zoom_s{si:02d}_{k}.mp4"
            if not bgv.exists():
                t0 = time.time()
                cover = R.prep_photo(fname)
                prep[f"prep_photo_{k}"] = round(time.time() - t0, 2)
                t0 = time.time()
                R.make_zoom(cover, seg_dur + 0.1, bgv)
                prep[f"make_zoom_{k}"] = round(time.time() - t0, 2)
            bg.append(["clip", str(bgv), 1.0, seg_dur])
        elif vis[0] == "anim":
            path = R.BGVID / vis[1]
            cd = R.clip_dur(path) if path.exists() else 0.0
            speed = min(1.0, cd / seg_dur) if cd > 0 else 1.0
            bg.append(["clip", str(path), round(speed, 4), seg_dur])
        elif vis[0] == "freeze":
            bg.append(["freeze", str(R.BGVID / vis[1]), vis[2], seg_dur])
        t0 = time.time()
        ovl.append([str(R.make_overlay(si, k, chapter, era, cap, src)), 0, 0,
                    round(seg_start, 3), round(seg_end, 3), False])
        prep[f"make_overlay_{k}"] = round(time.time() - t0, 2)
    ass = R.SUBS / f"scene_{si:02d}.ass"
    lines = [R.ASS_HEAD]
    for uidx in s["units"]:
        lines.append(
            f"Dialogue: 0,{R.ass_ts(starts[uidx]-s['start'])},"
            f"{R.ass_ts(ends[uidx]-s['start'])},Main,,0,0,0,,"
            f"{R.wrap(units[uidx]['text'])}")
    ass.write_text("\n".join(lines), encoding="utf-8")
    scene = {"bg": bg, "ovl": ovl, "ass": str(ass), "dur": dur}
    return scene, s["tile_frames"], prep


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
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return {"identical": False, "n_frames": len(a),
                    "first_diff_frame": i}
    return {"identical": True, "n_frames": len(a)}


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
    for si in TEST_SCENES:
        scene, tile_fr, prep = build_scene(si)
        has_img = any(seg[0] == "img" for seg in scene["bg"])
        seg_types = [seg[0] for seg in scene["bg"]]
        rec = {"dur": scene["dur"], "tile_frames": tile_fr,
               "seg_types": seg_types, "prep_sec": prep, "runs": {}}
        print(f"=== scene {si:02d} dur={scene['dur']}s tile={tile_fr}f "
              f"segs={seg_types} prep={prep} ===", flush=True)

        def timed(tag, fn):
            out = OUT / f"s{si:02d}_{tag}.mp4"
            t = fn(scene, out)
            rec["runs"][tag] = {"sec": round(t, 2), "file": out.name}
            print(f"  {tag}: {t:.1f}s", flush=True)
            return out

        base_out = timed("base1", lambda sc, o: render_base(sc, o, tile_fr=tile_fr))
        base_out2 = timed("base2", lambda sc, o: render_base(sc, o, tile_fr=tile_fr))
        ref = framemd5(base_out2)
        rec["framemd5_base"] = {k: v for k, v in ref.items() if k != "hashes"}
        rec["base_repeat_identical"] = compare(framemd5(base_out), ref)

        variants = [("v2a", dict(skip_native_scale=True)),
                    ("v2b", dict(ovl_single_frame=True)),
                    ("v2ab", dict(skip_native_scale=True, ovl_single_frame=True))]
        if has_img:
            variants += [("v2c", dict(img_loop_filter=True)),
                         ("v2ac", dict(skip_native_scale=True, img_loop_filter=True))]
        for tag, kw in variants:
            out = timed(tag, lambda sc, o, kw=kw: render_scene2(sc, o, tile_fr=tile_fr, **kw)[0])
            rec["runs"][tag]["vs_base"] = compare(ref, framemd5(out))

        # ablation（内訳切り分け・baseline レンダラ）
        abl = [("abl_no_ovl", {"ovl": []}), ("abl_no_ass", {"ass": None}),
               ("abl_bare", {"ovl": [], "ass": None})]
        if si not in (0, 8):
            abl = [("abl_bare", {"ovl": [], "ass": None})]
        for tag, patch in abl:
            sc2 = copy.deepcopy(scene)
            sc2.update(patch)
            out = OUT / f"s{si:02d}_{tag}.mp4"
            t = render_base(sc2, out, tile_fr=tile_fr)
            rec["runs"][tag] = {"sec": round(t, 2), "file": out.name}
            print(f"  {tag}: {t:.1f}s", flush=True)

        info["scenes"][f"{si:02d}"] = rec
        (RESULTS / "results.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
