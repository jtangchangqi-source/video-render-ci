# -*- coding: utf-8 -*-
"""STAGE2 A/B TEST VARIANT — render_scene.py のコピーに3つのスイッチを足した
検証専用モジュール。本番コードではない。スイッチ全部 off のときの
フィルタ・コマンド生成は原本と同一になるよう実装してある。

スイッチ:
  skip_native_scale : bg 素材が既に 1920x1080 のときだけ scale フィルタを
                      省く（clip/freeze/img 共通。fps/trim/settb は維持）
  ovl_single_frame  : オーバーレイ PNG を -loop 1 -framerate 30 -t 付きの
                      動画入力でなく単一フレーム入力で渡す（overlay の
                      eof_action=repeat 既定で最終フレームを保持させる）
  img_loop_filter   : img 背景を -loop 1 入力でなく単一フレーム入力＋
                      loop フィルタで複製する（PNG の毎フレーム再デコード回避）
"""

"""シーン描画の標準テンプレート：単一パス描画（2026-12-26 整備）。

video-07 の render.py は1シーンに ffmpeg エンコードを3回かけていた：
  A. 背景パート生成（veryfast/CRF16）
  B. 背景の正規化パス（veryfast/CRF16）← 44シーン中41シーンでフィルタが
     null の素通し再エンコード＝完全な無駄
  C. 最終パス（fast/CRF17＋オーバーレイ＋字幕）
実測（シーン24、14.5秒）で A 30.6秒＋B 30.2秒＋C 61.4秒＝122.1秒。
本テンプレートは背景セグメント→連結→dim→オーバーレイ→字幕→タイル尺
パッドを **1本の filter_complex** に組み、FULL_VENC で **1回だけ**
エンコードする。同じシーン24の試作実測は 61.0秒（半分）で、出力と
現行出力の SSIM は 0.9892（差の主因は現行側の二重エンコード劣化。
単一パスは原素材から1回でエンコードするため質は同等以上）。
根拠: pipeline/SPEED-RESEARCH-2026-12-26.md §2・§4。

最終エンコード設定は scene_spec.FULL_VENC のまま変えない
（libx264 / preset fast / CRF 17）。速くするのはパス数だけ。

シーン仕様（video-07 の timeline.json のシーン辞書と互換）:
  {
    "bg": [ ["clip",  <path|key>, <speed>, <out_dur>],
            ["freeze", <path|key>, <at>,    <out_dur>],
            ["img",   <path>,                <out_dur>],
            ["dim",   <factor>] ],              # 任意・全体に1回だけ適用
    "ovl": [ [<png>, <x>, <y>, <t0>, <t1>, <fade:bool>], ... ],
    "ass": <字幕ASSのパス or null>,
    "dur": <内容尺（秒）>,
    "tile_frames": <タイル尺フレーム数>          # 任意（copy-concat 用）
  }
  bg セグメントの合計尺が dur と一致すること（従来どおり）。

使い方（CLI）:
  python3 render_scene.py --scene scene.json --out scenes/scene_24.mp4 \
      [--clips-dir <work>/clips_src] [--clips-map map.json] [--draft]

  --clips-dir : bg の clip/freeze がファイルパスでなくキーの場合、
                <clips-dir>/<key>.mp4 に解決する（video-07 の clips_src 方式）
  --clips-map : {"key": "実パス"} の JSON で解決する（video-projects 方式）
  --draft     : 確認専用。1080p で合成した後に 960x540 へ縮小し
                DRAFT_VENC で出す（完成品には使わない）

使い方（import）:
  import sys; sys.path.insert(0, "<...>/pipeline")
  from render_scene import render_scene
  render_scene(scene_dict, out_path, tile_fr=435,
               clip_resolver=lambda key: CLIPDIR / f"{key}.mp4")
"""
import argparse, json, math, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from scene_spec import FULL_VENC, DRAFT_VENC, FPS, WIDTH, HEIGHT, pad_filter

BG_SCALE = f"scale={WIDTH}:{HEIGHT}:flags=lanczos"
IMG_SCALE = f"scale={WIDTH}:{HEIGHT}"


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("FAILED:", " ".join(map(str, cmd))[:400])
        print(r.stderr[-2000:])
        sys.exit(2)
    return r


def _esc_filter_path(p):
    """filter_complex 内のファイルパス用エスケープ（subtitles フィルタ）。"""
    return str(p).replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")


def _probe_size(path):
    """素材の (width, height) を返す。判定できなければ None。"""
    p = Path(str(path))
    if p.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv"):
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "csv=p=0",
             str(p)], capture_output=True, text=True)
        try:
            w, h = r.stdout.strip().split(",")
            return int(w), int(h)
        except Exception:
            return None
    try:
        from PIL import Image
        with Image.open(p) as im:
            return im.size
    except Exception:
        return None


def build_filter(scene, n_inputs_bg, total_dur, tile_fr=None,
                 skip_scale_segs=(), img_loop_segs=()):
    """filter_complex 文字列と、入力が必要な背景セグメント数を返す。
    戻り値: (filter_complex, last_label)"""
    plan = [p for p in scene["bg"] if p[0] != "dim"]
    dim = next((p[1] for p in scene["bg"] if p[0] == "dim"), None)
    fc = []
    seg_labels = []
    for j, seg in enumerate(plan):
        lbl = f"seg{j}"
        # セグメント尺はフレーム数で厳密に切る（開始時刻 < od のフレーム数
        # ＝ ceil(od*FPS)。時刻 trim だと fps 変換の位相で ±1 フレームずれる）
        nfr = math.ceil(float(seg[-1]) * FPS - 1e-9)
        sc = "" if j in skip_scale_segs else None
        if seg[0] == "clip":
            _, _src, speed, od = seg
            scale = "" if sc is not None else BG_SCALE + ","
            fc.append(f"[{j}:v]{scale}setpts=PTS/{speed},fps={FPS},"
                      f"trim=end_frame={nfr},settb=AVTB[{lbl}]")
        elif seg[0] == "freeze":
            _, _src, at, od = seg
            scale = "" if sc is not None else BG_SCALE + ","
            fc.append(f"[{j}:v]trim=0:{at:.3f},{scale}"
                      f"tpad=stop_mode=clone:stop_duration={od:.3f},"
                      f"fps={FPS},trim=end_frame={nfr},settb=AVTB[{lbl}]")
        elif seg[0] == "img":
            _, _src, od = seg
            scale = "" if sc is not None else IMG_SCALE + ","
            loop = "loop=loop=-1:size=1:start=0," if j in img_loop_segs else ""
            fc.append(f"[{j}:v]{loop}{scale}fps={FPS},"
                      f"trim=end_frame={nfr},settb=AVTB[{lbl}]")
        else:
            raise ValueError(f"unknown bg segment: {seg[0]}")
        seg_labels.append(f"[{lbl}]")
    if len(seg_labels) == 1:
        last = seg_labels[0]
    else:
        fc.append("".join(seg_labels) +
                  f"concat=n={len(seg_labels)}:v=1:a=0[bgcat]")
        last = "[bgcat]"
    if dim is not None:
        fc.append(f"{last}eq=brightness={dim - 1:.2f}:saturation=0.92[bgdim]")
        last = "[bgdim]"
    # オーバーレイ（video-07 render.py の最終パスと同一の組み方）
    ovls = scene.get("ovl", [])
    for k, (img, x, y, t0, t1, fade) in enumerate(ovls, start=1):
        idx = n_inputs_bg + k - 1
        lbl = f"[o{k}]"
        if fade:
            fc.append(f"[{idx}:v]format=rgba,"
                      f"fade=t=in:st={t0:.2f}:d=0.25:alpha=1[of{k}]")
            src_lbl = f"[of{k}]"
        else:
            src_lbl = f"[{idx}:v]"
        fc.append(f"{last}{src_lbl}overlay={x}:{y}:"
                  f"enable='between(t,{t0:.2f},{t1:.2f})'{lbl}")
        last = lbl
    ass = scene.get("ass")
    if ass:
        fc.append(f"{last}subtitles={_esc_filter_path(ass)}[vsub]")
        last = "[vsub]"
    if tile_fr:
        pad = pad_filter(total_dur, tile_fr)
        if pad != "null":
            fc.append(f"{last}{pad}[vpad]")
            last = "[vpad]"
    return ";".join(fc), last


def render_scene(scene, out, tile_fr=None, draft=False, clip_resolver=None):
    """シーン辞書を単一パスで描く。out に mp4 を書き、所要秒数を返す。"""
    out = Path(out)
    plan = [p for p in scene["bg"] if p[0] != "dim"]
    total_dur = sum(float(p[-1]) for p in plan)
    dur = float(scene.get("dur", total_dur))
    if abs(total_dur - dur) > 0.05:
        raise ValueError(f"bg セグメント合計 {total_dur:.3f}s が dur {dur:.3f}s と不一致")
    tile_total = (tile_fr / FPS) if tile_fr else total_dur

    cmd = ["ffmpeg", "-y", "-v", "error"]
    for seg in plan:
        src = seg[1]
        if clip_resolver is not None and seg[0] in ("clip", "freeze"):
            src = clip_resolver(src)
        if seg[0] == "clip":
            cmd += ["-stream_loop", "-1", "-i", str(src)]
        elif seg[0] == "img":
            cmd += ["-loop", "1", "-i", str(src)]
        else:  # freeze
            cmd += ["-i", str(src)]
    for (img, *_rest) in scene.get("ovl", []):
        # -framerate 30 が無いとループ画像が 25fps になり、overlay の
        # framesync 経由で本編フレームが数フレーム落ちる（video-05 で実測:
        # 1131→1127フレーム）。統一仕様の 30fps に揃える。
        cmd += ["-loop", "1", "-framerate", str(FPS), "-t", f"{tile_total:.3f}", "-i", str(img)]

    fc, last = build_filter(scene, len(plan), total_dur, tile_fr)
    # 末尾に fps フィルタを足すと再グリッドで ±1 フレームずれる（実測で確認）。
    # セグメント側で fps=30 に揃えてあるので、ここは format 変換だけにする
    # （video-07 の最終パスも fps フィルタなしで subtitles/overlay のみだった）。
    if draft:
        fc += f";{last}scale={WIDTH // 2}:{HEIGHT // 2},format=yuv420p[vout]"
        last = "[vout]"
    else:
        fc += f";{last}format=yuv420p[vout]"
        last = "[vout]"
    venc = DRAFT_VENC if draft else FULL_VENC
    cmd += ["-filter_complex", fc, "-map", last] + venc
    if tile_fr:
        cmd += ["-frames:v", str(tile_fr)]
    else:
        cmd += ["-t", f"{total_dur:.3f}"]
    cmd += [str(out)]

    t0 = time.time()
    run(cmd)
    return time.time() - t0


def render_scene2(scene, out, tile_fr=None, draft=False, clip_resolver=None,
                  skip_native_scale=False, ovl_single_frame=False,
                  img_loop_filter=False):
    """A/B 検証用。引数のスイッチ以外は render_scene と同一処理。
    戻り値: (所要秒数, 実際に使った ffmpeg コマンド)"""
    out = Path(out)
    plan = [p for p in scene["bg"] if p[0] != "dim"]
    total_dur = sum(float(p[-1]) for p in plan)
    dur = float(scene.get("dur", total_dur))
    if abs(total_dur - dur) > 0.05:
        raise ValueError(f"bg セグメント合計 {total_dur:.3f}s が dur {dur:.3f}s と不一致")
    tile_total = (tile_fr / FPS) if tile_fr else total_dur

    resolved = []
    for seg in plan:
        src = seg[1]
        if clip_resolver is not None and seg[0] in ("clip", "freeze"):
            src = clip_resolver(src)
        resolved.append(src)

    skip_scale_segs, img_loop_segs = set(), set()
    for j, (seg, src) in enumerate(zip(plan, resolved)):
        if skip_native_scale and _probe_size(src) == (WIDTH, HEIGHT):
            skip_scale_segs.add(j)
        if img_loop_filter and seg[0] == "img":
            img_loop_segs.add(j)

    cmd = ["ffmpeg", "-y", "-v", "error"]
    for seg, src in zip(plan, resolved):
        if seg[0] == "clip":
            cmd += ["-stream_loop", "-1", "-i", str(src)]
        elif seg[0] == "img":
            if img_loop_filter:
                cmd += ["-i", str(src)]
            else:
                cmd += ["-loop", "1", "-i", str(src)]
        else:  # freeze
            cmd += ["-i", str(src)]
    for (img, *_rest) in scene.get("ovl", []):
        if ovl_single_frame:
            cmd += ["-i", str(img)]
        else:
            cmd += ["-loop", "1", "-framerate", str(FPS), "-t",
                    f"{tile_total:.3f}", "-i", str(img)]

    fc, last = build_filter(scene, len(plan), total_dur, tile_fr,
                            skip_scale_segs=skip_scale_segs,
                            img_loop_segs=img_loop_segs)
    if draft:
        fc += f";{last}scale={WIDTH // 2}:{HEIGHT // 2},format=yuv420p[vout]"
        last = "[vout]"
    else:
        fc += f";{last}format=yuv420p[vout]"
        last = "[vout]"
    venc = DRAFT_VENC if draft else FULL_VENC
    cmd += ["-filter_complex", fc, "-map", last] + venc
    if tile_fr:
        cmd += ["-frames:v", str(tile_fr)]
    else:
        cmd += ["-t", f"{total_dur:.3f}"]
    cmd += [str(out)]

    t0 = time.time()
    run(cmd)
    return time.time() - t0, cmd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scene", required=True, help="シーン仕様 JSON")
    ap.add_argument("--out", required=True, help="出力 mp4")
    ap.add_argument("--clips-dir", default=None,
                    help="bg のキーを <dir>/<key>.mp4 に解決")
    ap.add_argument("--clips-map", default=None,
                    help='{"key": "実パス"} の JSON')
    ap.add_argument("--tile-frames", type=int, default=None,
                    help="タイル尺フレーム数（scene 側の tile_frames より優先）")
    ap.add_argument("--draft", action="store_true",
                    help="確認専用の下書き設定で出す（完成品には使わない）")
    args = ap.parse_args()

    scene = json.loads(Path(args.scene).read_text(encoding="utf-8"))
    cmap = {}
    if args.clips_map:
        cmap = json.loads(Path(args.clips_map).read_text(encoding="utf-8"))

    def resolver(key):
        p = Path(str(key))
        if p.exists():
            return p
        if key in cmap:
            return Path(cmap[key])
        if args.clips_dir:
            cand = Path(args.clips_dir) / f"{key}.mp4"
            if cand.exists():
                return cand
        raise FileNotFoundError(f"clip を解決できません: {key}")

    tile_fr = args.tile_frames or scene.get("tile_frames")
    elapsed = render_scene(scene, args.out, tile_fr=tile_fr,
                           draft=args.draft, clip_resolver=resolver)
    print(f"rendered (single-pass): {args.out}  {elapsed:.1f}s")


if __name__ == "__main__":
    main()
