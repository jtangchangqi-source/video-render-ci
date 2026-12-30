#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""video-14 描画（video-13 render.py の方式を踏襲）。
- 視覚は gfx PNG（自作図解・自作地図）／kit 写真（ズーム動画化）／地図アニメの段階切替。
- 2026-12-28 競合分析の適用：時代リボン（右下に現在の年・時代を常時表示）と
  章ラベル（左上に常時表示）を全セグメントのオーバーレイで出す。写真には
  短いキャプションと典拠ラベルを同じオーバーレイに含める。
  リボンは字幕帯（画面下部15％）と干渉しないよう下から約176pxの位置に置く。
- 字幕はシーン別 ASS（台本の原文表記）。
- 出力: scenes/scene_XX.mp4, timeline.json（idx 付き）, subs/scene_XX.ass, bgvid/*.mp4
- --prep-only: timeline.json と ASS だけ作る。
"""
import json, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).parent

def _find_pipeline():
    for cand in (HERE.parent / "pipeline", HERE.parent.parent / "pipeline",
                 HERE / "pipeline",
                 Path.home() / "workspace/ai-income/gambling-affiliate/pipeline"):
        if (cand / "render_scene.py").exists():
            return cand
    raise SystemExit("pipeline/render_scene.py not found")

sys.path.insert(0, str(_find_pipeline()))
sys.path.insert(0, str(HERE))
from render_scene import render_scene
from scene_spec import tile_frames

KIT = HERE.parent / "kit"
GFXD = HERE / "gfx"
SCENES_DIR = HERE / "scenes"; SCENES_DIR.mkdir(exist_ok=True)
BGVID = HERE / "bgvid"; BGVID.mkdir(exist_ok=True)
SUBS = HERE / "subs"; SUBS.mkdir(exist_ok=True)

units = json.loads((HERE / "units.json").read_text(encoding="utf-8"))
N = len(units)
starts, ends, t = [], [], 0.0
for u in units:
    starts.append(t)
    t += u["speech_dur"]
    ends.append(t)
    t += u["gap_after"]
TOTAL = ends[-1] + 0.5

def G(name):  # gfx 図解
    return ("gfx", name)

def P(fname, cap=None, src=None):  # kit 写真（キャプション＋典拠ラベル）
    return ("photo", fname, cap, src)

def A(name):  # 地図アニメ（bgvid の mp4）
    return ("anim", name)

def FZ(name, at):  # 地図アニメの最終フレーム静止
    return ("freeze", name, at)

# (開始ユニット, 視覚) の段階リスト, (開始ユニット, 終了ユニット)
SCENE_SPEC = [
    ([(0, P("jerusalem_dome.jpg", "エルサレム旧市街と岩のドーム", "AVRAHAM GRAICER／CC BY-SA 4.0（Wikimedia Commons）"))], (0, 3)),
    ([(4, G("ch0_num200.png")), (5, G("ch0_num8.png"))], (4, 5)),
    ([(6, P("constantinople_walls.jpg", "コンスタンティノープルの城壁", "Kyle Magnuson／CC BY 2.0（Wikimedia Commons）"))], (6, 10)),
    ([(11, A("routes.mp4"))], (11, 15)),
    ([(16, G("map_states_1099.png"))], (16, 19)),
    ([(20, P("clermont.jpg", "クレルモン公会議（15世紀の写本挿絵）", "パブリックドメイン（当時の想像を含む挿絵）"))], (20, 24)),
    ([(25, A("routes.mp4"))], (25, 28)),
    ([(29, A("territory.mp4"))], (29, 33)),
    ([(34, G("ch1_attrition.png"))], (34, 36)),
    ([(37, P("siege_miniature.jpg", "エルサレム攻囲（13世紀の写本挿絵）", "パブリックドメイン（中世写本の挿絵）"))], (37, 39)),
    ([(40, G("ch1_states.png"))], (40, 42)),
    ([(43, P("jerusalem_dome.jpg", "エルサレム旧市街と岩のドーム", "AVRAHAM GRAICER／CC BY-SA 4.0（Wikimedia Commons）"))], (43, 47)),
    ([(48, G("map_states_1099.png"))], (48, 50)),
    ([(51, A("territory.mp4"))], (51, 53)),
    ([(54, P("clermont.jpg", "クレルモン公会議（15世紀の写本挿絵）", "パブリックドメイン（当時の想像を含む挿絵）"))], (54, 57)),
    ([(58, FZ("routes.mp4", 9.9))], (58, 62)),
    ([(63, P("jerusalem_dome.jpg", "エルサレム旧市街と岩のドーム", "AVRAHAM GRAICER／CC BY-SA 4.0（Wikimedia Commons）"))], (63, 66)),
    ([(67, G("ch2_num88.png"))], (67, 68)),
    ([(69, A("routes.mp4"))], (69, 72)),
    ([(73, P("acre.jpg", "アッコンの港", "Yaniv Ben-Arie／CC BY-SA 2.0（Wikimedia Commons）"))], (73, 78)),
    ([(79, P("clermont.jpg", "クレルモン公会議（15世紀の写本挿絵）", "パブリックドメイン（当時の想像を含む挿絵）"))], (79, 82)),
    ([(83, G("ch3_def_shokuyu.png"))], (83, 88)),
    ([(89, P("clermont.jpg", "クレルモン公会議（15世紀の写本挿絵）", "パブリックドメイン（当時の想像を含む挿絵）")), (91, G("ch2_cycle.png"))], (89, 92)),
    ([(93, A("routes.mp4"))], (93, 95)),
    ([(96, G("ch3_tax.png"))], (96, 99)),
    ([(100, P("jerusalem_dome.jpg", "エルサレム旧市街と岩のドーム", "AVRAHAM GRAICER／CC BY-SA 4.0（Wikimedia Commons）"))], (100, 102)),
    ([(103, G("ch3_cost.png"))], (103, 106)),
    ([(107, P("templar_seal.jpg", "テンプル騎士団の印章", "パブリックドメイン"))], (107, 109)),
    ([(110, G("ch4_def_order.png"))], (110, 112)),
    ([(113, P("templar_seal.jpg", "テンプル騎士団の印章", "パブリックドメイン"))], (113, 116)),
    ([(117, P("krak.jpg", "クラク・デ・シュヴァリエ（シリア）", "Bernard Gagnon／CC BY-SA 4.0（Wikimedia Commons）"))], (117, 119)),
    ([(120, G("ch4_orders.png"))], (120, 123)),
    ([(124, P("galley.jpg", "ヴェネツィアのガレー船（模型）", "Myriam Thyes／パブリックドメイン（Wikimedia Commons）"))], (124, 127)),
    ([(128, A("territory.mp4"))], (128, 129)),
    ([(130, P("galley.jpg", "ヴェネツィアのガレー船（模型）", "Myriam Thyes／パブリックドメイン（Wikimedia Commons）"))], (130, 133)),
    ([(134, G("ch5_contract.png"))], (134, 138)),
    ([(139, A("routes.mp4"))], (139, 142)),
    ([(143, P("constantinople_walls.jpg", "コンスタンティノープルの城壁", "Kyle Magnuson／CC BY 2.0（Wikimedia Commons）"))], (143, 147)),
    ([(148, G("ch5_contract.png"))], (148, 153)),
    ([(154, P("constantinople_walls.jpg", "コンスタンティノープルの城壁", "Kyle Magnuson／CC BY 2.0（Wikimedia Commons）"))], (154, 157)),
    ([(158, A("territory.mp4"))], (158, 160)),
    ([(161, P("clermont.jpg", "クレルモン公会議（15世紀の写本挿絵）", "パブリックドメイン（当時の想像を含む挿絵）"))], (161, 164)),
    ([(165, P("acre.jpg", "アッコンの港", "Yaniv Ben-Arie／CC BY-SA 2.0（Wikimedia Commons）"))], (165, 168)),
    ([(169, P("jerusalem_dome.jpg", "エルサレム旧市街と岩のドーム", "AVRAHAM GRAICER／CC BY-SA 4.0（Wikimedia Commons）"))], (169, 172)),
    ([(173, P("frederick2.jpg", "フリードリヒ2世と鷹（13世紀写本の挿絵）", "パブリックドメイン（同時代の写本挿絵）"))], (173, 177)),
    ([(178, G("ch6_treaty.png"))], (178, 183)),
    ([(184, P("louis9.jpg", "ルイ9世（中世の細密画）", "パブリックドメイン（同時代の肖像ではない）"))], (184, 186)),
    ([(187, G("ch6_cost.png")), (189, G("ch6_ransom.png"))], (187, 189)),
    ([(190, P("acre.jpg", "アッコンの港", "Yaniv Ben-Arie／CC BY-SA 2.0（Wikimedia Commons）"))], (190, 193)),
    ([(194, P("jerusalem_dome.jpg", "エルサレム旧市街と岩のドーム", "AVRAHAM GRAICER／CC BY-SA 4.0（Wikimedia Commons）"))], (194, 197)),
    ([(198, A("territory.mp4"))], (198, 201)),
    ([(202, G("ch7_num1291.png"))], (202, 205)),
    ([(206, P("acre.jpg", "アッコンの港", "Yaniv Ben-Arie／CC BY-SA 2.0（Wikimedia Commons）"))], (206, 209)),
    ([(210, G("ch4_orders.png"))], (210, 213)),
    ([(214, P("krak.jpg", "クラク・デ・シュヴァリエ（シリア）", "Bernard Gagnon／CC BY-SA 4.0（Wikimedia Commons）"))], (214, 217)),
    ([(218, G("ch8_summary.png"))], (218, 220)),
    ([(221, P("jerusalem_dome.jpg", "エルサレム旧市街と岩のドーム", "AVRAHAM GRAICER／CC BY-SA 4.0（Wikimedia Commons）"))], (221, 224)),
    ([(225, A("territory.mp4"))], (225, 228)),
    ([(229, G("ch8_next.png"))], (229, 232)),
    ([(233, P("jerusalem_dome.jpg", "エルサレム旧市街と岩のドーム", "AVRAHAM GRAICER／CC BY-SA 4.0（Wikimedia Commons）"))], (233, 235)),
]

# 時代リボン（右下常時表示）：シーンごとの現在の年・時代
SCENE_ERA = [
    "1099年",
    "約200年・8回",
    "失敗の連続",
    "今回の問い",
    "1095年",
    "1095年 クレルモン",
    "1096年 出発",
    "第1回十字軍",
    "1099年 到着",
    "1099年 陥落",
    "十字軍国家",
    "帰国と前線",
    "数え方の前提",
    "1144年",
    "1146年 説教",
    "第2回十字軍",
    "1187年",
    "88年",
    "第3回十字軍",
    "1189〜1192年",
    "敗北と再動員",
    "贖宥",
    "誓いと説教",
    "お金の制度",
    "1199〜1215年",
    "費用の数字",
    "制度の力",
    "騎士修道会",
    "1113〜1190年",
    "城と送金",
    "常設の担い手",
    "海路の補給",
    "前線の維持",
    "1198〜1201年",
    "1201年 契約",
    "1202年",
    "1202年 ザラ",
    "皇子の提案",
    "1204年",
    "ラテン帝国",
    "1212年",
    "1219〜1221年",
    "エジプトの提案",
    "1228年",
    "1229年",
    "ルイ9世",
    "第7回十字軍",
    "1250年 身代金",
    "1250〜1254年",
    "1270年",
    "なぜ終わったのか",
    "1291年",
    "足場の消滅",
    "騎士団のその後",
    "1312年",
    "まとめ",
    "締め",
    "振り返り",
    "次回予告",
    "締め",
]

from script_data import CHAPTERS

def make_overlay(si, k, chapter, era, cap=None, src=None):
    """章ラベル（左上）＋時代リボン（右下）＋写真キャプション/典拠（左上）の
    フルフレーム透明PNGを返す。生成済みなら再利用する。"""
    out = BGVID / f"ovl_{si:02d}_{k}.png"
    if out.exists():
        return out
    from PIL import Image, ImageDraw
    import sys as _sys
    _sys.path.insert(0, str(HERE))
    from gfx_lib import font as gfont, SANSB as _SANSB, SANS as _SANS, GOLD as _GOLD
    img = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f_ch = gfont(_SANSB, 30)
    tw = d.textlength(chapter, font=f_ch)
    d.rounded_rectangle([36, 10, 36 + tw + 36, 62], radius=10,
                        fill=(10, 16, 34, 225), outline=_GOLD, width=2)
    d.text((54, 21), chapter, font=f_ch, fill=(245, 239, 224))
    if cap:
        f_cap = gfont(_SANSB, 30)
        f_src = gfont(_SANS, 23)
        w1 = d.textlength(cap, font=f_cap)
        w2 = d.textlength(src, font=f_src) if src else 0
        wdt = max(w1, w2) + 36
        hgt = 96 + (92 if src else 58)
        d.rounded_rectangle([36, 96, 36 + wdt, hgt], radius=10,
                            fill=(10, 16, 34, 200), outline=(120, 96, 40), width=1)
        d.text((54, 107), cap, font=f_cap, fill=(240, 199, 102))
        if src:
            d.text((54, 149), src, font=f_src, fill=(178, 190, 217))
    f_era = gfont(_SANSB, 34)
    ew = d.textlength(era, font=f_era)
    x1 = 1884
    x0 = x1 - ew - 40
    d.rounded_rectangle([x0, 838, x1, 904], radius=10,
                        fill=(10, 16, 34, 225), outline=_GOLD, width=2)
    d.text((x0 + 20, 853), era, font=f_era, fill=(240, 199, 102))
    img.save(out)
    return out

def clip_dur(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0
_flat = []
for _stages, (a, b) in SCENE_SPEC:
    _flat += list(range(a, b + 1))
    assert _stages[0][0] == a, f"stage start mismatch at {a}"
    assert all(x[0] >= a and x[0] <= b for x in _stages), f"stage out of range at {a}"
assert _flat == list(range(N)), f"scene/unit partition mismatch: {len(_flat)} vs {N}"

def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("FAILED:", " ".join(map(str, cmd))[:300]); print(r.stderr[-1500:]); sys.exit(1)
    return r

def make_zoom(png_path, dur, out):
    frames = max(2, int(dur * 30))
    vf = (f"scale=3840:2160,zoompan=z='1+0.05*on/{frames}':x='iw/2-(iw/zoom/2)':"
          f"y='ih/2-(ih/zoom/2)':d={frames}:s=1920x1080:fps=30,format=yuv420p,setrange=tv")
    run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(png_path), "-vf", vf,
         "-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", str(out)])
    return out

def prep_photo(fname):
    """写真を 1920x1080 cover に整えて bgvid 用 PNG を返す。
    cover は制作側で事前生成して束に同梱する（生成済みなら PIL を読み込まない）。"""
    out = BGVID / (Path(fname).stem + "_cover.png")
    if not out.exists():
        from PIL import Image
        src = Image.open(KIT / fname).convert("RGB")
        scale = max(1920 / src.width, 1080 / src.height)
        src = src.resize((int(src.width * scale + 0.5), int(src.height * scale + 0.5)), Image.LANCZOS)
        x = (src.width - 1920) // 2
        y = (src.height - 1080) // 2
        src.crop((x, y, x + 1920, y + 1080)).save(out)
    return out

def wrap(text, n=19):
    out, cur = [], ""
    for ch in text:
        cur += ch
        if len(cur) >= n and ch in "、。":
            out.append(cur); cur = ""
    if cur:
        out.append(cur)
    return "\\N".join(out)

def ass_ts(sec):
    h = int(sec // 3600); m = int(sec % 3600 // 60); s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"

ASS_HEAD = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,Noto Sans CJK JP,54,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,3.5,1,2,60,60,44,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

def main():
    prep_only = "--prep-only" in sys.argv
    scene_defs = []
    for si, (stages, (a, b)) in enumerate(SCENE_SPEC):
        uids = list(range(a, b + 1))
        s0 = starts[a]
        s1 = ends[b] + (units[b]["gap_after"] if si < len(SCENE_SPEC) - 1 else 0.5)
        scene_defs.append({"stages": stages, "units": uids, "start": s0, "dur": round(s1 - s0, 3)})
    tiles = tile_frames(scene_defs, TOTAL)
    for s, tf in zip(scene_defs, tiles):
        s["tile_frames"] = tf
    for si, s in enumerate(scene_defs):
        dur = s["dur"]
        bg, ovl = [], []
        stages = s["stages"]
        chapter = CHAPTERS[units[s["units"][0]]["chapter"]]
        era = SCENE_ERA[si]
        for k, (u0, vis) in enumerate(stages):
            seg_start = starts[u0] - s["start"]
            seg_end = (starts[stages[k + 1][0]] - s["start"]) if k + 1 < len(stages) else dur
            seg_dur = round(seg_end - seg_start, 3)
            cap = src = None
            if vis[0] == "gfx":
                bg.append(["img", str(GFXD / vis[1]), seg_dur])
            elif vis[0] == "photo":
                _, fname, cap, src = vis
                bgv = BGVID / f"zoom_s{si:02d}_{k}.mp4"
                if not prep_only and not bgv.exists():
                    make_zoom(prep_photo(fname), seg_dur + 0.1, bgv)
                bg.append(["clip", str(bgv), 1.0, seg_dur])
            elif vis[0] == "anim":
                path = BGVID / vis[1]
                cd = clip_dur(path) if path.exists() else 0.0
                speed = min(1.0, cd / seg_dur) if cd > 0 else 1.0
                bg.append(["clip", str(path), round(speed, 4), seg_dur])
            elif vis[0] == "freeze":
                bg.append(["freeze", str(BGVID / vis[1]), vis[2], seg_dur])
            else:
                raise ValueError(f"unknown vis: {vis}")
            if not prep_only:
                ovl.append([str(make_overlay(si, k, chapter, era, cap, src)), 0, 0,
                            round(seg_start, 3), round(seg_end, 3), False])
        ass = SUBS / f"scene_{si:02d}.ass"
        lines = [ASS_HEAD]
        for uidx in s["units"]:
            lines.append(f"Dialogue: 0,{ass_ts(starts[uidx]-s['start'])},{ass_ts(ends[uidx]-s['start'])},Main,,0,0,0,,{wrap(units[uidx]['text'])}")
        ass.write_text("\n".join(lines), encoding="utf-8")
        if prep_only:
            continue
        scene = {"bg": bg, "ovl": ovl, "ass": str(ass), "dur": dur}
        out = SCENES_DIR / f"scene_{si:02d}.mp4"
        t0 = time.time()
        render_scene(scene, out, tile_fr=s["tile_frames"])
        print(f"scene {si:02d} ({len(s['units'])}u, {dur:.1f}s) {time.time()-t0:.0f}s", flush=True)
    tl = {"total": TOTAL,
          "units": {str(i): {"start": round(starts[i], 3), "end": round(ends[i], 3)} for i in range(N)},
          "scenes": [{"idx": si, "start": s["start"], "dur": s["dur"], "units": s["units"]}
                     for si, s in enumerate(scene_defs)]}
    (HERE / "timeline.json").write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"TOTAL {TOTAL:.1f}s = {TOTAL/60:.1f}min, scenes {len(scene_defs)}")

if __name__ == "__main__":
    main()
