#!/usr/bin/env python3
"""Local OCR text-boundary probe for SAM3 icon candidates."""
from __future__ import annotations

from typing import Any

MIN_BOUNDARY_OVERLAP_RATIO = 0.30
MIN_BOUNDARY_OVERLAP_DEPTH_PX = 8


def build_icon_text_risks(
    image: Any,
    icon_payload: dict[str, Any],
    *,
    ocr_engine: Any | None = None,
    margin: int = 24,
    text_score: float = 0.5,
) -> dict[str, Any]:
    """Classify OCR text near SAM3 icon boxes without changing the boxes."""
    elements = icon_payload.get("elements")
    if not isinstance(elements, list):
        raise ValueError("sam_icon_crops payload must contain an elements list")
    if ocr_engine is None:
        ocr_engine = create_rapidocr_engine()

    output_elements = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        bbox = element.get("bbox")
        if not valid_xywh(bbox):
            continue
        box_id = str(element.get("box_id") or "")
        probe_bbox = expand_xywh([int(v) for v in bbox], image.size, margin)
        crop = image.crop(xywh_to_xyxy(probe_bbox))
        crop_output = ocr_engine(crop_to_array(crop), text_score=text_score)
        text_regions = normalize_ocr_output(crop_output, offset=(probe_bbox[0], probe_bbox[1]), min_score=text_score)

        risks: list[str] = []
        classified_regions = []
        for region in text_regions:
            placement = classify_text_bbox(region["bbox"], [int(v) for v in bbox], text=region.get("text", ""))
            classified = dict(region)
            classified["placement"] = placement
            classified_regions.append(classified)
            if placement == "crosses_icon_boundary":
                add_unique(risks, "text_crosses_icon_boundary")

        output_elements.append(
            {
                "box_id": box_id,
                "sam3_region_id": element.get("sam3_region_id"),
                "bbox": bbox,
                "score": element.get("score"),
                "needs_review": bool(risks),
                "risks": risks,
                "text_regions": classified_regions,
            }
        )

    return {
        "schema": "happyfigure.edit.sam3_icon_text_risks.v1",
        "source": "rapidocr_local_probe",
        "policy": {
            "margin_px": margin,
            "text_score_min": text_score,
            "bbox_mutation": "forbidden",
            "purpose": "flag nearby external text only; keep SAM3 icon boxes as source of truth",
        },
        "elements": output_elements,
    }


def create_rapidocr_engine() -> Any:
    try:
        from rapidocr import RapidOCR
    except ImportError as exc:
        raise RuntimeError(
            "RapidOCR is required for SAM3 icon text probing. Install requirements.txt in the current .venv."
        ) from exc
    return RapidOCR(params={"Global.log_level": "error"})


def crop_to_array(image: Any) -> Any:
    import numpy as np

    return np.array(image.convert("RGB"))


def normalize_ocr_output(output: Any, *, offset: tuple[int, int], min_score: float) -> list[dict[str, Any]]:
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
        bbox = quad_to_xyxy(box, offset)
        text = str(txts[index]) if index < len(txts) and txts[index] is not None else ""
        regions.append({"text": text, "score": score, "bbox": bbox})
    return regions


def classify_text_bbox(text_xyxy: list[int], icon_xywh: list[int], *, text: str = "") -> str:
    icon_xyxy = xywh_to_xyxy(icon_xywh)
    text_area = area_xyxy(text_xyxy)
    if text_area <= 0:
        return "outside_nearby"
    overlap = intersect_area(text_xyxy, icon_xyxy)
    overlap_ratio = overlap / text_area
    if overlap_ratio >= 0.85:
        return "inside_icon"
    if is_single_character_ocr(text):
        return "glyph_like_single_character"
    if overlap_ratio >= MIN_BOUNDARY_OVERLAP_RATIO and overlap_depth(text_xyxy, icon_xyxy) >= MIN_BOUNDARY_OVERLAP_DEPTH_PX:
        return "crosses_icon_boundary"
    return "outside_nearby"


def quad_to_xyxy(box: Any, offset: tuple[int, int]) -> list[int]:
    points = box.tolist() if hasattr(box, "tolist") else box
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    ox, oy = offset
    return [
        int(round(min(xs) + ox)),
        int(round(min(ys) + oy)),
        int(round(max(xs) + ox)),
        int(round(max(ys) + oy)),
    ]


def expand_xywh(bbox: list[int], image_size: tuple[int, int], margin: int) -> list[int]:
    x, y, w, h = bbox
    width, height = image_size
    x1 = max(0, x - margin)
    y1 = max(0, y - margin)
    x2 = min(width, x + w + margin)
    y2 = min(height, y + h + margin)
    return [x1, y1, x2 - x1, y2 - y1]


def xywh_to_xyxy(bbox: list[int]) -> tuple[int, int, int, int]:
    x, y, w, h = bbox
    return (x, y, x + w, y + h)


def valid_xywh(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(isinstance(v, int) for v in value)
        and value[2] > 0
        and value[3] > 0
    )


def area_xyxy(bbox: list[int] | tuple[int, int, int, int]) -> int:
    return max(0, int(bbox[2]) - int(bbox[0])) * max(0, int(bbox[3]) - int(bbox[1]))


def intersect_area(a: list[int], b: tuple[int, int, int, int]) -> int:
    x1 = max(int(a[0]), int(b[0]))
    y1 = max(int(a[1]), int(b[1]))
    x2 = min(int(a[2]), int(b[2]))
    y2 = min(int(a[3]), int(b[3]))
    return max(0, x2 - x1) * max(0, y2 - y1)


def overlap_depth(a: list[int], b: tuple[int, int, int, int]) -> int:
    x_overlap = max(0, min(int(a[2]), int(b[2])) - max(int(a[0]), int(b[0])))
    y_overlap = max(0, min(int(a[3]), int(b[3])) - max(int(a[1]), int(b[1])))
    return min(x_overlap, y_overlap)


def is_single_character_ocr(text: str) -> bool:
    compact = "".join(str(text).split())
    return len(compact) == 1


def add_unique(values: list[str], value: str) -> None:
    if value not in values:
        values.append(value)
