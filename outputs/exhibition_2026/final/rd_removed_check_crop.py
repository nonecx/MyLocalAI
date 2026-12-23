# -*- coding: utf-8 -*-
"""Crop the center-panel region where section 09「研发迭代｜按资料重构」used
to be (v11 y≈960–1100mm logical), plus the following section 10 heading, to
prove the block is gone and whitespace remains: rd_removed_check.png"""
from PIL import Image
from pathlib import Path
OUT = Path(__file__).resolve().parent
SRC = OUT / "exhibition_trifold_900x1340_150dpi_RGB_v12.png"
S = 150 / 25.4  # px per mm
def body_y(y):
    return 180.0 + (y - 265.0) * 1.08 if y >= 220 else y
# logical x 320–580mm (center panel full width incl. margins),
# logical y 945–1135mm (empty 09 area + section 10 heading for context)
x0, x1 = round(320 * S), round(580 * S)
y0, y1 = round(body_y(945) * S), round(body_y(1135) * S)
im = Image.open(SRC)
crop = im.crop((x0, y0, x1, y1))
crop.save(OUT / "rd_removed_check.png", optimize=True)
print("saved rd_removed_check.png", crop.size)
