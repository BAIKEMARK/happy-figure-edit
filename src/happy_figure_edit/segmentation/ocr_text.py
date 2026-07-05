#!/usr/bin/env python3
"""Full-image OCR text candidate layer for Happy Figure Edit."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from .ocr_icon_text import (
    classify_text_bbox,
    create_rapidocr_engine,
    crop_to_array,
    quad_to_xyxy,
    valid_xywh,
)


TEXT_SPANS_SCHEMA = "happyfigure.edit.ocr_text_spans.v1"


def detect_text_spans(
    image_path: Path,
    run_dir: Path,
    *,
    text_score: float = 0.5,
    write_overlay: bool = True,
    ocr_engine: Any | None = None,
) -> tuple[Path, Path | None, dict[str, Any]]:
    image_path = Path(image_path).expanduser().resolve(strict=True)
    run_dir = Path(run_dir).expanduser().resolve()
    ocr_dir = run_dir / "ocr"
    ocr_dir.mkdir(parents=True, exist_ok=True)
    if ocr_engine is None:
        ocr_engine = create_rapidocr_engine()

    with Image.open(image_path) as image:
        rgb = image.convert("RGB")
        output = ocr_engine(crop_to_array(rgb), text_score=text_score)
        regions = normalize_full_image_ocr_output(output, min_score=text_score)
        icon_boxes = read_sam3_icon_boxes(run_dir)
        spans = [
            build_text_span(index, region, rgb, icon_boxes)
            for index, region in enumerate(regions, start=1)
        ]
        payload = {
            "schema": TEXT_SPANS_SCHEMA,
            "source": "rapidocr_full_image",
            "policy": {
                "text_score_min": text_score,
                "purpose": "OCR evidence layer only; does not automatically modify SVG or element analysis.",
                "axis_tick_handling": "tiny numeric spans are suppressed from label review; no axis structure detection.",
            },
            "image": {
                "path": str(image_path),
                "width": rgb.width,
                "height": rgb.height,
            },
            "spans": spans,
        }
        text_path = ocr_dir / "text_spans.json"
        text_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        overlay_path = ocr_dir / "text_overlay.png" if write_overlay else None
        if overlay_path is not None:
            write_text_overlay(rgb, spans, overlay_path)
    return text_path, overlay_path, payload


def normalize_full_image_ocr_output(output: Any, *, min_score: float) -> list[dict[str, Any]]:
    boxes = getattr(output, "boxes", None)
    if boxes is None:
        return []
    txts = getattr(output, "txts", None) or []
    scores = getattr(output, "scores", None) or []
    regions = []
    for index, box in enumerate(boxes):
        score = float(scores[index]) if index < len(scores) and scores[index] is not None else 0.0
        if score < min_score:
            continue
        polygon = normalize_polygon(box)
        bbox_xyxy = quad_to_xyxy(polygon, (0, 0))
        text = str(txts[index]) if index < len(txts) and txts[index] is not None else ""
        regions.append(
            {
                "text": text,
                "score": score,
                "bbox_xyxy": bbox_xyxy,
                "polygon": polygon,
            }
        )
    return regions


def normalize_polygon(box: Any) -> list[list[int]]:
    points = box.tolist() if hasattr(box, "tolist") else box
    return [[int(round(float(point[0]))), int(round(float(point[1])))] for point in points]


def build_text_span(
    index: int,
    region: dict[str, Any],
    image: Image.Image,
    icon_boxes: list[dict[str, Any]],
) -> dict[str, Any]:
    bbox_xyxy = [int(value) for value in region["bbox_xyxy"]]
    bbox = xyxy_to_xywh(bbox_xyxy)
    role_hint = "primary_text_candidate"
    suppress = False
    icon_classification = classify_against_icon_boxes(region, icon_boxes)
    if icon_classification is not None:
        placement = icon_classification.get("placement")
        if placement == "inside_icon":
            role_hint = "inside_icon_or_logo"
            suppress = True
        elif placement == "crosses_icon_boundary":
            role_hint = "icon_boundary_text_conflict"
    if role_hint == "primary_text_candidate" and is_tiny_numeric_candidate(str(region.get("text", "")), bbox):
        role_hint = "tiny_numeric_candidate"
        suppress = True
    span: dict[str, Any] = {
        "text_id": f"TXT_{index:03d}",
        "text": str(region.get("text", "")),
        "bbox": bbox,
        "polygon": region["polygon"],
        "score": round(float(region.get("score", 0.0)), 4),
        "estimated_font_size_px": estimate_font_size_px(bbox),
        "estimated_color": estimate_text_color(image, bbox),
        "estimated_weight": "regular",
        "role_hint": role_hint,
        "suppress_from_label_review": suppress,
    }
    if icon_classification is not None:
        span["icon_classification"] = icon_classification
    return span


def classify_against_icon_boxes(region: dict[str, Any], icon_boxes: list[dict[str, Any]]) -> dict[str, Any] | None:
    first_boundary: dict[str, Any] | None = None
    for icon in icon_boxes:
        bbox = icon.get("bbox")
        if not valid_xywh(bbox):
            continue
        placement = classify_text_bbox(region["bbox_xyxy"], bbox, text=str(region.get("text", "")))
        if placement == "inside_icon":
            return {"box_id": icon.get("box_id"), "placement": placement}
        if placement == "crosses_icon_boundary" and first_boundary is None:
            first_boundary = {"box_id": icon.get("box_id"), "placement": placement}
    return first_boundary


def read_sam3_icon_boxes(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "sam3" / "sam_icon_crops.json"
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema") != "happyfigure.edit.sam3_icon_crops.v1":
        raise ValueError(f"Unexpected SAM3 icon crops schema: {payload.get('schema')!r}")
    elements = payload.get("elements")
    if not isinstance(elements, list):
        raise ValueError("sam_icon_crops.json elements must be a list")
    return [element for element in elements if isinstance(element, dict)]


def xyxy_to_xywh(bbox: list[int]) -> list[int]:
    x1, y1, x2, y2 = bbox
    return [x1, y1, max(0, x2 - x1), max(0, y2 - y1)]


def estimate_font_size_px(bbox: list[int]) -> int:
    return max(1, int(round(bbox[3] * 0.8)))


def estimate_text_color(image: Image.Image, bbox: list[int]) -> str:
    x, y, w, h = clamp_xywh(bbox, image.size)
    if w <= 0 or h <= 0:
        return "#111111"
    crop = image.crop((x, y, x + w, y + h)).convert("RGB")
    pixels = list(crop.getdata())
    ink = [pixel for pixel in pixels if sum(pixel) / 3 < 245]
    if not ink:
        return "#111111"
    ordered = sorted(ink, key=lambda pixel: sum(pixel))
    sample = ordered[: max(1, min(len(ordered), 64))]
    channels = [int(round(sum(pixel[channel] for pixel in sample) / len(sample))) for channel in range(3)]
    return "#{:02x}{:02x}{:02x}".format(*channels)


def clamp_xywh(bbox: list[int], image_size: tuple[int, int]) -> list[int]:
    x, y, w, h = bbox
    width, height = image_size
    x1 = max(0, min(width, x))
    y1 = max(0, min(height, y))
    x2 = max(x1, min(width, x + w))
    y2 = max(y1, min(height, y + h))
    return [x1, y1, x2 - x1, y2 - y1]


def is_tiny_numeric_candidate(text: str, bbox: list[int]) -> bool:
    compact = text.strip().replace(",", "")
    if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:%|[kKmM])?", compact):
        return False
    _, _, w, h = bbox
    return len(compact) <= 5 and w * h <= 900 and max(w, h) <= 40


def write_text_overlay(image: Image.Image, spans: list[dict[str, Any]], path: Path) -> None:
    canvas = image.convert("RGBA")
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    line_width = max(2, min(canvas.size) // 500)
    for span in spans:
        bbox = span.get("bbox")
        if not valid_xywh(bbox):
            continue
        x, y, w, h = bbox
        color = overlay_color(str(span.get("role_hint") or ""))
        draw.rectangle([x, y, x + w, y + h], outline=color, width=line_width, fill=color[:3] + (24,))
        draw.text((x + 2, max(0, y - 12)), str(span.get("text_id") or ""), fill=color)
    Image.alpha_composite(canvas, layer).save(path)


def overlay_color(role_hint: str) -> tuple[int, int, int, int]:
    if role_hint == "inside_icon_or_logo":
        return (107, 114, 128, 230)
    if role_hint == "icon_boundary_text_conflict":
        return (239, 68, 68, 235)
    if role_hint == "tiny_numeric_candidate":
        return (148, 163, 184, 220)
    return (37, 99, 235, 235)
