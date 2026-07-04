#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from happy_figure_edit import assets as _assets  # noqa: E402


globals().update(
    {name: value for name, value in vars(_assets).items() if not (name.startswith("__") and name.endswith("__"))}
)
