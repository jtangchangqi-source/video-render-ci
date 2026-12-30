#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage3 A/B harness (CI専用・検証用)。

本番 render_scene.py への「ガード付き編集」(fade=False の overlay だけを
単一フレーム入力にし、fade=True は従来のループ入力を維持) を pristine
原本と比較する。

  A. Stage2 の fade=False 実シーン (履歴 video-14 scene 3) を再描画し、
     全フレーム framemd5 一致と速度 (base 2回 / edit 2回) を確認する。
  B. fade=True + fade=False 混在の競馬式シーンを描画し、全フレーム
     framemd5 一致を確認する (ガードが fade を壊していないことの証明)。
  C. sanity: B を pristine で「fade フラグだけ False」にして描画し、
     fade 窓内フレームが B の pristine 出力と異なることを確認する
     (fade が実際に行われている = テストが空転していない証明)。

結果は stage3/results/results.json に書く。
"""
import copy, importlib.util, json, platform, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).parent
S2 = HERE.parent / "stage2"
sys.path.insert(0, str(S2 / "pipeline"))
sys.path.insert(0, str(S2 / "prod"))

import render as R  # video-14 本番モジュール (シーン構築専用)
from scene_spec import tile_frames


def load_renderer(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.render_scene


render_base = load_renderer("rs_base_s3", HERE / "pipeline_base" / "render_scene.py")
render_edit = load_renderer("rs_edit_s3", HERE / "pipeline_edit" / "render_scene.py")

OUT = HERE / "bench_out"
OUT.mkdir(exist_ok=True)
RESULTS = HERE / "results"
RESULTS.mkdir(exist_ok=True)

# --- Stage2 harness と同一手順で scene_defs を再構築 ---
units, starts, ends = R.units, R.starts, R.ends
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
    """Stage2 harness の build_scene と同一処理。"""
    s = scene_defs[si]
    dur = s["dur"]
    bg, ovl = [], []
    stages = s["stages"]
    chapter = R.CHAPTERS[units[s["units"][0]]["chapter"]]
    era = R.SCENE_ERA[si]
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
                cover = R.prep_photo(fname)
                R.make_zoom(cover, seg_dur + 0.1, bgv)
            bg.append(["clip", str(bgv), 1.0, seg_dur])
        elif vis[0] == "anim":
            path = R.BGVID / vis[1]
            cd = R.clip_dur(path) if path.exists() else 0.0
            speed = min(1.0, cd / seg_dur) if cd > 0 else 1.0
            bg.append(["clip", str(path), round(speed, 4), seg_dur])
        elif vis[0] == "freeze":
            bg.append(["freeze", str(R.BGVID / vis[1]), vis[2], seg_dur])
        ovl.append([str(R.make_overlay(si, k, chapter, era, cap, src)), 0, 0,
                    round(seg_start, 3), round(seg_end, 3), False])
    ass = R.SUBS / f"scene_{si:02d}.ass"
    lines = [R.ASS_HEAD]
    for uidx in s["units"]:
        lines.append(
            f"Dialogue: 0,{R.ass_ts(starts[uidx]-s['start'])},"
            f"{R.ass_ts(ends[uidx]-s['start'])},Main,,0,0,0,,"
            f"{R.wrap(units[uidx]['text'])}")
    ass.write_text("\n".join(lines), encoding="utf-8")
    scene = {"bg": bg, "ovl": ovl, "ass": str(ass), "dur": dur}
    return scene, s["tile_frames"]


def build_fade_scene():
    """競馬式: fade=True と fade=False の overlay 混在シーン。"""
    bgvid = S2 / "prod" / "bgvid" / "routes.mp4"
    png = S2 / "prod" / "gfx" / "ch1_attrition.png"
    scene = {
        "bg": [["clip", str(bgvid), 1.0, 8.0]],
        "ovl": [
            [str(png), 100, 100, 1.0, 6.5, True],
            [str(png), 1100, 600, 2.0, 7.0, False],
        ],
        "ass": None,
        "dur": 8.0,
    }
    return scene, 240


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
        "tests": {},
    }
    print(json.dumps({k: info[k] for k in ("ffmpeg", "nproc", "cpu")},
                     ensure_ascii=False), flush=True)

    # --- A. Stage2 fade=False 実シーン (scene 3) 再演 ---
    scene, tile_fr = build_scene(3)
    rec = {"tile_frames": tile_fr, "runs": {}}
    print(f"=== A: stage2 scene03 dur={scene['dur']}s tile={tile_fr}f ===", flush=True)

    def timed(tag, fn, sc, tf):
        out = OUT / f"{tag}.mp4"
        t = fn(sc, out, tile_fr=tf)
        rec["runs"][tag] = {"sec": round(t, 2), "file": out.name}
        print(f"  {tag}: {t:.1f}s", flush=True)
        return out

    b1 = timed("s03_base1", render_base, scene, tile_fr)
    b2 = timed("s03_base2", render_base, scene, tile_fr)
    e1 = timed("s03_edit1", render_edit, scene, tile_fr)
    e2 = timed("s03_edit2", render_edit, scene, tile_fr)
    ref = framemd5(b1)
    rec["base_repeat_identical"] = compare(ref, framemd5(b2))
    rec["edit1_vs_base"] = compare(ref, framemd5(e1))
    rec["edit2_vs_base"] = compare(ref, framemd5(e2))
    base_avg = (rec["runs"]["s03_base1"]["sec"] + rec["runs"]["s03_base2"]["sec"]) / 2
    edit_avg = (rec["runs"]["s03_edit1"]["sec"] + rec["runs"]["s03_edit2"]["sec"]) / 2
    rec["speedup_avg"] = round(base_avg / edit_avg, 3) if edit_avg else None
    info["tests"]["A_stage2_scene03_fadeFalse"] = rec
    (RESULTS / "results.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")

    # --- B. fade 混在シーン ---
    fscene, ftile = build_fade_scene()
    frec = {"tile_frames": ftile, "runs": {}}
    print(f"=== B: fade-mixed scene tile={ftile}f ===", flush=True)

    def timed_b(tag, fn, sc):
        out = OUT / f"{tag}.mp4"
        t = fn(sc, out, tile_fr=ftile)
        frec["runs"][tag] = {"sec": round(t, 2), "file": out.name}
        print(f"  {tag}: {t:.1f}s", flush=True)
        return out

    fb = timed_b("fade_base", render_base, fscene)
    fe = timed_b("fade_edit", render_edit, fscene)
    fref = framemd5(fb)
    frec["edit_vs_base"] = compare(fref, framemd5(fe))
    info["tests"]["B_fade_mixed"] = frec
    (RESULTS / "results.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")

    # --- C. fade sanity: pristine で fade フラグだけ False にした描画 ---
    nf = copy.deepcopy(fscene)
    nf["ovl"][0][5] = False
    fnf = timed_b("fade_base_nofadeflag", render_base, nf)
    h_nf = framemd5(fnf)
    win_a = fref["hashes"][30:38]   # t=1.00-1.23s: fade-in 窓
    win_b = h_nf["hashes"][30:38]
    frec["sanity_fade_window_differs_from_nofade"] = {
        "window_frames": "30-37",
        "n_diff_in_window": sum(1 for x, y in zip(win_a, win_b) if x != y),
        "fade_exercised": any(x != y for x, y in zip(win_a, win_b)),
    }
    print(f"  sanity: {frec['sanity_fade_window_differs_from_nofade']}", flush=True)
    (RESULTS / "results.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
