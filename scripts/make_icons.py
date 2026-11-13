#!/usr/bin/env python3
"""生成应用图标：ICON.PNG(64) / ICON_256.PNG(256) 与 ui/images/icon_{64,256}.png"""
import os
from PIL import Image, ImageDraw

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(BASE, "pkg")
S = 1024  # 超采样尺寸

BLUE = (22, 119, 255, 255)
BLUE_DARK = (10, 78, 190, 255)
WHITE = (255, 255, 255, 255)


def rounded(draw, box, radius, fill):
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def build():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 背景：圆角方块（纯色，无渐变）
    rounded(d, (24, 24, S - 24, S - 24), 232, BLUE)

    # 显示器外框
    rounded(d, (216, 292, S - 216, 690), 56, WHITE)
    # 屏幕内凹
    rounded(d, (268, 344, S - 268, 638), 30, BLUE)
    # 显示器底座
    rounded(d, (462, 690, S - 462, 736), 20, WHITE)
    rounded(d, (356, 736, S - 356, 786), 24, WHITE)

    # 双向数据箭头（中继语义）
    ax0, ax1 = 344, S - 344
    cy_up, cy_dn = 430, 552
    thick = 40
    # 上箭头：向右
    d.rectangle((ax0, cy_up - thick // 2, ax1 - 54, cy_up + thick // 2), fill=WHITE)
    d.polygon([(ax1 - 66, cy_up - 72), (ax1 + 34, cy_up), (ax1 - 66, cy_up + 72)], fill=WHITE)
    # 下箭头：向左
    d.rectangle((ax0 + 54, cy_dn - thick // 2, ax1, cy_dn + thick // 2), fill=WHITE)
    d.polygon([(ax0 + 66, cy_dn - 72), (ax0 - 34, cy_dn), (ax0 + 66, cy_dn + 72)], fill=WHITE)

    return img


def emit(img, size, *paths):
    out = img.resize((size, size), Image.LANCZOS)
    for p in paths:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        out.save(p, "PNG", optimize=True)
        print("wrote", p, out.size)


def main():
    img = build()
    emit(img, 64, os.path.join(PKG, "ICON.PNG"),
         os.path.join(PKG, "app", "ui", "images", "icon_64.png"))
    emit(img, 256, os.path.join(PKG, "ICON_256.PNG"),
         os.path.join(PKG, "app", "ui", "images", "icon_256.png"))


if __name__ == "__main__":
    main()
