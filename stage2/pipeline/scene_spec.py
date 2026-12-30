# -*- coding: utf-8 -*-
"""シーン描画の統一仕様（確率を盗む男パイプライン標準、2026-12-25整備）。

目的：全シーンを同一形式・同一設定で描き揃え、最終組み立てを
再エンコードなしの copy-concat（ffmpeg -f concat -c copy）で終わらせる。
video-07 では組み立て時に全編を再エンコードしており約40〜50分かかった。
その工程を消すための土台がこのモジュール。

使い方（各動画の work/render.py から）:
    import sys; sys.path.insert(0, "<...>/pipeline")
    from scene_spec import FULL_VENC, BG_VENC, DRAFT_VENC, tile_frames, FPS

不変条件（質の担保）:
- FULL_VENC は video-07 で確立した最終設定そのもの（libx264 / preset fast /
  CRF 17 / 1920x1080 / 30fps / yuv420p）。速度のために変えない。
- BG_VENC は video-07 の背景トラック確立設定（veryfast / CRF 16）。
  背景はシーン描画時に FULL_VENC で再エンコードされる前提の中間素材。
- DRAFT_VENC は確認専用の中間ファイルだけに使う。完成品には使わない。
"""
from pathlib import Path

FPS = 30
WIDTH, HEIGHT = 1920, 1080
PIX_FMT = "yuv420p"

# シーン完成ファイルの統一エンコード設定（最終設定・変更禁止）
FULL_VENC = ["-c:v", "libx264", "-preset", "fast", "-crf", "17",
             "-pix_fmt", PIX_FMT, "-an"]
# 背景トラック（シーン内中間素材）の統一設定
BG_VENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
           "-pix_fmt", PIX_FMT, "-an"]
# 下書き確認専用（完成品には使わない）
DRAFT_W, DRAFT_H = 960, 540
DRAFT_VENC = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
              "-pix_fmt", PIX_FMT, "-an"]

# copy-concat 成立のために全シーンで一致させるストリーム条件
EXPECTED_STREAM = {
    "codec_name": "h264",
    "width": WIDTH,
    "height": HEIGHT,
    "pix_fmt": PIX_FMT,
    "avg_frame_rate": f"{FPS}/1",
}
# 下書き同士の copy-concat 用（確認専用ファイルの条件）
DRAFT_STREAM = {
    "codec_name": "h264",
    "width": DRAFT_W,
    "height": DRAFT_H,
    "pix_fmt": PIX_FMT,
    "avg_frame_rate": f"{FPS}/1",
}


def tile_frames(scenes, total, fps=FPS):
    """各シーンが担うべきフレーム数を返す（タイル尺方式）。

    シーン境界を累積量子化する：シーン i の映像は
    [round(start_i*fps), round(start_{i+1}*fps)) フレームを担う。
    つまり自シーンの内容＋直後の無音ギャップ（次シーン開始まで）を
    最終フレーム静止（tpad clone）で埋めた長さにする。
    これで全シーンを隙間なく並べるだけで音声の絶対配置と一致する
    （境界のずれは最大で半フレーム=約17ms）。
    最後のシーンは round(total*fps) まで担う。

    scenes: timeline.json の scenes（start を持つ辞書の列、時系列順）
    total : 動画全体の尺（秒）
    戻り値: フレーム数のリスト（scenes と同順）
    """
    bounds = [round(float(s["start"]) * fps) for s in scenes]
    bounds.append(round(float(total) * fps))
    return [bounds[i + 1] - bounds[i] for i in range(len(scenes))]


def pad_filter(content_dur, tile_fr, fps=FPS):
    """内容尺 content_dur（秒）を tile_fr フレームに伸ばす vf 断片を返す。
    既にタイル尺以上なら切り詰めのみ。render 側の最終段で使う想定：
        -vf "<生成フィルタ>,<pad_filter(...)>,fps=30,format=yuv420p"
        -frames:v <tile_fr>
    と併用するとフレーム数が厳密に一致する。"""
    tile_dur = tile_fr / fps
    if content_dur >= tile_dur - 1e-9:
        return "null"
    return f"tpad=stop_mode=clone:stop_duration={tile_dur - content_dur:.3f}"


def probe_stream(path):
    """ffprobe で先頭映像ストリームの主要パラメータを辞書で返す。"""
    import json, subprocess
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries",
         "stream=codec_name,width,height,pix_fmt,avg_frame_rate,nb_frames",
         "-of", "json", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {path}: {r.stderr[-400:]}")
    st = json.loads(r.stdout)["streams"][0]
    return st


def check_uniform(paths, expected=None):
    """全ファイルのストリーム条件が expected（既定は EXPECTED_STREAM）と
    一致するか検査。戻り値: (ok: bool, problems: list[str])"""
    expected = expected or EXPECTED_STREAM
    problems = []
    for p in paths:
        try:
            st = probe_stream(p)
        except Exception as e:
            problems.append(f"{Path(p).name}: probe不可 ({e})")
            continue
        for k, want in expected.items():
            got = st.get(k)
            if str(got) != str(want):
                problems.append(f"{Path(p).name}: {k}={got} （標準は {want}）")
    return (not problems), problems
