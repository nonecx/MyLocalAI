# -*- coding: utf-8 -*-
"""Resize editable board to 60x75cm portrait, preserving all proportions."""
from pathlib import Path
from pptx import Presentation
from pptx.util import Cm

HERE = Path(__file__).resolve().parent
SRC = HERE / "exhibition_trifold_900x1340_editable_v23.pptx"
DST = HERE / "exhibition_trifold_editable_60x75cm_v23.pptx"
TARGET_W, TARGET_H = Cm(60), Cm(75)
prs = Presentation(str(SRC))
old_w, old_h = prs.slide_width, prs.slide_height
scale = min(TARGET_W / old_w, TARGET_H / old_h)
art_w, art_h = round(old_w * scale), round(old_h * scale)
offset_x, offset_y = round((TARGET_W-art_w)/2), round((TARGET_H-art_h)/2)

for slide in prs.slides:
    for shape in slide.shapes:
        shape.left = offset_x + round(shape.left * scale)
        shape.top = offset_y + round(shape.top * scale)
        shape.width = round(shape.width * scale)
        shape.height = round(shape.height * scale)
        if shape.has_text_frame:
            tf = shape.text_frame
            for p in tf.paragraphs:
                for run in p.runs:
                    if run.font.size is not None:
                        run.font.size = round(run.font.size * scale)
                # The renderer laid out each line at a controlled baseline.
                # Keep compact leading after reducing the type size.
                p.space_before = 0
                p.space_after = 0

prs.slide_width, prs.slide_height = TARGET_W, TARGET_H
prs.core_properties.title = "MyLocalAI 展板（可编辑，60×75cm）"
prs.save(str(DST))
print(f"saved={DST.name}; slide_cm=60x75; artwork_cm={art_w/360000:.2f}x{art_h/360000:.2f}; margins_cm={offset_x/360000:.2f},{offset_y/360000:.2f}; font_scale={scale:.5f}")
