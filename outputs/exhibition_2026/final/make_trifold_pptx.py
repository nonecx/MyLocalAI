# -*- coding: utf-8 -*-
"""Convert the exhibition trifold PDF (single 900x1340mm page) to a PPTX:
one slide with the exact trim size, fully covered by the 150dpi RGB rendering.
"""
from pathlib import Path
from pptx import Presentation
from pptx.util import Inches

OUT = Path(__file__).resolve().parent
SRC_PNG = OUT / "exhibition_trifold_900x1340_150dpi_RGB_v23.png"
DST = OUT / "exhibition_trifold_900x1340_v23.pptx"

DPI = 150.0
W_PX, H_PX = 5315, 7913  # 900x1340mm at 150dpi (trim, no bleed)
width_in = W_PX / DPI    # 35.433 in  (900mm)
height_in = H_PX / DPI   # 52.756 in  (1340mm), below PowerPoint's 56in cap

prs = Presentation()
prs.slide_width = Inches(width_in)
prs.slide_height = Inches(height_in)
slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank layout

picture = slide.shapes.add_picture(str(SRC_PNG), 0, 0,
                                   width=Inches(width_in),
                                   height=Inches(height_in))

props = prs.core_properties
props.title = "MyLocalAI 展示板 900x1340mm V23"
props.subject = "Exhibition trifold 900x1340mm 150dpi V23"
props.author = "MyLocalAI"

prs.save(str(DST))
print("saved", DST, "slide", prs.slide_width, "x", prs.slide_height,
      "picture", picture.width, "x", picture.height)
