# -*- coding: utf-8 -*-
"""Export the bleed-rendered board image for the editable PPTX background.

Reuses the V23 renderer's own helpers (make_bleed) so the background is
pixel-identical to the printed PDF page (5315x7913 trim + 2x18px bleed).
Run AFTER render_exhibition_board_v23.py.
"""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_exhibition_board_v23 as R  # noqa: E402

out_path = R.OUT / "exhibition_trifold_900x1340_bleedRGB_v23.png"
R.make_bleed(R.im, R.BLEED_PX).save(out_path, format="PNG", dpi=(150, 150), optimize=True)
print("saved", out_path, out_path.stat().st_size)
