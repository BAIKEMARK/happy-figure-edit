#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from happy_figure_edit.segmentation import ocr_icon_text as _ocr_icon_text  # noqa: E402


globals().update(
    {name: value for name, value in vars(_ocr_icon_text).items() if not (name.startswith("__") and name.endswith("__"))}
)
