#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""決定性実験ドライバ（高速化ラウンド2 / E0・E1・E2）。

CI 内で、復号済みの Stage 6 video-14 束のルートを cwd として実行する。
- E0: 本物の単一経路（prod/render.py の main()）で対象シーンを描き、
      シーン別 framemd5 を取る。render_scene をラップして対象シーン
      だけ実描画し、残りは素通りさせる（main() 自体の構築手順は本物）。
- E2: 同一ランナー上で render_shard.build_scene（分割経路）でも描き、
      E0 と framemd5 を比べる。scene dict の一致も記録する。
- E1: シーン11（ズーム）と12（gfx）で捕捉点 P1/P2/P3 と変種
      V1 (asm=avx2) / V2 (cpu-independent=1) / V3 (-cpuflags -avx512)
      を測る。変種の失敗は記録して続行する（ジョブは落とさない）。
結果は exp_out/results.json と framemd5 テキスト群に出す。
"""
import hashlib, json, os, subprocess, sys, time
from pathlib import Path

ROOT = Path.cwd()
PROD = ROOT / "prod"
PIPE = ROOT / "pipeline"
sys.path.insert(0, str(PIPE))
sys.path.insert(0, str(PROD))
OUT = ROOT / "exp_out"
OUT.mkdir(exist_ok=True)
TMP = OUT / "tmp"
TMP.mkdir(exist_ok=True)

SELECTED = [11, 12, 16, 52, 3, 4]
E1_SCENES = [11, 12]
REP = os.environ.get("EXP_REP", "?")

RESULTS = {"rep": REP, "errors": []}


def note_err(where, exc):
    RESULTS["errors"].append(f"{where}: {type(exc).__name__}: {exc}")
    print(f"ERROR[{where}]: {exc}", flush=True)


def sh(cmd, **kw):
    return subprocess.run([str(c) for c in cmd], capture_output=True,
                          text=True, **kw)


def framemd5_lines_of_file(path):
    r = sh(["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0",
            "-f", "framemd5", "-"])
    if r.returncode != 0:
        raise RuntimeError(f"framemd5 failed for {path}: {r.stderr[-300:]}")
    return [l for l in r.stdout.splitlines()
            if l and not l.startswith("#")]


def hash_lines(lines):
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def framemd5_of(path, save_name=None):
    lines = framemd5_lines_of_file(path)
    if save_name:
        (OUT / save_name).write_text("\n".join(lines) + "\n",
                                     encoding="utf-8")
    return {"sha": hash_lines(lines), "frames": len(lines)}


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- runner info
def runner_info():
    info = {}
    cpu = Path("/proc/cpuinfo").read_text(errors="replace")
    models = []
    for line in cpu.splitlines():
        if line.startswith("model name"):
            m = line.split(":", 1)[1].strip()
            if m not in models:
                models.append(m)
    info["cpu_models"] = models
    info["cpu_model"] = models[0] if models else "unknown"
    r = sh(["ffmpeg", "-version"])
    info["ffmpeg_version"] = (r.stdout.splitlines() or ["?"])[0]
    r = sh(["dpkg-query", "-W", "-f=${Version}", "libx264-164"])
    info["libx264_pkg"] = r.stdout.strip() or "unknown"
    # x264 の capabilities 行（SIMD レベル）と cpu-independent の存在確認
    probe = TMP / "probe.mp4"
    r = sh(["ffmpeg", "-y", "-v", "info", "-f", "lavfi",
            "-i", "testsrc=duration=0.2:size=320x240:rate=30",
            "-c:v", "libx264", "-preset", "fast", "-frames:v", "3", probe])
    cap = ""
    for line in r.stderr.splitlines():
        if "using cpu capabilities" in line:
            cap = line.split("using cpu capabilities:")[-1].strip()
    info["x264_capabilities"] = cap

    def param_test(param):
        rr = sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "testsrc=duration=0.2:size=320x240:rate=30",
                 "-c:v", "libx264", "-preset", "fast",
                 "-x264-params", param, "-frames:v", "3",
                 "-f", "null", "-"])
        return rr.returncode, (rr.stderr or "")[-300:]

    bogus_rc, bogus_err = param_test("definitely-not-a-param=1")
    ci_rc, ci_err = param_test("cpu-independent=1")
    # 機能的裏取り: cpu-independent の出力が asm=0 の出力と一致し、
    # 既定 asm の出力とは異なるか（seizurecheck の実測表の族分け）
    def tiny_encode(params):
        out = TMP / f"tiny_{abs(hash(params))}.mp4"
        cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
               "-i", "testsrc=duration=1:size=640x360:rate=30",
               "-c:v", "libx264", "-preset", "fast", "-crf", "17"]
        if params:
            cmd += ["-x264-params", params]
        cmd += [out]
        rr = sh(cmd)
        if rr.returncode != 0:
            return None
        return file_sha256(out)
    h_default = tiny_encode(None)
    h_asm0 = tiny_encode("asm=0")
    h_ci = tiny_encode("cpu-independent=1") if ci_rc == 0 else None
    exists = None
    if bogus_rc != 0 and ci_rc == 0:
        exists = True
    elif ci_rc != 0:
        exists = False
    info["cpu_independent"] = {
        "exists": exists,
        "bogus_control_rejected": bogus_rc != 0,
        "ci_encode_rc": ci_rc,
        "ci_err_tail": ci_err,
        "tiny_default_sha": h_default,
        "tiny_asm0_sha": h_asm0,
        "tiny_cpuind_sha": h_ci,
        "ci_equals_asm0": (h_ci is not None and h_ci == h_asm0),
        "ci_differs_from_default": (h_ci is not None
                                    and h_default is not None
                                    and h_ci != h_default),
    }
    return info


RESULTS["runner"] = runner_info()
print("runner:", RESULTS["runner"]["cpu_model"], flush=True)
print("cpu-independent:", RESULTS["runner"]["cpu_independent"]["exists"],
      flush=True)

# ---------------------------------------------------------------- load bundle
import render_shard as rsh  # noqa: E402  (pipeline/ が path 上)
import render_scene as rs_mod  # noqa: E402
from scene_spec import FULL_VENC  # noqa: E402

R = rsh.load_render_module(PROD)
real_render_scene = R.render_scene

# scene_defs を render_shard.main() と同一手順で再構築（E2 と尺の参照用）
starts, ends, units = R.starts, R.ends, R.units
scene_defs = []
for si, (stages, (a, b)) in enumerate(R.SCENE_SPEC):
    uids = list(range(a, b + 1))
    s0 = starts[a]
    s1 = ends[b] + (units[b]["gap_after"]
                    if si < len(R.SCENE_SPEC) - 1 else 0.5)
    scene_defs.append({"stages": stages, "units": uids, "start": s0,
                       "dur": round(s1 - s0, 3)})
tiles = R.tile_frames(scene_defs, R.TOTAL)
for s, tf in zip(scene_defs, tiles):
    s["tile_frames"] = tf

# ---------------------------------------------------------------- E0 (genuine main)
captured = {}
e0_times = {}


def wrapper(scene, out, tile_fr=None, **kw):
    si = int(Path(out).stem.split("_")[1])
    captured[si] = scene
    if si in SELECTED:
        t = real_render_scene(scene, out, tile_fr=tile_fr)
        e0_times[si] = t
        return t
    return 0.0


R.render_scene = wrapper
sys.argv = ["render.py"]
try:
    R.main()
finally:
    R.render_scene = real_render_scene

e0 = {}
for si in SELECTED:
    p = PROD / "scenes" / f"scene_{si:02d}.mp4"
    try:
        d = framemd5_of(p, f"e0_scene_{si:02d}.framemd5")
        d["enc_sec"] = round(e0_times.get(si, -1), 2)
        e0[str(si)] = d
    except Exception as e:
        note_err(f"E0 scene {si}", e)
RESULTS["e0"] = e0
print("E0 done:", {k: v["sha"][:12] for k, v in e0.items()}, flush=True)

# ---------------------------------------------------------------- render_custom
def render_custom(scene, out, tile_fr=None, extra_global=(),
                  venc_extra=(), venc_override=None):
    """render_scene.render_scene のコマンド組み立ての複製＋フック。
    extra_global: ffmpeg 直後に入れる全体フラグ（-cpuflags 等）
    venc_extra  : FULL_VENC の末尾に足す引数（-x264-params 等）
    venc_override: エンコード引数を丸ごと差し替える（ロスレス捕捉用）
    """
    out = Path(out)
    plan = [p for p in scene["bg"] if p[0] != "dim"]
    total_dur = sum(float(p[-1]) for p in plan)
    tile_total = (tile_fr / 30) if tile_fr else total_dur
    cmd = ["ffmpeg", "-y", "-v", "error"] + [str(x) for x in extra_global]
    for seg in plan:
        src = seg[1]
        if seg[0] == "clip":
            cmd += ["-stream_loop", "-1", "-i", str(src)]
        elif seg[0] == "img":
            cmd += ["-loop", "1", "-i", str(src)]
        else:
            cmd += ["-i", str(src)]
    for (img, _x, _y, _t0, _t1, fade) in scene.get("ovl", []):
        if fade:
            cmd += ["-loop", "1", "-framerate", "30",
                    "-t", f"{tile_total:.3f}", "-i", str(img)]
        else:
            cmd += ["-i", str(img)]
    fc, last = rs_mod.build_filter(scene, len(plan), total_dur, tile_fr)
    fc += f";{last}format=yuv420p[vout]"
    last = "[vout]"
    venc = (list(venc_override) if venc_override is not None
            else list(FULL_VENC) + [str(x) for x in venc_extra])
    cmd += ["-filter_complex", fc, "-map", last] + venc
    if tile_fr:
        cmd += ["-frames:v", str(tile_fr)]
    else:
        cmd += ["-t", f"{total_dur:.3f}"]
    cmd += [str(out)]
    t0 = time.time()
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    el = time.time() - t0
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + " ".join(
            str(c) for c in cmd)[:300] + " :: " + r.stderr[-500:])
    return el


LOSSLESS = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "0",
            "-pix_fmt", "yuv420p", "-an"]

# replica 自己検証: scenes 11/12 を複製レンダラ（無変更）で描き E0 と比べる
replica = {}
for si in E1_SCENES:
    try:
        out = TMP / f"scene_{si:02d}_replica.mp4"
        render_custom(captured[si], out,
                      tile_fr=scene_defs[si]["tile_frames"])
        d = framemd5_of(out)
        replica[str(si)] = (d["sha"] == e0[str(si)]["sha"])
    except Exception as e:
        note_err(f"replica scene {si}", e)
        replica[str(si)] = False
RESULTS["replica_ok"] = replica
print("replica_ok:", replica, flush=True)

# ---------------------------------------------------------------- E2 (split path)
e2 = {}
for si in E1_SCENES:
    try:
        scene2, _ass2 = rsh.build_scene(R, si, scene_defs[si])
        norm = lambda d: json.dumps(d, sort_keys=True, ensure_ascii=False)
        deq = norm(captured[si]) == norm(scene2)
        out = OUT / f"scene_{si:02d}_splitpath.mp4"
        real_render_scene(scene2, out,
                          tile_fr=scene_defs[si]["tile_frames"])
        d = framemd5_of(out, f"e2_scene_{si:02d}.framemd5")
        d["dict_equal"] = deq
        d["same_as_e0"] = (d["sha"] == e0[str(si)]["sha"])
        e2[str(si)] = d
    except Exception as e:
        note_err(f"E2 scene {si}", e)
RESULTS["e2"] = e2
print("E2 done:", {k: (v["sha"][:12], v["same_as_e0"])
                    for k, v in e2.items()}, flush=True)

# ---------------------------------------------------------------- E1
e1 = {}
CI_EXISTS = RESULTS["runner"]["cpu_independent"]["exists"] is True

# ---- scene 11 (zoom)
try:
    si = 11
    sc = captured[si]
    tile = scene_defs[si]["tile_frames"]
    vis = R.SCENE_SPEC[si][0][0][1]
    fname = vis[1]
    cover = R.prep_photo(fname)
    seg_dur = sc["dur"]  # 単一ステージが全尺を占める
    zoom_dur = round(seg_dur, 3) + 0.1
    frames = max(2, int(zoom_dur * 30))
    vf = (f"scale=3840:2160,zoompan=z='1+0.05*on/{frames}':"
          f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:"
          f"s=1920x1080:fps=30,format=yuv420p,setrange=tv")
    d = {"cover_sha256": file_sha256(cover)}
    # P1: フィルタ出力（エンコード前）を直接 framemd5 捕捉
    r = sh(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", cover,
            "-vf", vf, "-frames:v", str(frames), "-f", "framemd5", "-"])
    lines = [l for l in r.stdout.splitlines()
             if l and not l.startswith("#")]
    d["p1"] = {"sha": hash_lines(lines), "frames": len(lines)}
    # P2 std: main() が生成した中間ファイル
    zoom_std = R.BGVID / f"zoom_s{si:02d}_0.mp4"
    d["p2_std"] = framemd5_of(zoom_std)
    d["p3_std"] = {"sha": e0[str(si)]["sha"]}
    d["enc_sec_std"] = round(e0_times.get(si, -1), 2)

    def zoom_encode(out, extra_global=(), xparams=None):
        cmd = ["ffmpeg", "-y", "-v", "error"] + [str(x) for x in extra_global]
        cmd += ["-loop", "1", "-i", str(cover), "-vf", vf,
                "-frames:v", str(frames), "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "16"]
        if xparams:
            cmd += ["-x264-params", xparams]
        cmd += [str(out)]
        t0 = time.time()
        rr = subprocess.run([str(c) for c in cmd],
                            capture_output=True, text=True)
        el = time.time() - t0
        if rr.returncode != 0:
            raise RuntimeError("zoom encode failed: " + rr.stderr[-400:])
        return el

    def scene_with_zoom(zoom_path):
        s2 = json.loads(json.dumps(sc))
        s2["bg"][0][1] = str(zoom_path)
        return s2

    # std zoom の時間を対称に測る
    d["zoom_sec_std"] = round(zoom_encode(TMP / "zoom_std_re.mp4"), 2)
    variants = [("v1", (), "asm=avx2"),
                ("v3", ("-cpuflags", "-avx512"), None)]
    if CI_EXISTS:
        variants.insert(1, ("v2", (), "cpu-independent=1"))
    for name, eglob, xpar in variants:
        try:
            zout = TMP / f"zoom_{name}.mp4"
            zt = zoom_encode(zout, extra_global=eglob, xparams=xpar)
            d[f"zoom_sec_{name}"] = round(zt, 2)
            d[f"p2_{name}"] = framemd5_of(zout)
            sout = TMP / f"scene_11_{name}.mp4"
            if xpar:
                et = render_custom(scene_with_zoom(zout), sout,
                                   tile_fr=tile,
                                   venc_extra=["-x264-params", xpar])
            else:
                et = render_custom(scene_with_zoom(zout), sout,
                                   tile_fr=tile, extra_global=eglob)
            d[f"enc_sec_{name}"] = round(et, 2)
            d[f"p3_{name}"] = framemd5_of(
                sout, f"e1_scene_11_{name}.framemd5")
        except Exception as e:
            note_err(f"E1 scene 11 {name}", e)
    e1["11"] = d
except Exception as e:
    note_err("E1 scene 11", e)
print("E1 scene 11 done", flush=True)

# ---- scene 12 (gfx / img)
try:
    si = 12
    sc = captured[si]
    tile = scene_defs[si]["tile_frames"]
    d = {}
    # P2 std: グラフ出力をロスレスで捕捉（= エンコーダ入力フレーム）
    p2out = TMP / "scene_12_p2.mkv"
    render_custom(sc, p2out, tile_fr=tile, venc_override=LOSSLESS)
    d["p2_std"] = framemd5_of(p2out)
    d["p3_std"] = {"sha": e0[str(si)]["sha"]}
    d["enc_sec_std"] = round(e0_times.get(si, -1), 2)
    variants = [("v1", (), "asm=avx2"),
                ("v3", ("-cpuflags", "-avx512"), None)]
    if CI_EXISTS:
        variants.insert(1, ("v2", (), "cpu-independent=1"))
    for name, eglob, xpar in variants:
        try:
            sout = TMP / f"scene_12_{name}.mp4"
            if xpar:
                et = render_custom(sc, sout, tile_fr=tile,
                                   venc_extra=["-x264-params", xpar])
            else:
                et = render_custom(sc, sout, tile_fr=tile,
                                   extra_global=eglob)
                # V3 はフィルタ側にも効くので P2 も取り直す
                p2o = TMP / f"scene_12_p2_{name}.mkv"
                render_custom(sc, p2o, tile_fr=tile,
                              extra_global=eglob, venc_override=LOSSLESS)
                d[f"p2_{name}"] = framemd5_of(p2o)
            d[f"enc_sec_{name}"] = round(et, 2)
            d[f"p3_{name}"] = framemd5_of(
                sout, f"e1_scene_12_{name}.framemd5")
        except Exception as e:
            note_err(f"E1 scene 12 {name}", e)
    e1["12"] = d
except Exception as e:
    note_err("E1 scene 12", e)
print("E1 scene 12 done", flush=True)

RESULTS["e1"] = e1
(OUT / "results.json").write_text(
    json.dumps(RESULTS, ensure_ascii=False, indent=1), encoding="utf-8")
print("ALL DONE", flush=True)
