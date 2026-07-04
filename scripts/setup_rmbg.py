#!/usr/bin/env python3
"""Install ModelScope RMBG-2.0 ONNX model for crop_nobg background removal."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODEL_ID = "AI-ModelScope/RMBG-2.0"
MODEL_RELATIVE_PATH = Path("onnx") / "model.onnx"
TARGET_PATH = ROOT / ".local" / "drawai_runtime" / "models" / "rmbg" / "model.onnx"


def main() -> int:
    try:
        from modelscope import snapshot_download
    except ImportError:
        print(
            "modelscope is required to install RMBG-2.0. "
            "Run `.venv/bin/python -m pip install -r requirements.txt` first.",
            file=sys.stderr,
        )
        return 1

    print(f"Downloading {MODEL_ID}:{MODEL_RELATIVE_PATH} from ModelScope...")
    try:
        cache_dir = Path(snapshot_download(MODEL_ID, allow_file_pattern=str(MODEL_RELATIVE_PATH)))
    except TypeError:
        cache_dir = Path(snapshot_download(MODEL_ID))
    except Exception as exc:
        print(f"Failed to download RMBG-2.0 from ModelScope: {exc}", file=sys.stderr)
        return 1

    source = cache_dir / MODEL_RELATIVE_PATH
    if not source.is_file():
        candidates = sorted(cache_dir.rglob("model.onnx"))
        source = candidates[0] if candidates else source
    if not source.is_file():
        print(
            f"RMBG-2.0 ONNX file was not found under {cache_dir}. "
            f"Place the ModelScope ONNX model at {TARGET_PATH}.",
            file=sys.stderr,
        )
        return 1

    TARGET_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, TARGET_PATH)
    size_mib = TARGET_PATH.stat().st_size / 1024 / 1024
    print(f"Saved RMBG-2.0 ONNX model to {TARGET_PATH} ({size_mib:.1f} MiB).")
    print("Set HFE_ENABLE_RMBG=1 to use RMBG-2.0 for crop_nobg background removal.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
