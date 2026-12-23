# -*- coding: utf-8 -*-
"""Resize the editable trifold PPTX to an exact 50x80cm portrait slide.
All shapes (including native textboxes) are uniformly scaled and centered,
so the artwork is not distorted. The original editable PPTX remains intact.
"""
from pathlib import Path
from pptx import Presentation
from pptx.util import Cm

HERE = Path(__file__).resolve().parent
SRC = HERE / "exhibition_trifold_900x1340_editable_v23.pptx"
DST = HERE / "exhibition_trifold_editable_50x80cm_v23.pptx"
TARGET_W = Cm(50)
TARGET_H = Cm(80)

prs = Presentation(str(SRC))
old_w, old_h = prs.slide_width, prs.slide_height
scale = min(TARGET_W / old_w, TARGET_H / old_h)
new_art_w = round(old_w * scale)
new_art_h = round(old_h * scale)
offset_x = int((TARGET_W - new_art_w) / 2)
offset_y = int((TARGET_H - new_art_h) / 2)

for slide in prs.slides:
    for shape in slide.shapes:
        shape.left = offset_x + round(shape.left * scale)
        shape.top = offset_y + round(shape.top * scale)
        shape.width = round(shape.width * scale)
        shape.height = round(shape.height * scale)
        if shape.has_text_frame:
            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    if run.font.size is not None:
                        run.font.size = round(run.font.size * scale)

prs.slide_width = TARGET_W
prs.slide_height = TARGET_H
prs.core_properties.title = "MyLocalAI 展示板（可编辑，50×80cm）"
prs.save(str(DST))
print("saved", DST.name)
print("slide_cm", round(prs.slide_width / 360000, 3), "x", round(prs.slide_height / 360000, 3))
print("art_cm", round(new_art_w / 360000, 3), "x", round(new_art_h / 360000, 3))
print("offset_cm", round(offset_x / 360000, 3), round(offset_y / 360000, 3), "scale", round(scale, 5))
