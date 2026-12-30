# -*- coding: utf-8 -*-
"""世界史のなぜ 共通グラフィック基盤（紺×金、1920x1080）。
数字はカウントアップせず一発表示が前提（静止画段階表示でアニメ化する）。"""
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import math

W, H = 1920, 1080
NAVY1 = (10, 20, 48)
NAVY2 = (20, 38, 84)
GOLD = (217, 166, 46)
GOLD_L = (240, 199, 102)
CREAM = (245, 239, 224)
SUB = (178, 190, 217)
RED = (199, 74, 58)
SERIF = "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc"
SANS = "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"
SANSB = "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc"

def font(path, size):
    return ImageFont.truetype(path, size)

def base():
    img = Image.new("RGB", (W, H), NAVY1)
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        c = tuple(int(NAVY1[i] + (NAVY2[i] - NAVY1[i]) * t) for i in range(3))
        d.line([(0, y), (W, y)], fill=c)
    # 金の細枠
    d.rectangle([28, 28, W - 28, H - 28], outline=GOLD, width=3)
    d.rectangle([40, 40, W - 40, H - 40], outline=(120, 96, 40), width=1)
    return img, d

def text_c(d, cx, y, s, f, fill=CREAM, anchor="ma"):
    d.text((cx, y), s, font=f, fill=fill, anchor=anchor)
    return y + f.size

def wrap(s, n):
    return [s[i:i + n] for i in range(0, len(s), n)]

def panel(d, box, fill=(16, 30, 66), outline=GOLD, width=3, radius=18):
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)

def fit_image(img, box_w, box_h, bg=(10, 20, 48)):
    """画像を box に cover で配置した新規画像を返す（中央クロップ）"""
    src = img.convert("RGB")
    scale = max(box_w / src.width, box_h / src.height)
    nw, nh = int(src.width * scale + 0.5), int(src.height * scale + 0.5)
    src = src.resize((nw, nh), Image.LANCZOS)
    x = (nw - box_w) // 2
    y = (nh - box_h) // 2
    return src.crop((x, y, x + box_w, y + box_h))

def caption_bar(img, text, sub=None):
    """写真シーン用：下部に紺の帯＋見出しを焼き込む"""
    d = ImageDraw.Draw(img, "RGBA")
    d.rectangle([0, H - 210, W, H], fill=(8, 15, 38, 215))
    d.line([(0, H - 210), (W, H - 210)], fill=GOLD, width=4)
    d.text((70, H - 178), text, font=font(SERIF, 64), fill=CREAM)
    if sub:
        d.text((72, H - 92), sub, font=font(SANS, 36), fill=SUB)
    return img
