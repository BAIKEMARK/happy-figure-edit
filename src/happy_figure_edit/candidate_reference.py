from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


LEGACY_OVERLAYS = [
    "sam3/sam_overlay.png",
    "ocr/text_overlay.png",
    "arrows/arrow_overlay.png",
    "arrows/clean_mask_overlay.png",
]


def write_candidate_reference(image_path: Path, run_dir: Path) -> Path:
    image_path = Path(image_path).expanduser().resolve(strict=True)
    run_dir = Path(run_dir).expanduser().resolve()
    output_path = run_dir / "candidate_reference.png"

    with Image.open(image_path) as opened:
        canvas = opened.convert("RGBA")

    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    font = reference_font(canvas.size)
    line_width = max(2, min(canvas.size) // 420)

    counts = {"icons": 0, "arrows": 0, "texts": 0}
    counts["icons"] = draw_icon_candidates(draw, run_dir, font, line_width)
    counts["arrows"] = draw_arrow_candidates(draw, run_dir, font, line_width)
    counts["texts"] = draw_text_candidates(draw, run_dir, font, line_width)

    legend = f"candidate reference | I icons {counts['icons']} | A arrows {counts['arrows']}"
    if counts["texts"]:
        legend += f" | T text-risk {counts['texts']}"
    draw_label(draw, (12, 12), legend, font, fill=(17, 24, 39, 235))
    Image.alpha_composite(canvas, layer).save(output_path)
    remove_legacy_overlays(run_dir)
    return output_path


def draw_icon_candidates(
    draw: ImageDraw.ImageDraw,
    run_dir: Path,
    font: ImageFont.ImageFont,
    line_width: int,
) -> int:
    payload = read_json_if_exists(run_dir / "candidates.json")
    elements = payload.get("sam_icons", []) if isinstance(payload.get("sam_icons"), list) else []
    if not elements:
        payload = read_json_if_exists(run_dir / "sam3" / "sam_icon_crops.json")
        elements = payload.get("elements", []) if isinstance(payload.get("elements"), list) else []
    count = 0
    for row in elements:
        if not isinstance(row, dict):
            continue
        bbox = normalize_xywh(row.get("bbox"))
        if bbox is None:
            continue
        count += 1
        label = compact_label(str(row.get("box_id") or ""), "I", count)
        draw_box(draw, bbox, (37, 99, 235), line_width, fill_alpha=26)
        draw_label(draw, label_position(bbox), label, font, fill=(37, 99, 235, 235))
    return count


def draw_arrow_candidates(
    draw: ImageDraw.ImageDraw,
    run_dir: Path,
    font: ImageFont.ImageFont,
    line_width: int,
) -> int:
    payload = read_json_if_exists(run_dir / "candidates.json")
    candidates = payload.get("arrow_candidates", []) if isinstance(payload.get("arrow_candidates"), list) else []
    if not candidates:
        payload = read_json_if_exists(run_dir / "arrows" / "arrow_candidates.json")
        candidates = payload.get("candidates", []) if isinstance(payload.get("candidates"), list) else []
    count = 0
    for row in candidates:
        if not isinstance(row, dict):
            continue
        bbox = normalize_xywh(row.get("bbox"))
        if bbox is None:
            continue
        count += 1
        label = compact_label(str(row.get("arrow_id") or ""), "A", count)
        mask_path = candidate_mask_path(run_dir, row)
        if mask_path is not None:
            draw_mask(draw, mask_path, (245, 158, 11), alpha=72)
        draw_box(draw, bbox, (245, 158, 11), line_width, fill_alpha=0)
        draw_label(draw, label_position(bbox), label, font, fill=(217, 119, 6, 235))
    return count


def draw_text_candidates(
    draw: ImageDraw.ImageDraw,
    run_dir: Path,
    font: ImageFont.ImageFont,
    line_width: int,
) -> int:
    payload = read_json_if_exists(run_dir / "candidates.json")
    spans = payload.get("ocr_text_spans", []) if isinstance(payload.get("ocr_text_spans"), list) else []
    if not spans:
        payload = read_json_if_exists(run_dir / "ocr" / "text_spans.json")
        spans = payload.get("spans", []) if isinstance(payload.get("spans"), list) else []
    count = 0
    for row in spans:
        if not isinstance(row, dict):
            continue
        if row.get("role_hint") != "icon_boundary_text_conflict":
            continue
        bbox = normalize_xywh(row.get("bbox"))
        if bbox is None:
            continue
        count += 1
        label = compact_label(str(row.get("text_id") or ""), "T", count)
        color = (220, 38, 38)
        draw_box(draw, bbox, color, max(1, line_width - 1), fill_alpha=12)
        draw_label(draw, label_position(bbox), label, font, fill=color + (235,))
    return count


def draw_box(
    draw: ImageDraw.ImageDraw,
    bbox: list[int],
    color: tuple[int, int, int],
    width: int,
    *,
    fill_alpha: int,
) -> None:
    x, y, w, h = bbox
    xy = [x, y, x + w, y + h]
    draw.rectangle(xy, outline=color + (235,), width=width, fill=color + (fill_alpha,))


def draw_mask(draw: ImageDraw.ImageDraw, mask_path: Path, color: tuple[int, int, int], *, alpha: int) -> None:
    with Image.open(mask_path) as opened:
        mask = opened.convert("L")
    draw.bitmap((0, 0), mask, fill=color + (alpha,))


def draw_label(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    label: str,
    font: ImageFont.ImageFont,
    *,
    fill: tuple[int, int, int, int],
) -> None:
    x, y = xy
    box = draw.textbbox((x, y), label, font=font)
    pad_x = 4
    pad_y = 2
    bg = [box[0] - pad_x, box[1] - pad_y, box[2] + pad_x, box[3] + pad_y]
    draw.rectangle(bg, fill=fill[:3] + (210,))
    draw.text((x, y), label, fill=(255, 255, 255, 255), font=font)


def label_position(bbox: list[int]) -> tuple[int, int]:
    x, y, _w, _h = bbox
    return max(0, x + 3), max(0, y - 20 if y >= 20 else y + 3)


def compact_label(source_id: str, prefix: str, fallback_index: int) -> str:
    digits = "".join(ch for ch in source_id if ch.isdigit())
    if digits:
        return f"{prefix}{int(digits):03d}"
    return f"{prefix}{fallback_index:03d}"


def candidate_mask_path(run_dir: Path, candidate: dict[str, Any]) -> Path | None:
    for key in ["clean_mask_path", "mask_path"]:
        value = candidate.get(key)
        if isinstance(value, str) and value:
            path = Path(value)
            if not path.is_absolute():
                path = run_dir / path
            if path.is_file():
                return path
    return None


def normalize_xywh(value: Any) -> list[int] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        x, y, w, h = [int(round(float(item))) for item in value]
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return [x, y, w, h]


def reference_font(size: tuple[int, int]) -> ImageFont.ImageFont:
    font_size = max(12, min(24, round(max(size) / 110)))
    try:
        return ImageFont.truetype("Arial.ttf", font_size)
    except OSError:
        return ImageFont.load_default()


def read_json_if_exists(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def remove_legacy_overlays(run_dir: Path) -> None:
    for rel_path in LEGACY_OVERLAYS:
        path = run_dir / rel_path
        if path.is_file():
            path.unlink()
