# -*- coding: utf-8 -*-
"""Build an EDITABLE PPTX of the exhibition trifold (V23).

One 906x1346mm slide (900x1340mm trim + 3mm bleed each side, identical to the
print PDF page). Layer 1: the text-free bleed-rendered board image (all cards,
rules, arrows, screenshots; generated with EXHIBITION_SKIP_TEXT=1). Layer 2:
every text span from the renderer's TEXT_LAYER as a native PowerPoint text box
at the same physical position, font size, color, weight and family, so all
copy can be edited directly in PowerPoint without ghosting the background.

Run AFTER render_exhibition_board_v23.py and the EXHIBITION_SKIP_TEXT=1
background export.
"""
from pathlib import Path
import sys
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.oxml.ns import qn

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import render_exhibition_board_v23 as R  # noqa: E402

DPI = 150.0
PX2IN = 1.0 / DPI
CN_FONT = "微软雅黑"
LATIN_FONT = "Bahnschrift"


def set_ea_font(run, name):
    rPr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs"):
        el = rPr.find(qn(tag))
        if el is None:
            el = rPr.makeelement(qn(tag), {})
            rPr.append(el)
        el.set("typeface", name)


def build():
    prs = Presentation()
    W = (R.W + 2 * R.BLEED_PX) * PX2IN   # 35.67 in (906mm)
    H = (R.H + 2 * R.BLEED_PX) * PX2IN   # 52.99 in (1346mm)
    prs.slide_width = Inches(W)
    prs.slide_height = Inches(H)
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    bg = HERE / "exhibition_trifold_900x1340_bleedRGB_notext_v23.png"
    slide.shapes.add_picture(str(bg), 0, 0, width=Inches(W), height=Inches(H))

    for span in R.TEXT_LAYER:
        x_in = (span["x_mm"] + R.BLEED_MM) / 25.4
        y_in = (span["y_mm"] + R.BLEED_MM) / 25.4
        w_in = span["width_mm"] / 25.4
        pt = span["pt"]
        box = slide.shapes.add_textbox(
            Inches(x_in), Inches(y_in),
            Inches(w_in + 0.03), Inches(pt / 72 * 1.4))
        tf = box.text_frame
        tf.word_wrap = False
        tf.margin_left = tf.margin_right = 0
        tf.margin_top = tf.margin_bottom = 0
        p = tf.paragraphs[0]
        run = p.add_run()
        run.text = span["text"]
        run.font.size = Pt(pt)
        run.font.bold = bool(span.get("bold"))
        r, g, b = span.get("color", [18, 34, 43])
        run.font.color.rgb = RGBColor(r, g, b)
        if span.get("latin"):
            run.font.name = LATIN_FONT
        else:
            run.font.name = CN_FONT
            set_ea_font(run, CN_FONT)

    props = prs.core_properties
    props.title = "MyLocalAI 展示板 900x1340mm V23（可编辑）"
    props.author = "MyLocalAI"
    dst = HERE / "exhibition_trifold_900x1340_editable_v23.pptx"
    prs.save(str(dst))
    print("saved", dst.name, "textboxes", len(R.TEXT_LAYER),
          "slide_in", round(W, 3), "x", round(H, 3))


if __name__ == "__main__":
    build()
