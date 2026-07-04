#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from happy_figure_edit.segmentation import sam3 as _sam3  # noqa: E402


globals().update(
    {name: value for name, value in vars(_sam3).items() if not (name.startswith("__") and name.endswith("__"))}
)
main = _sam3.main


if __name__ == "__main__":
    raise SystemExit(main())
