#!/usr/bin/env python3
"""
SAM3 icon/element segmentation helper for happy-figure-edit.

Runs Meta SAM3 (text-prompted grounding) on an input figure image and writes
candidate region boxes + an overlay PNG into the output directory.  The expert
can use these regions as bbox hints when writing expert_response.json instead
of eyeballing every icon from scratch.

This script is designed to run under the drawai runtime venv which already has
torch + sam3 + cv2 installed:

    /Users/zdl/project/drawai/.local/drawai_runtime/.venv/bin/python \
        scripts/sam_segment.py --image <path> --out-dir <dir>

The SAM3 checkpoint and BPE are read from a local runtime tree.  The current
project can use `.local/drawai_runtime` (or any path passed via
--sam3-runtime-root) while running in this repository's `.venv`.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import sys
import time
import types
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Path defaults — point at the drawai runtime tree.
# ---------------------------------------------------------------------------
DEFAULT_SAM3_RUNTIME_ROOT = Path(".local/drawai_runtime")
DEFAULT_CONFIG_PATHS = (
    Path("config/sam3_runtime.json"),
    Path("config/sam3_runtime.example.json"),
)

# Default text prompts mirroring drawai's DEFAULT_SAM3_PROMPTS.
DEFAULT_PROMPTS: list[dict[str, Any]] = [
    {"id": "icon", "text": "icon", "confidence_threshold": 0.30},
    {"id": "picture", "text": "picture", "confidence_threshold": 0.30},
    {"id": "arrow", "text": "arrow", "confidence_threshold": 0.30},
    {"id": "border", "text": "border", "confidence_threshold": 0.30},
    {"id": "content_box", "text": "content box", "confidence_threshold": 0.15},
    {"id": "grid", "text": "grid", "confidence_threshold": 0.30},
]

# Colours for the overlay (cycling).
OVERLAY_COLORS = [
    "#FF4444", "#4444FF", "#44BB44", "#BB44BB",
    "#FF8800", "#00BBBB", "#FF44BB", "#88FF44",
]


# ---------------------------------------------------------------------------
# Runtime paths
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Sam3Paths:
    runtime_root: Path

    @property
    def source_dir(self) -> Path:
        return self.runtime_root / "source" / "sam3" / "sam3"

    @property
    def checkpoint(self) -> Path:
        return self.runtime_root / "models" / "sam3" / "sam3.pt"

    @property
    def bpe(self) -> Path:
        return self.runtime_root / "models" / "sam3" / "bpe_simple_vocab_16e6.txt.gz"

    def validate(self) -> None:
        missing = [p for p in (self.checkpoint, self.bpe) if not p.exists()]
        if missing:
            detail = "\n".join(str(p) for p in missing)
            raise FileNotFoundError(f"SAM3 runtime is missing required files:\n{detail}")


@dataclass(frozen=True)
class Sam3RunConfig:
    runtime_root: Path
    device: str
    prompts: list[dict[str, Any]]
    max_masks: int
    merge_threshold: float
    python: Path | None = None


def platform_key() -> str:
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def load_json_config(path: Path | None) -> dict[str, Any]:
    if path is None:
        for candidate in DEFAULT_CONFIG_PATHS:
            if candidate.exists():
                return _read_json_config(candidate)
        return {}
    if not path.exists():
        raise FileNotFoundError(f"SAM3 config file not found: {path}")
    return _read_json_config(path)


def _read_json_config(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"SAM3 config must be a JSON object: {path}")
    return data


def select_platform_value(value: Any, key: str) -> Any:
    if not isinstance(value, dict):
        return value
    for candidate in (key, "default", "all"):
        if candidate in value:
            return value[candidate]
    return None


def resolve_run_config(args: argparse.Namespace) -> Sam3RunConfig:
    config_path = Path(args.config).expanduser() if args.config else None
    config = load_json_config(config_path)
    key = platform_key()

    runtime_root = (
        args.sam3_runtime_root
        or os.environ.get("DRAWAI_SAM3_RUNTIME_ROOT")
        or select_platform_value(config.get("sam3_runtime_root"), key)
        or str(DEFAULT_SAM3_RUNTIME_ROOT)
    )
    device = (
        args.device
        or os.environ.get("DRAWAI_SAM3_DEVICE")
        or select_platform_value(config.get("device"), key)
        or "cpu"
    )
    python_path = args.python or select_platform_value(config.get("python"), key)

    prompts = parse_prompts(args.prompts, config.get("prompts"))
    max_masks = int(args.max_masks if args.max_masks is not None else config.get("max_masks", 80))
    merge_threshold = float(
        args.merge_threshold if args.merge_threshold is not None else config.get("merge_threshold", 0.0)
    )

    return Sam3RunConfig(
        runtime_root=Path(str(runtime_root)).expanduser(),
        device=str(device),
        prompts=prompts,
        max_masks=max_masks,
        merge_threshold=merge_threshold,
        python=Path(str(python_path)).expanduser() if python_path else None,
    )


def parse_prompts(cli_prompts: str | None, config_prompts: Any = None) -> list[dict[str, Any]]:
    if cli_prompts:
        prompts = []
        for text in [p.strip() for p in cli_prompts.split(",") if p.strip()]:
            prompts.append({"id": text.replace(" ", "_"), "text": text, "confidence_threshold": 0.30})
        return prompts
    if config_prompts is None:
        return [dict(item) for item in DEFAULT_PROMPTS]
    if not isinstance(config_prompts, list):
        raise ValueError("SAM3 config field 'prompts' must be a list")
    prompts = []
    for index, item in enumerate(config_prompts, start=1):
        if isinstance(item, str):
            text = item.strip()
            if text:
                prompts.append({"id": text.replace(" ", "_"), "text": text, "confidence_threshold": 0.30})
            continue
        if not isinstance(item, dict):
            raise ValueError(f"SAM3 prompt #{index} must be a string or object")
        text = str(item.get("text") or "").strip()
        if not text:
            raise ValueError(f"SAM3 prompt #{index} is missing text")
        prompt_id = str(item.get("id") or text.replace(" ", "_")).strip()
        threshold = float(item.get("confidence_threshold", 0.30))
        prompts.append({"id": prompt_id, "text": text, "confidence_threshold": threshold})
    if not prompts:
        raise ValueError("SAM3 config must define at least one prompt")
    return prompts


# ---------------------------------------------------------------------------
# CPU fallback patches (extracted from drawai local_runtime.py)
# ---------------------------------------------------------------------------
def install_edt_fallback() -> None:
    """Inject a cv2-based edt_triton so sam3 imports without triton on CPU."""
    if "sam3.model.edt" in sys.modules:
        return
    if importlib.util.find_spec("triton") is not None:
        return
    module = types.ModuleType("sam3.model.edt")

    def _edt_fallback(data: Any) -> Any:
        import cv2
        import numpy as np
        import torch

        if data.dim() != 3:
            raise AssertionError("EDT fallback expects BxHxW tensor")
        device = data.device
        masks = data.detach().to("cpu").numpy().astype("uint8")
        distances = [cv2.distanceTransform(m, cv2.DIST_L2, 0) for m in masks]
        return torch.from_numpy(np.stack(distances)).to(device=device, dtype=torch.float32)

    module.edt_triton = _edt_fallback
    sys.modules["sam3.model.edt"] = module


def patch_vitdet_addmm() -> None:
    """Replace fused addmm_act with pure-torch fallback for CPU inference."""
    import sam3.model.vitdet as vitdet
    import torch

    def _safe_addmm_act(activation: Any, linear: Any, mat1: Any) -> Any:
        output = linear(mat1)
        if activation in (torch.nn.functional.relu, torch.nn.ReLU):
            return torch.nn.functional.relu(output)
        if activation in (torch.nn.functional.gelu, torch.nn.GELU):
            return torch.nn.functional.gelu(output)
        raise ValueError(f"Unexpected activation {activation}")

    vitdet.addmm_act = _safe_addmm_act


@contextmanager
def torch_device_patch(torch_module: Any, device: str):
    """Redirect cuda-targeted factory calls + disable pin_memory on CPU."""
    if str(device).startswith("cuda"):
        yield
        return
    # Redirect factory functions
    factory_names = ("arange", "empty", "full", "ones", "tensor", "zeros")
    originals = {n: getattr(torch_module, n) for n in factory_names if callable(getattr(torch_module, n, None))}

    def _redirect(orig):
        def _wrapped(*args, **kwargs):
            if kwargs.get("device") == "cuda":
                kwargs = dict(kwargs)
                kwargs["device"] = device
            return orig(*args, **kwargs)
        return _wrapped

    for n, orig in originals.items():
        setattr(torch_module, n, _redirect(orig))
    # Disable pin_memory
    tensor_type = getattr(torch_module, "Tensor", None)
    orig_pin = getattr(tensor_type, "pin_memory", None)
    if callable(orig_pin):
        tensor_type.pin_memory = lambda self, *a, **kw: self
    try:
        yield
    finally:
        for n, orig in originals.items():
            setattr(torch_module, n, orig)
        if callable(orig_pin):
            tensor_type.pin_memory = orig_pin


# ---------------------------------------------------------------------------
# Image helpers
# ---------------------------------------------------------------------------
def normalize_image(image):
    """Flatten transparency to white, ensure RGB."""
    from PIL import Image
    if image.mode == "RGB":
        return image.copy()
    has_alpha = image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info)
    if not has_alpha:
        return image.convert("RGB")
    rgba = image.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    bg.alpha_composite(rgba)
    return bg.convert("RGB")


# ---------------------------------------------------------------------------
# Core segmentation
# ---------------------------------------------------------------------------
def run_segmentation(
    image,
    prompts: list[dict[str, Any]],
    paths: Sam3Paths,
    device: str = "cpu",
    max_masks_per_prompt: int = 80,
    merge_threshold: float = 0.0,
    include_masks: bool = False,
    mask_dir: Path | None = None,
    mask_prefix: str = "MASK",
    mask_rel_base: Path | None = None,
) -> dict[str, Any]:
    import torch
    from sam3.model_builder import build_sam3_image_model
    from sam3.model.sam3_image_processor import Sam3Processor

    width, height = image.size

    with torch_device_patch(torch, device):
        model = build_sam3_image_model(
            device=device,
            bpe_path=str(paths.bpe),
            checkpoint_path=str(paths.checkpoint),
            load_from_HF=False,
        )
        processor = Sam3Processor(model, device=device)
        inference_state = processor.set_image(image)

        raw_regions: list[dict[str, Any]] = []
        for spec in prompts:
            processor.set_confidence_threshold(spec["confidence_threshold"])
            state = processor.set_text_prompt(prompt=spec["text"], state=inference_state)

            boxes = state["boxes"].detach().cpu().tolist() if "boxes" in state else []
            scores = state["scores"].detach().cpu().tolist() if "scores" in state else []
            masks = _state_masks(state) if include_masks else None

            ranked = sorted(enumerate(zip(boxes, scores)), key=lambda x: float(x[1][1]), reverse=True)
            ranked = ranked[:max_masks_per_prompt]

            for local_idx, (box, score) in ranked:
                x1, y1, x2, y2 = [int(round(float(v))) for v in box[:4]]
                x1, y1 = max(0, x1), max(0, y1)
                x2, y2 = min(width, x2), min(height, y2)
                if x2 <= x1 or y2 <= y1:
                    continue
                region_id = f"{spec['id']}_{len(raw_regions)+1:03d}"
                region = {
                    "id": region_id,
                    "prompt_id": spec["id"],
                    "prompt": spec["text"],
                    "score": float(score),
                    "bbox": [x1, y1, x2, y2],
                    "area_ratio": ((x2-x1)*(y2-y1)) / float(width*height),
                }
                if include_masks and masks is not None and mask_dir is not None and local_idx < len(masks):
                    mask_path = save_region_mask(
                        masks[local_idx],
                        mask_dir,
                        f"{mask_prefix}_{len(raw_regions)+1:03d}.png",
                    )
                    if mask_rel_base is not None:
                        region["mask_path"] = mask_path.relative_to(mask_rel_base).as_posix()
                    else:
                        region["mask_path"] = str(mask_path)
                raw_regions.append(region)

    # Merge overlapping boxes (optional)
    if merge_threshold > 0 and len(raw_regions) > 1:
        raw_regions = _merge_overlapping(raw_regions, merge_threshold, width * height)

    return {
        "image": {"width": width, "height": height, "mode": image.mode},
        "prompts": prompts,
        "regions": raw_regions,
        "device": device,
        "created_at": int(time.time()),
    }


def _state_masks(state: dict[str, Any]) -> Any | None:
    for key in ("masks", "pred_masks", "mask_logits"):
        value = state.get(key)
        if value is not None:
            try:
                return value.detach().cpu().numpy()
            except AttributeError:
                return value
    return None


def save_region_mask(mask: Any, mask_dir: Path, filename: str) -> Path:
    import numpy as np
    from PIL import Image

    array = np.asarray(mask)
    while array.ndim > 2:
        array = array[0] if array.shape[0] == 1 else array.squeeze()
        if array.ndim <= 2:
            break
    if array.dtype != bool:
        array = array > 0
    path = mask_dir / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray((array.astype("uint8") * 255)).save(path)
    return path


def build_icon_crop_elements(regions: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert SAM3 icon regions into expert-response crop element candidates."""
    elements = []
    icon_regions = [r for r in regions if str(r.get("prompt_id")) == "icon"]
    icon_regions = sorted(icon_regions, key=lambda r: (-float(r.get("score", 0.0)), r.get("bbox", [0, 0, 0, 0])))
    for index, region in enumerate(icon_regions, start=1):
        x1, y1, x2, y2 = [int(v) for v in region["bbox"]]
        elements.append(
            {
                "box_id": f"SAM_ICON_{index:03d}",
                "kind": "icon",
                "bbox": [x1, y1, x2 - x1, y2 - y1],
                "asset_strategy": "crop_nobg",
                "source": "sam3",
                "sam3_region_id": region.get("id"),
                "score": region.get("score"),
                "notes": "SAM3 icon detection; keep as cropped image asset, not SVG line art.",
            }
        )
    return {
        "schema": "happyfigure.edit.sam3_icon_crops.v1",
        "elements": elements,
    }


def write_icon_text_risk_artifact(
    out_dir: Path,
    image: Any,
    icon_payload: dict[str, Any],
    *,
    ocr_engine: Any | None = None,
    margin: int = 24,
    text_score: float = 0.5,
) -> Path:
    from .ocr_icon_text import build_icon_text_risks

    path = out_dir / "sam_icon_text_risks.json"
    payload = build_icon_text_risks(
        image,
        icon_payload,
        ocr_engine=ocr_engine,
        margin=margin,
        text_score=text_score,
    )
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _merge_overlapping(regions: list[dict], threshold: float, image_area: int | float | None = None) -> list[dict]:
    """Merge boxes whose overlap ratio >= threshold (same logic as drawai)."""
    working = [dict(r) for r in regions]
    merged = True
    while merged:
        merged = False
        for i, left in enumerate(working):
            if merged:
                break
            for j in range(i+1, len(working)):
                right = working[j]
                ratio = _overlap_ratio(left["bbox"], right["bbox"])
                if ratio < threshold:
                    continue
                la = _bbox_area(left["bbox"])
                ra = _bbox_area(right["bbox"])
                if max(la, ra) / max(1.0, min(la, ra)) > 4.0:
                    continue
                new_bbox = [
                    min(left["bbox"][0], right["bbox"][0]),
                    min(left["bbox"][1], right["bbox"][1]),
                    max(left["bbox"][2], right["bbox"][2]),
                    max(left["bbox"][3], right["bbox"][3]),
                ]
                best = left if left["score"] >= right["score"] else right
                new_r = dict(best)
                new_r["bbox"] = new_bbox
                if image_area:
                    new_r["area_ratio"] = _bbox_area(new_bbox) / float(image_area)
                working = [r for idx, r in enumerate(working) if idx not in {i, j}]
                working.append(new_r)
                merged = True
                break
    return working


def _overlap_ratio(a: list[int], b: list[int]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2-x1) * max(0.0, y2-y1)
    if inter <= 0:
        return 0.0
    return inter / max(1.0, min(_bbox_area(a), _bbox_area(b)))


def _bbox_area(b: list[int]) -> float:
    return max(0.0, b[2]-b[0]) * max(0.0, b[3]-b[1])


# ---------------------------------------------------------------------------
# Overlay rendering
# ---------------------------------------------------------------------------
def draw_overlay(image, regions, output_path: Path):
    from PIL import Image, ImageDraw, ImageFont
    overlay = image.copy()
    draw = ImageDraw.Draw(overlay)
    for idx, region in enumerate(regions):
        x1, y1, x2, y2 = region["bbox"]
        color = OVERLAY_COLORS[idx % len(OVERLAY_COLORS)]
        draw.rectangle([x1, y1, x2, y2], outline=color, width=3)
        label = f"{region['prompt_id']}:{region['score']:.2f}"
        font = _font(max(12, min(28, min(x2-x1, y2-y1)//4)))
        draw.text((x1+4, y1+4), label, fill=color, font=font)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    overlay.save(output_path)


def _font(size: int):
    from PIL import ImageFont
    for p in ("/System/Library/Fonts/Helvetica.ttc",):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="SAM3 icon/element segmentation for happy-figure-edit")
    parser.add_argument("--image", required=True, help="Input figure image path")
    parser.add_argument("--out-dir", required=True, help="Output directory for regions.json + overlay.png")
    parser.add_argument("--config", default=None,
                        help="JSON config path (default: config/sam3_runtime.json, then example config)")
    parser.add_argument("--sam3-runtime-root", default=None,
                        help="drawai runtime root containing source/ + models/ (overrides config/env)")
    parser.add_argument("--python", default=None,
                        help="python executable for the configured runtime; recorded for operator visibility")
    parser.add_argument("--device", default=None, help="torch device: cpu, cuda, auto (overrides config/env)")
    parser.add_argument("--max-masks", type=int, default=None, help="Max masks per prompt")
    parser.add_argument("--merge-threshold", type=float, default=None,
                        help="Overlap merge threshold (0 = no merge)")
    parser.add_argument("--prompts", default=None,
                        help="Comma-separated prompt texts (default: icon,picture,arrow,border,content_box,grid)")
    parser.add_argument("--skip-ocr-label-check", action="store_true",
                        help="Skip local RapidOCR text-boundary probe around SAM3 icon boxes")
    parser.add_argument("--ocr-margin", type=int, default=24,
                        help="Pixels to expand around each SAM3 icon bbox for local OCR text probing")
    parser.add_argument("--ocr-text-score", type=float, default=0.5,
                        help="Minimum RapidOCR text score for SAM3 icon text-risk probing")
    args = parser.parse_args()

    config = resolve_run_config(args)

    # Resolve device
    device = config.device
    if device == "auto":
        import torch
        device = "cuda" if torch.cuda.is_available() else "cpu"

    paths = Sam3Paths(runtime_root=config.runtime_root)
    paths.validate()

    # Make sam3 source importable
    source_parent = str(paths.source_dir.parent)
    if paths.source_dir.exists() and source_parent not in sys.path:
        sys.path.insert(0, source_parent)

    # Install CPU fallbacks before importing sam3
    install_edt_fallback()
    patch_vitdet_addmm()

    # Load image
    from PIL import Image
    image_path = Path(args.image).expanduser().resolve()
    if not image_path.exists():
        print(f"Error: image not found: {image_path}", file=sys.stderr)
        sys.exit(1)
    image = normalize_image(Image.open(image_path))
    print(f"[sam_segment] image: {image_path.name}  size={image.size}  mode={image.mode}")

    prompts = config.prompts
    print(f"[sam_segment] runtime: {paths.runtime_root}")
    if config.python:
        print(f"[sam_segment] configured python: {config.python}")
    print(f"[sam_segment] prompts: {[p['text'] for p in prompts]}")
    print(f"[sam_segment] device={device}  building model...")

    # Run
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    result = run_segmentation(image, prompts, paths, device=device,
                              max_masks_per_prompt=config.max_masks,
                              merge_threshold=config.merge_threshold)
    elapsed = time.monotonic() - t0

    # Write outputs
    regions_json = out_dir / "sam_regions.json"
    icon_crops_json = out_dir / "sam_icon_crops.json"
    overlay_png = out_dir / "sam_overlay.png"
    regions_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    icon_payload = build_icon_crop_elements(result["regions"])
    icon_crops_json.write_text(json.dumps(icon_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    icon_text_risks_json = None
    if not args.skip_ocr_label_check:
        icon_text_risks_json = write_icon_text_risk_artifact(
            out_dir,
            image,
            icon_payload,
            margin=args.ocr_margin,
            text_score=args.ocr_text_score,
        )
    draw_overlay(image, result["regions"], overlay_png)

    # Summary
    by_prompt = {}
    for r in result["regions"]:
        by_prompt.setdefault(r["prompt_id"], 0)
        by_prompt[r["prompt_id"]] += 1
    print(f"[sam_segment] done in {elapsed:.1f}s  total_regions={len(result['regions'])}")
    for pid, count in sorted(by_prompt.items()):
        print(f"  {pid}: {count}")
    print(f"[sam_segment] regions: {regions_json}")
    print(f"[sam_segment] icon crops: {icon_crops_json}")
    if icon_text_risks_json is not None:
        print(f"[sam_segment] icon text risks: {icon_text_risks_json}")
    print(f"[sam_segment] overlay: {overlay_png}")


if __name__ == "__main__":
    main()
