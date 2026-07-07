"""Image asset extraction and crop_nobg repair for Happy Figure Edit skill runs."""

from __future__ import annotations

import json
import os
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from PIL import Image, ImageChops, ImageDraw, ImageStat


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RMBG_MODEL_PATH = PROJECT_ROOT / ".local" / "drawai_runtime" / "models" / "rmbg" / "model.onnx"
FALLBACK_RMBG_MODEL_PATHS = [
    Path.cwd() / ".local" / "drawai_runtime" / "models" / "rmbg" / "model.onnx",
    PROJECT_ROOT / "models" / "rmbg" / "model.onnx",
    PROJECT_ROOT / ".local" / "rmbg" / "model.onnx",
]
TEXT_CLEANUP_SCHEMA = "happyfigure.edit.text_cleanup_report.v1"
TEXT_CLEANUP_LENGTH_SHRINK_RATIO = 0.08
TEXT_CLEANUP_HEIGHT_SHRINK_RATIO = 0.10


def materialize_element_assets(out_dir: Path, analysis: dict[str, Any]) -> Path | None:
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        return None
    evidence = read_json(out_dir / "evidence.json")
    source = evidence_source_path(out_dir, evidence)
    assets_dir = out_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    generated: dict[str, Any] = {}
    text_spans = read_text_cleanup_spans(out_dir)
    arrow_candidates = read_arrow_candidates(out_dir)
    text_cleanup_report: list[dict[str, Any]] = []
    needs_background_removal = any(
        isinstance(element, dict) and element.get("asset_strategy") == "crop_nobg" for element in elements
    )
    use_rmbg = needs_background_removal and rmbg_background_removal_enabled()
    rmbg = RMBG2OnnxBackgroundRemover() if use_rmbg else None

    with Image.open(source) as original:
        width, height = original.size
        for element in elements:
            if not isinstance(element, dict):
                continue
            strategy = element.get("asset_strategy")
            if strategy not in {"crop", "crop_nobg"}:
                continue
            box_id = str(element.get("box_id") or "").strip()
            bbox = element.get("bbox")
            if not box_id or not isinstance(bbox, list) or len(bbox) != 4:
                continue
            x, y, w, h = [int(value) for value in bbox]
            padding = crop_padding(element)
            left = max(0, x - padding)
            top = max(0, y - padding)
            right = min(width, x + w + padding)
            bottom = min(height, y + h + padding)
            if right <= left or bottom <= top:
                continue
            crop_bbox = [left, top, right - left, bottom - top]
            source_crop = original.crop((left, top, right, bottom)).convert("RGBA")
            cropped = source_crop
            arrow_mask = arrow_mask_for_element(out_dir, element, arrow_candidates)
            if strategy == "crop_nobg":
                if arrow_mask is not None:
                    cropped = apply_arrow_mask_alpha(source_crop, arrow_mask, (left, top, right, bottom), original.size)
                else:
                    cropped = rmbg.remove_background(cropped) if rmbg is not None else remove_background_lightweight(cropped)
            cleanup_items = text_cleanup_items_for_element(str(box_id), crop_bbox, text_spans, cropped.size)
            if cleanup_items:
                cropped, cleanup_records = apply_text_cleanup_fill(
                    cropped,
                    source_crop,
                    cleanup_items,
                    box_id=str(box_id),
                )
                text_cleanup_report.extend(cleanup_records)
            filename = f"{safe_box_asset_stem(box_id)}.png"
            asset_path = assets_dir / filename
            cropped.save(asset_path)
            asset_record = {
                "path": rel(out_dir, asset_path),
                "strategy": strategy,
                "bbox": bbox,
                "crop_bbox": crop_bbox,
            }
            if strategy == "crop_nobg":
                asset_record["background_removal"] = (
                    {"method": "sam_arrow_mask_alpha", "mask_path": rel(out_dir, arrow_mask)}
                    if arrow_mask is not None
                    else rmbg.metadata() if rmbg is not None else lightweight_background_removal_metadata()
                )
            if cleanup_items:
                asset_record["text_cleanup"] = {
                    "method": "fill_median_bbox",
                    "applied_count": len(cleanup_items),
                    "text_ids": [item["text_id"] for item in cleanup_items],
                }
            generated[box_id] = asset_record

    if not generated:
        return None
    if text_cleanup_report:
        write_json(
            out_dir / "text_cleanup_report.json",
            {
                "schema": TEXT_CLEANUP_SCHEMA,
                "policy": {
                    "method": "fill_median_bbox",
                    "length_shrink_ratio": TEXT_CLEANUP_LENGTH_SHRINK_RATIO,
                    "height_shrink_ratio": TEXT_CLEANUP_HEIGHT_SHRINK_RATIO,
                    "scope": "only OCR spans marked icon_boundary_text_conflict",
                },
                "applied": text_cleanup_report,
            },
        )
    manifest_path = out_dir / "generated_assets.json"
    write_json(
        manifest_path,
        {
            "schema": "happyfigure.edit.generated_assets.v1",
            "assets": generated,
        },
    )
    return manifest_path


def read_arrow_candidates(out_dir: Path) -> dict[str, dict[str, Any]]:
    path = out_dir / "arrows" / "arrow_candidates.json"
    if not path.is_file():
        return {}
    payload = read_json(path)
    if payload.get("schema") != "happyfigure.edit.arrow_candidates.v1":
        return {}
    rows = payload.get("candidates")
    if not isinstance(rows, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        arrow_id = row.get("arrow_id")
        if isinstance(arrow_id, str) and arrow_id:
            result[arrow_id] = row
    return result


def arrow_mask_for_element(
    out_dir: Path,
    element: dict[str, Any],
    arrow_candidates: dict[str, dict[str, Any]],
) -> Path | None:
    if str(element.get("kind") or "").lower() not in {"arrow", "line", "connector"}:
        return None
    source_ids = element.get("source_candidate_ids")
    if not isinstance(source_ids, list) or len(source_ids) != 1:
        return None
    source_id = source_ids[0]
    if not isinstance(source_id, str) or not source_id.startswith("ARR_"):
        return None
    candidate = arrow_candidates.get(source_id)
    if not candidate:
        return None
    for key in ("clean_mask_path", "mask_path"):
        rel_path = candidate.get(key)
        if isinstance(rel_path, str):
            path = out_dir / rel_path
            if path.is_file():
                return path
    return None


def apply_arrow_mask_alpha(
    source_crop: Image.Image,
    mask_path: Path,
    crop_box: tuple[int, int, int, int],
    image_size: tuple[int, int],
) -> Image.Image:
    with Image.open(mask_path) as opened:
        mask = opened.convert("L")
    if mask.size != image_size:
        mask = mask.resize(image_size)
    left, top, right, bottom = crop_box
    alpha = arrow_foreground_alpha(source_crop, mask.crop((left, top, right, bottom)))
    crop = source_crop.copy()
    crop.putalpha(alpha)
    return crop


def arrow_foreground_alpha(source_crop: Image.Image, mask_crop: Image.Image) -> Image.Image:
    import cv2
    import numpy as np

    rgb = np.asarray(source_crop.convert("RGB"), dtype=np.uint8)
    mask = np.asarray(mask_crop.convert("L"), dtype=np.uint8) > 0
    if not mask.any():
        return Image.new("L", source_crop.size, 0)

    rgb_i = rgb.astype(np.int16)
    luma = (0.299 * rgb_i[:, :, 0] + 0.587 * rgb_i[:, :, 1] + 0.114 * rgb_i[:, :, 2])
    chroma = rgb_i.max(axis=2) - rgb_i.min(axis=2)
    dark_foreground = luma < 135
    gray_foreground = (luma < 225) & (chroma < 55)
    foreground = mask & (dark_foreground | gray_foreground)
    foreground = repair_arrow_alpha_inside_mask(foreground, mask)

    binary = foreground.astype(np.uint8)
    labels, components, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
    cleaned = np.zeros_like(binary)
    for label in range(1, labels):
        area = int(stats[label, cv2.CC_STAT_AREA])
        width = int(stats[label, cv2.CC_STAT_WIDTH])
        height = int(stats[label, cv2.CC_STAT_HEIGHT])
        if area >= 8 and (width >= 8 or height >= 8 or area >= 20):
            cleaned[components == label] = 255
    return Image.fromarray(cleaned, mode="L")


def repair_arrow_alpha_inside_mask(foreground: Any, mask: Any) -> Any:
    import cv2
    import numpy as np

    binary = np.asarray(foreground, dtype=np.uint8)
    mask_binary = np.asarray(mask, dtype=bool)
    if not binary.any():
        return foreground
    kernel = np.ones((3, 3), dtype=np.uint8)
    repaired = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel, iterations=1).astype(bool)
    return repaired & mask_binary


def read_text_cleanup_spans(out_dir: Path) -> list[dict[str, Any]]:
    path = out_dir / "ocr" / "text_spans.json"
    if not path.is_file():
        return []
    payload = read_json(path)
    if payload.get("schema") != "happyfigure.edit.ocr_text_spans.v1":
        return []
    spans = payload.get("spans")
    if not isinstance(spans, list):
        return []
    return [
        span
        for span in spans
        if isinstance(span, dict) and span.get("role_hint") == "icon_boundary_text_conflict"
    ]


def text_cleanup_items_for_element(
    box_id: str,
    crop_bbox: list[int],
    spans: list[dict[str, Any]],
    crop_size: tuple[int, int],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for span in spans:
        if not span_matches_box(span, box_id):
            continue
        text_bbox = span.get("bbox")
        if not valid_xywh_values(text_bbox):
            continue
        local_rect = local_intersection_rect([int(value) for value in text_bbox], crop_bbox)
        if local_rect is None:
            continue
        cleanup_rect = shrink_boundary_text_rect(
            local_rect,
            crop_size,
            length_ratio=TEXT_CLEANUP_LENGTH_SHRINK_RATIO,
            height_ratio=TEXT_CLEANUP_HEIGHT_SHRINK_RATIO,
        )
        if cleanup_rect is None:
            continue
        items.append(
            {
                "text_id": str(span.get("text_id") or ""),
                "text": str(span.get("text") or ""),
                "ocr_bbox": text_bbox,
                "local_rect": local_rect,
                "cleanup_rect": cleanup_rect,
            }
        )
    return items


def span_matches_box(span: dict[str, Any], box_id: str) -> bool:
    classification = span.get("icon_classification")
    if isinstance(classification, dict):
        return classification.get("box_id") == box_id and classification.get("placement") == "crosses_icon_boundary"
    return False


def local_intersection_rect(text_bbox: list[int], crop_bbox: list[int]) -> list[int] | None:
    tx, ty, tw, th = text_bbox
    cx, cy, cw, ch = crop_bbox
    left = max(tx, cx)
    top = max(ty, cy)
    right = min(tx + tw, cx + cw)
    bottom = min(ty + th, cy + ch)
    if right <= left or bottom <= top:
        return None
    return [left - cx, top - cy, right - cx, bottom - cy]


def shrink_boundary_text_rect(
    rect: list[int],
    crop_size: tuple[int, int],
    *,
    length_ratio: float,
    height_ratio: float,
) -> list[int] | None:
    x0, y0, x1, y1 = rect
    width, height = crop_size
    margin = max(2, round(min(width, height) * 0.02))
    touch_left = x0 <= margin
    touch_top = y0 <= margin
    touch_right = x1 >= width - margin
    touch_bottom = y1 >= height - margin
    rect_width = max(1, x1 - x0)
    rect_height = max(1, y1 - y0)
    length_x = max(1, round(rect_width * length_ratio))
    length_y = max(1, round(rect_height * length_ratio))
    height_x = max(1, round(rect_width * height_ratio))
    height_y = max(1, round(rect_height * height_ratio))
    nx0, ny0, nx1, ny1 = x0, y0, x1, y1

    horizontal_boundary = touch_left or touch_right
    vertical_boundary = touch_top or touch_bottom
    if horizontal_boundary and not vertical_boundary:
        if not touch_left:
            nx0 += length_x
        if not touch_right:
            nx1 -= length_x
        if not touch_top:
            ny0 += height_y
        if not touch_bottom:
            ny1 -= height_y
    elif vertical_boundary and not horizontal_boundary:
        if not touch_top:
            ny0 += length_y
        if not touch_bottom:
            ny1 -= length_y
        if not touch_left:
            nx0 += height_x
        if not touch_right:
            nx1 -= height_x
    else:
        if not touch_left:
            nx0 += length_x
        if not touch_right:
            nx1 -= length_x
        if not touch_top:
            ny0 += height_y
        if not touch_bottom:
            ny1 -= height_y

    if nx1 <= nx0 or ny1 <= ny0:
        return None
    return [nx0, ny0, nx1, ny1]


def apply_text_cleanup_fill(
    image: Image.Image,
    reference: Image.Image,
    cleanup_items: list[dict[str, Any]],
    *,
    box_id: str,
) -> tuple[Image.Image, list[dict[str, Any]]]:
    cleaned = image.convert("RGBA")
    reference_rgba = reference.convert("RGBA")
    records = []
    for item in cleanup_items:
        rect = item["cleanup_rect"]
        color = median_background_color(reference_rgba, rect)
        draw = ImageDraw.Draw(cleaned)
        x0, y0, x1, y1 = rect
        draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=color)
        records.append(
            {
                "box_id": box_id,
                "text_id": item["text_id"],
                "text": item["text"],
                "method": "fill_median_bbox",
                "ocr_bbox": item["ocr_bbox"],
                "local_rect": item["local_rect"],
                "cleanup_rect": rect,
                "fill_color": "#{:02x}{:02x}{:02x}".format(color[0], color[1], color[2]),
                "length_shrink_ratio": TEXT_CLEANUP_LENGTH_SHRINK_RATIO,
                "height_shrink_ratio": TEXT_CLEANUP_HEIGHT_SHRINK_RATIO,
            }
        )
    return cleaned, records


def median_background_color(reference: Image.Image, rect: list[int]) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = rect
    width, height = reference.size
    pad = max(4, int(max(x1 - x0, y1 - y0) * 0.35))
    sx0 = max(0, x0 - pad)
    sy0 = max(0, y0 - pad)
    sx1 = min(width, x1 + pad)
    sy1 = min(height, y1 + pad)
    pixels = reference.load()
    samples: list[tuple[int, int, int]] = []
    for y in range(sy0, sy1):
        for x in range(sx0, sx1):
            if x0 <= x < x1 and y0 <= y < y1:
                continue
            r, g, b, a = pixels[x, y]
            if a > 16:
                samples.append((r, g, b))
    if not samples:
        return (255, 255, 255, 255)
    return (
        int(sorted(pixel[0] for pixel in samples)[len(samples) // 2]),
        int(sorted(pixel[1] for pixel in samples)[len(samples) // 2]),
        int(sorted(pixel[2] for pixel in samples)[len(samples) // 2]),
        255,
    )


def valid_xywh_values(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(isinstance(item, int) for item in value)
        and value[2] > 0
        and value[3] > 0
    )


def repair_crop_nobg_boundaries(
    out_dir: Path,
    response: dict[str, Any],
    analysis: dict[str, Any],
    svg: str,
    *,
    validate_svg: Callable[[str, Path, int, int], None],
) -> Path | None:
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        return None
    evidence = read_json(out_dir / "evidence.json")
    image = evidence.get("image") if isinstance(evidence.get("image"), dict) else {}
    width = require_int(image.get("width"), "evidence.image.width")
    height = require_int(image.get("height"), "evidence.image.height")
    source = evidence_source_path(out_dir, evidence)
    rendered_path = out_dir / "rendered.png"
    generated_path = out_dir / "generated_assets.json"
    generated = read_json(generated_path) if generated_path.is_file() else {"assets": {}}
    generated_assets = generated.get("assets") if isinstance(generated.get("assets"), dict) else {}
    report_path = out_dir / "crop_repair_report.json"

    if not rendered_path.is_file():
        write_json(
            report_path,
            {
                "schema": "happyfigure.edit.crop_repair_report.v1",
                "status": "unavailable",
                "reason": "rendered.png not available; resvg rendering is required for diff-guided crop repair.",
                "applied": [],
                "review": [],
                "skipped": [],
            },
        )
        return report_path

    applied: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    replacements: dict[str, list[int]] = {}

    with Image.open(source) as original_image, Image.open(rendered_path) as rendered_image:
        original = original_image.convert("RGBA").resize((width, height))
        rendered = rendered_image.convert("RGBA").resize((width, height))
        raw_diff = ImageChops.difference(original.convert("RGB"), rendered.convert("RGB"))

        for element in elements:
            if not isinstance(element, dict) or element.get("asset_strategy") != "crop_nobg":
                continue
            box_id = str(element.get("box_id") or "").strip()
            bbox = element.get("bbox")
            if not box_id or not valid_image_bbox(bbox, (width, height)):
                continue
            if is_arrow_candidate_element(element):
                skipped.append(
                    {
                        "box_id": box_id,
                        "bbox": bbox,
                        "reason": "arrow candidate assets preserve SAM mask bounds; generic crop_nobg repair must not expand arrow length or width.",
                    }
                )
                continue
            if is_locked_sam3_icon(element):
                skipped.append(
                    {
                        "box_id": box_id,
                        "bbox": bbox,
                        "reason": "SAM3 icon bbox is preserved; local crop repair does not mutate SAM3 results.",
                    }
                )
                continue
            candidate = crop_nobg_repair_candidate(out_dir, original, rendered, raw_diff, element, generated_assets)
            if candidate is None:
                continue
            if candidate["decision"] == "apply":
                candidate_bbox = candidate["bbox"]
                candidate_image = repair_candidate_image(original, bbox, candidate_bbox, candidate)
                asset_path = out_dir / "assets" / f"{safe_box_asset_stem(box_id)}.png"
                candidate_image.save(asset_path)
                element["bbox"] = candidate_bbox
                generated_assets.setdefault(box_id, {})
                generated_assets[box_id].update(
                    {
                        "path": rel(out_dir, asset_path),
                        "strategy": "crop_nobg",
                        "bbox": candidate_bbox,
                        "crop_bbox": candidate_bbox,
                        "repair": "diff_guided_connected_crop_nobg",
                    }
                )
                replacements[box_id] = candidate_bbox
                applied.append(candidate)
            else:
                review.append(candidate)

    if replacements:
        svg = rewrite_svg_image_boxes(svg, replacements)
        validate_svg(svg, out_dir, width, height)
        response["element_analysis"] = analysis
        response["svg"] = svg
        write_json(generated_path, {"schema": "happyfigure.edit.generated_assets.v1", "assets": generated_assets})

    report = {
        "schema": "happyfigure.edit.crop_repair_report.v1",
        "status": "ok",
        "method": "diff_guided_alpha_edge_connected_components",
        "policy": {
            "auto_apply_canvas_fraction_max": 0.08,
            "auto_apply_large_expansion_px_max": 16,
            "auto_apply_improvement_min": 2.0,
            "auto_apply_small_expansion_improvement_min": 1.0,
        },
        "applied": applied,
        "review": review,
        "skipped": skipped,
    }
    write_json(report_path, report)
    return report_path


def is_arrow_candidate_element(element: dict[str, Any]) -> bool:
    source_ids = element.get("source_candidate_ids")
    return (
        str(element.get("kind") or "").lower() in {"arrow", "line", "connector"}
        and isinstance(source_ids, list)
        and any(isinstance(source_id, str) and source_id.startswith("ARR_") for source_id in source_ids)
    )


def is_locked_sam3_icon(element: dict[str, Any]) -> bool:
    return (
        element.get("source") == "sam3"
        or element.get("source") == "sam3_ai_review"
        or element.get("locked_by") == "sam3"
        or element.get("review_policy") == "preserve_bbox"
        or element.get("review_policy") == "ai_reviewed_sam3_override"
    )


def crop_nobg_repair_candidate(
    out_dir: Path,
    original: Image.Image,
    rendered: Image.Image,
    raw_diff: Image.Image,
    element: dict[str, Any],
    generated_assets: dict[str, Any],
) -> dict[str, Any] | None:
    box_id = str(element.get("box_id") or "").strip()
    bbox = element.get("bbox")
    if not valid_image_bbox(bbox, original.size):
        return None
    generated = generated_assets.get(box_id) if isinstance(generated_assets.get(box_id), dict) else {}
    asset_path = out_dir / str(generated.get("path") or f"assets/{safe_box_asset_stem(box_id)}.png")
    if not asset_path.is_file():
        return None
    with Image.open(asset_path) as asset_image:
        alpha = asset_image.convert("RGBA").getchannel("A")
        edge_alpha = alpha_edge_fractions(alpha)

    expansion: dict[str, int] = {"left": 0, "right": 0, "top": 0, "bottom": 0}
    sides: dict[str, Any] = {}
    for side in expansion:
        alpha_fraction = edge_alpha.get(side, 0)
        values = edge_diff_values(raw_diff, bbox, side, 24)
        numeric = [value for value in values if value is not None]
        if not numeric or alpha_fraction < 0.03:
            sides[side] = {"alpha_edge_fraction": alpha_fraction, "suggest_px": 0, "values": values}
            continue
        ordered = sorted(numeric)
        median = ordered[len(ordered) // 2]
        threshold = 15.0 if alpha_fraction >= 0.05 else 18.0
        suggest = contiguous_high_prefix(values, threshold)
        expansion[side] = suggest
        sides[side] = {
            "alpha_edge_fraction": alpha_fraction,
            "median": round(median, 4),
            "threshold": threshold,
            "suggest_px": suggest,
            "values": values,
        }
    structural = structural_repair_candidate(original, bbox)
    if not any(expansion.values()) and structural is None:
        return None

    x, y, w, h = [int(value) for value in bbox]
    diff_bbox = [
        max(0, x - expansion["left"]),
        max(0, y - expansion["top"]),
        w + expansion["left"] + expansion["right"],
        h + expansion["top"] + expansion["bottom"],
    ]
    candidate_bbox = diff_bbox
    if structural is not None:
        candidate_bbox = union_bbox(candidate_bbox, structural["bbox"])
    if candidate_bbox[0] + candidate_bbox[2] > original.width:
        candidate_bbox[2] = original.width - candidate_bbox[0]
    if candidate_bbox[1] + candidate_bbox[3] > original.height:
        candidate_bbox[3] = original.height - candidate_bbox[1]
    score = score_candidate_expansion(original, rendered, bbox, candidate_bbox, structural)
    max_expand = max(expansion.values())
    area_fraction = round((candidate_bbox[2] * candidate_bbox[3]) / (original.width * original.height), 6)
    improvement = score["improvement"]
    decision = "review"
    reason = "candidate requires expert review"
    candidate_area = candidate_bbox[2] * candidate_bbox[3]
    repair_type = structural["repair_type"] if structural is not None else "diff_edge_expansion"
    if area_fraction > 0.08 and candidate_area > 8000:
        reason = "candidate covers a large canvas fraction"
    elif structural is not None and repair_type == "missing_enclosing_card":
        reason = "candidate appears to include an enclosing card/container; review strategy before expanding crop_nobg"
    elif structural is not None and repair_type == "clipped_foreground" and improvement >= 1.0:
        decision = "apply"
        reason = "structural foreground boundary extends outside bbox"
    elif improvement >= 2.0:
        decision = "apply"
        reason = "local raw diff improves enough"
    elif max_expand <= 12 and improvement >= 1.0:
        decision = "apply"
        reason = "small expansion improves local raw diff"
    elif improvement <= 0:
        reason = "candidate does not improve local raw diff"
    elif max_expand > 16:
        reason = "large expansion has weak improvement"

    return {
        "box_id": box_id,
        "decision": decision,
        "reason": reason,
        "original_bbox": bbox,
        "bbox": candidate_bbox,
        "expansion": {key: value for key, value in expansion.items() if value},
        "structural": structural,
        "repair_type": repair_type,
        "area_fraction": area_fraction,
        "area": candidate_area,
        "score": score,
        "sides": sides,
    }


def structural_repair_candidate(original: Image.Image, bbox: list[int]) -> dict[str, Any] | None:
    x, y, w, h = [int(value) for value in bbox]
    pad = 48
    roi_box = (
        max(0, x - pad),
        max(0, y - pad),
        min(original.width, x + w + pad),
        min(original.height, y + h + pad),
    )
    if roi_box[2] <= roi_box[0] or roi_box[3] <= roi_box[1]:
        return None
    roi = original.crop(roi_box).convert("RGBA")
    mask = foreground_mask(roi)
    local_bbox = [x - roi_box[0], y - roi_box[1], w, h]
    candidates: list[dict[str, Any]] = []
    for component in mask_component_bboxes(mask):
        overlap = bbox_overlap_fraction(local_bbox, component)
        contains_center = bbox_contains_point(
            component,
            local_bbox[0] + local_bbox[2] / 2,
            local_bbox[1] + local_bbox[3] / 2,
        )
        if overlap < 0.35 and not contains_center:
            continue
        global_bbox = [
            roi_box[0] + component[0],
            roi_box[1] + component[1],
            component[2],
            component[3],
        ]
        if not valid_image_bbox(global_bbox, original.size):
            continue
        growth = (global_bbox[2] * global_bbox[3]) / max(1, w * h)
        side_expansion = bbox_side_expansion(bbox, global_bbox)
        max_expand = max(side_expansion.values())
        if max_expand <= 1 or growth > 3.0 or max_expand > 64:
            continue
        expanded_sides = [side for side, value in side_expansion.items() if value >= 2]
        if not expanded_sides:
            continue
        repair_type = "clipped_foreground"
        if growth > 1.6 or sum(value >= 18 for value in side_expansion.values()) >= 2:
            repair_type = "missing_enclosing_card"
        candidates.append(
            {
                "bbox": global_bbox,
                "repair_type": repair_type,
                "area_growth": round(growth, 4),
                "side_expansion": side_expansion,
                "overlap_fraction": overlap,
                "contains_center": contains_center,
            }
        )
    if not candidates:
        return None
    candidates.sort(
        key=lambda item: (
            item["repair_type"] == "clipped_foreground",
            item["overlap_fraction"],
            -item["area_growth"],
        ),
        reverse=True,
    )
    return candidates[0]


def mask_component_bboxes(mask: Image.Image) -> list[list[int]]:
    width, height = mask.size
    pixels = mask.load()
    seen: set[tuple[int, int]] = set()
    boxes: list[list[int]] = []
    min_area = max(8, (width * height) // 2000)
    for y in range(height):
        for x in range(width):
            if not pixels[x, y] or (x, y) in seen:
                continue
            queue: deque[tuple[int, int]] = deque([(x, y)])
            seen.add((x, y))
            xs: list[int] = []
            ys: list[int] = []
            while queue:
                cx, cy = queue.popleft()
                xs.append(cx)
                ys.append(cy)
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < width and 0 <= ny < height and pixels[nx, ny] and (nx, ny) not in seen:
                        seen.add((nx, ny))
                        queue.append((nx, ny))
            if len(xs) < min_area:
                continue
            boxes.append([min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1])
    return boxes


def bbox_contains_point(bbox: list[int], px: float, py: float) -> bool:
    x, y, w, h = bbox
    return x <= px <= x + w and y <= py <= y + h


def bbox_overlap_fraction(a: list[int], b: list[int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    left = max(ax, bx)
    top = max(ay, by)
    right = min(ax + aw, bx + bw)
    bottom = min(ay + ah, by + bh)
    if right <= left or bottom <= top:
        return 0.0
    return round(((right - left) * (bottom - top)) / max(1, aw * ah), 4)


def bbox_side_expansion(old: list[int], new: list[int]) -> dict[str, int]:
    ox, oy, ow, oh = old
    nx, ny, nw, nh = new
    return {
        "left": max(0, ox - nx),
        "right": max(0, nx + nw - (ox + ow)),
        "top": max(0, oy - ny),
        "bottom": max(0, ny + nh - (oy + oh)),
    }


def union_bbox(a: list[int], b: list[int]) -> list[int]:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    left = min(ax, bx)
    top = min(ay, by)
    right = max(ax + aw, bx + bw)
    bottom = max(ay + ah, by + bh)
    return [left, top, right - left, bottom - top]


def rewrite_svg_image_boxes(svg: str, replacements: dict[str, list[int]]) -> str:
    root = ET.fromstring(svg)
    for element in root.iter():
        if local_name(element.tag) != "image":
            continue
        href = image_href(element)
        if not href:
            continue
        box_id = Path(href).stem
        if box_id not in replacements:
            continue
        x, y, w, h = replacements[box_id]
        element.set("x", str(x))
        element.set("y", str(y))
        element.set("width", str(w))
        element.set("height", str(h))
    return ET.tostring(root, encoding="unicode")


def valid_image_bbox(value: Any, size: tuple[int, int]) -> bool:
    if not isinstance(value, list) or len(value) != 4 or not all(isinstance(item, int) for item in value):
        return False
    x, y, w, h = value
    width, height = size
    return x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= width and y + h <= height


def crop_padding(element: dict[str, Any]) -> int:
    policy = element.get("crop_policy")
    if not isinstance(policy, dict):
        return 0
    value = policy.get("padding", 0)
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, min(64, int(value)))
    return 0


def rmbg_background_removal_enabled() -> bool:
    return os.environ.get("HFE_ENABLE_RMBG", "").strip().lower() in {"1", "true", "yes", "on"}


def resolve_rmbg_model_path() -> Path:
    override = os.environ.get("HFE_RMBG_MODEL_PATH")
    candidates = [Path(override).expanduser()] if override else [DEFAULT_RMBG_MODEL_PATH, *FALLBACK_RMBG_MODEL_PATHS]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    expected = candidates[0] if candidates else DEFAULT_RMBG_MODEL_PATH
    raise RuntimeError(
        "RMBG-2.0 ONNX model is required for crop_nobg assets. "
        f"Expected model at {expected}. "
        "Run `.venv/bin/python scripts/setup_rmbg.py` from the skill root, "
        "or set HFE_RMBG_MODEL_PATH to an existing ModelScope RMBG-2.0 ONNX file."
    )


def remove_background_lightweight(image: Image.Image) -> Image.Image:
    rgba = image.convert("RGBA")
    mask = foreground_mask(rgba)
    if mask.getbbox() is None:
        mask = Image.new("L", rgba.size, 255)
    rgba.putalpha(mask)
    return rgba


def lightweight_background_removal_metadata() -> dict[str, Any]:
    return {
        "method": "border_connected_foreground_mask",
        "rmbg_enabled": False,
    }


class RMBG2OnnxBackgroundRemover:
    input_size = (1024, 1024)

    def __init__(self, model_path: Path | None = None) -> None:
        self.model_path = model_path or resolve_rmbg_model_path()
        try:
            import numpy as np
            import onnxruntime as ort
        except ImportError as exc:
            raise RuntimeError(
                "RMBG-2.0 ONNX model is required for crop_nobg assets, but its runtime dependencies are missing. "
                "Run `.venv/bin/python -m pip install -r requirements.txt` and then "
                "`.venv/bin/python scripts/setup_rmbg.py`."
            ) from exc

        self._np = np
        self._ort = ort
        sess_options = ort.SessionOptions()
        sess_options.log_severity_level = 3
        preferred = ["CUDAExecutionProvider", "CPUExecutionProvider"]
        available = ort.get_available_providers()
        providers = [provider for provider in preferred if provider in available]
        if not providers:
            providers = available
        if not providers:
            raise RuntimeError(
                "RMBG-2.0 ONNX model is required for crop_nobg assets, but onnxruntime exposes no execution providers."
            )
        try:
            self._session = ort.InferenceSession(str(self.model_path), providers=providers, sess_options=sess_options)
        except Exception as exc:
            raise RuntimeError(
                "Failed to load RMBG-2.0 ONNX model for crop_nobg assets. "
                f"Model path: {self.model_path}. "
                "Re-run `.venv/bin/python scripts/setup_rmbg.py` or set HFE_RMBG_MODEL_PATH to a valid ONNX file."
            ) from exc
        self._input_name = self._session.get_inputs()[0].name
        self._output_name = self._session.get_outputs()[0].name

    def metadata(self) -> dict[str, Any]:
        return {
            "method": "rmbg2_onnx_modelscope",
            "model_path": str(self.model_path),
            "providers": list(self._session.get_providers()),
        }

    def remove_background(self, image: Image.Image) -> Image.Image:
        rgb = image.convert("RGB")
        original_size = rgb.size
        resized = rgb.resize(self.input_size, Image.Resampling.BILINEAR)
        arr = self._np.asarray(resized, dtype=self._np.float32) / 255.0
        batch = self._np.expand_dims(self._np.transpose(arr, (2, 0, 1)), axis=0)
        try:
            pred = self._session.run([self._output_name], {self._input_name: batch})[0]
        except Exception as exc:
            raise RuntimeError("RMBG-2.0 ONNX inference failed while materializing crop_nobg assets.") from exc

        alpha = self._np.asarray(pred)[0, 0, :, :]
        if float(alpha.min()) < 0.0 or float(alpha.max()) > 1.0:
            alpha = 1.0 / (1.0 + self._np.exp(-alpha))
        alpha = self._np.clip(alpha, 0.0, 1.0)
        mask = Image.fromarray((alpha * 255).astype(self._np.uint8)).resize(
            original_size,
            Image.Resampling.BILINEAR,
        )
        rgba = rgb.convert("RGBA")
        rgba.putalpha(mask)
        return rgba


def foreground_mask(image: Image.Image) -> Image.Image:
    rgba = image.convert("RGBA")
    width, height = rgba.size
    pixels = rgba.load()
    border = []
    for x in range(width):
        border.append(pixels[x, 0])
        border.append(pixels[x, height - 1])
    for y in range(height):
        border.append(pixels[0, y])
        border.append(pixels[width - 1, y])
    bg = tuple(sorted(pixel[channel] for pixel in border)[len(border) // 2] for channel in range(3))
    bg_candidate = Image.new("1", (width, height), 0)
    bg_pixels = bg_candidate.load()
    threshold = 42
    for y in range(height):
        for x in range(width):
            r, g, b, a = pixels[x, y]
            dist = abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2])
            if a < 16 or dist <= threshold:
                bg_pixels[x, y] = 1

    reached = Image.new("1", (width, height), 0)
    reached_pixels = reached.load()
    queue: deque[tuple[int, int]] = deque()
    for x in range(width):
        for y in (0, height - 1):
            if bg_pixels[x, y] and not reached_pixels[x, y]:
                reached_pixels[x, y] = 1
                queue.append((x, y))
    for y in range(height):
        for x in (0, width - 1):
            if bg_pixels[x, y] and not reached_pixels[x, y]:
                reached_pixels[x, y] = 1
                queue.append((x, y))
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < width and 0 <= ny < height and bg_pixels[nx, ny] and not reached_pixels[nx, ny]:
                reached_pixels[nx, ny] = 1
                queue.append((nx, ny))

    mask = Image.new("L", (width, height), 0)
    mask_pixels = mask.load()
    for y in range(height):
        for x in range(width):
            if not reached_pixels[x, y] and pixels[x, y][3] >= 16:
                mask_pixels[x, y] = 255
    return remove_tiny_components(mask, min_area=max(4, (width * height) // 1000))


def remove_tiny_components(mask: Image.Image, min_area: int) -> Image.Image:
    width, height = mask.size
    src = mask.load()
    dst = Image.new("L", (width, height), 0)
    out = dst.load()
    seen: set[tuple[int, int]] = set()
    for y in range(height):
        for x in range(width):
            if not src[x, y] or (x, y) in seen:
                continue
            queue: deque[tuple[int, int]] = deque([(x, y)])
            seen.add((x, y))
            component: list[tuple[int, int]] = []
            while queue:
                cx, cy = queue.popleft()
                component.append((cx, cy))
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < width and 0 <= ny < height and src[nx, ny] and (nx, ny) not in seen:
                        seen.add((nx, ny))
                        queue.append((nx, ny))
            if len(component) >= min_area:
                for px, py in component:
                    out[px, py] = 255
    return dst


def alpha_edge_fractions(alpha: Image.Image) -> dict[str, float]:
    width, height = alpha.size
    pixels = alpha.load()

    def fraction(side: str) -> float:
        if side == "left":
            values = [pixels[0, y] for y in range(height)]
        elif side == "right":
            values = [pixels[width - 1, y] for y in range(height)]
        elif side == "top":
            values = [pixels[x, 0] for x in range(width)]
        elif side == "bottom":
            values = [pixels[x, height - 1] for x in range(width)]
        else:
            raise ValueError(f"unknown side {side}")
        return round(sum(value > 16 for value in values) / max(1, len(values)), 4)

    return {side: fraction(side) for side in ("left", "right", "top", "bottom")}


def edge_diff_values(diff: Image.Image, bbox: list[int], side: str, max_px: int) -> list[float | None]:
    x, y, w, h = [int(value) for value in bbox]
    values: list[float | None] = []
    for offset in range(1, max_px + 1):
        if side == "left":
            box = (x - offset, y, x - offset + 1, y + h)
        elif side == "right":
            box = (x + w + offset - 1, y, x + w + offset, y + h)
        elif side == "top":
            box = (x, y - offset, x + w, y - offset + 1)
        elif side == "bottom":
            box = (x, y + h + offset - 1, x + w, y + h + offset)
        else:
            raise ValueError(f"unknown side {side}")
        if box[0] < 0 or box[1] < 0 or box[2] > diff.width or box[3] > diff.height or box[2] <= box[0] or box[3] <= box[1]:
            values.append(None)
            continue
        values.append(mean_abs(ImageStat.Stat(diff.crop(box))))
    return values


def contiguous_high_prefix(values: list[float | None], threshold: float) -> int:
    count = 0
    for value in values:
        if value is None or value < threshold:
            break
        count += 1
    return count


def connected_candidate_image(original: Image.Image, original_bbox: list[int], candidate_bbox: list[int]) -> Image.Image:
    candidate = original.crop(bbox_tuple(candidate_bbox)).convert("RGBA")
    candidate_mask = foreground_mask(candidate)
    old_crop = original.crop(bbox_tuple(original_bbox)).convert("RGBA")
    old_mask = foreground_mask(old_crop)

    old_x, old_y, _old_w, _old_h = original_bbox
    candidate_x, candidate_y, _candidate_w, _candidate_h = candidate_bbox
    seed = Image.new("L", candidate.size, 0)
    seed.paste(old_mask, (old_x - candidate_x, old_y - candidate_y))
    candidate.putalpha(keep_components_touching_seed(candidate_mask, seed))
    return candidate


def repair_candidate_image(
    original: Image.Image,
    original_bbox: list[int],
    candidate_bbox: list[int],
    candidate: dict[str, Any],
) -> Image.Image:
    structural = candidate.get("structural")
    if isinstance(structural, dict) and structural.get("repair_type") == "clipped_foreground":
        image = original.crop(bbox_tuple(candidate_bbox)).convert("RGBA")
        image.putalpha(Image.new("L", image.size, 255))
        return image
    return connected_candidate_image(original, original_bbox, candidate_bbox)


def keep_components_touching_seed(mask: Image.Image, seed: Image.Image) -> Image.Image:
    width, height = mask.size
    src = mask.load()
    seed_pixels = seed.load()
    dst = Image.new("L", (width, height), 0)
    out = dst.load()
    seen: set[tuple[int, int]] = set()
    for y in range(height):
        for x in range(width):
            if not src[x, y] or (x, y) in seen:
                continue
            queue: deque[tuple[int, int]] = deque([(x, y)])
            seen.add((x, y))
            component: list[tuple[int, int]] = []
            touches_seed = False
            while queue:
                cx, cy = queue.popleft()
                component.append((cx, cy))
                if seed_pixels[cx, cy]:
                    touches_seed = True
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < width and 0 <= ny < height and src[nx, ny] and (nx, ny) not in seen:
                        seen.add((nx, ny))
                        queue.append((nx, ny))
            if touches_seed:
                for px, py in component:
                    out[px, py] = 255
    return dst


def score_candidate_expansion(
    original: Image.Image,
    rendered: Image.Image,
    original_bbox: list[int],
    candidate_bbox: list[int],
    structural: dict[str, Any] | None = None,
) -> dict[str, Any]:
    x, y, w, h = candidate_bbox
    old_x, old_y, old_w, old_h = original_bbox
    left = max(0, min(old_x, x) - 4)
    top = max(0, min(old_y, y) - 4)
    right = min(original.width, max(old_x + old_w, x + w) + 4)
    bottom = min(original.height, max(old_y + old_h, y + h) + 4)
    simulated = rendered.copy()
    candidate_context = {"structural": structural} if structural is not None else {}
    simulated.alpha_composite(repair_candidate_image(original, original_bbox, candidate_bbox, candidate_context), (x, y))
    original_crop = original.crop((left, top, right, bottom)).convert("RGB")
    before_crop = rendered.crop((left, top, right, bottom)).convert("RGB")
    after_crop = simulated.crop((left, top, right, bottom)).convert("RGB")
    before = mean_abs(ImageStat.Stat(ImageChops.difference(original_crop, before_crop)))
    after = mean_abs(ImageStat.Stat(ImageChops.difference(original_crop, after_crop)))
    return {
        "roi": [left, top, right - left, bottom - top],
        "before_mean_abs_diff": before,
        "after_mean_abs_diff": after,
        "improvement": round(before - after, 4),
    }


def mean_abs(stat: ImageStat.Stat) -> float:
    return round(sum(stat.mean) / len(stat.mean), 4)


def bbox_tuple(bbox: list[int]) -> tuple[int, int, int, int]:
    x, y, w, h = [int(value) for value in bbox]
    return (x, y, x + w, y + h)


def safe_box_asset_stem(box_id: str) -> str:
    chars = [ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in box_id.strip()]
    stem = "".join(chars).strip("._")
    return stem or "asset"


def evidence_source_path(out_dir: Path, evidence: dict[str, Any]) -> Path:
    artifacts = evidence.get("artifacts")
    if isinstance(artifacts, dict) and isinstance(artifacts.get("input_asset"), str):
        candidate = out_dir / artifacts["input_asset"]
        if candidate.is_file():
            return candidate.resolve(strict=True)

    image = evidence.get("image") if isinstance(evidence.get("image"), dict) else {}
    source = image.get("source")
    if not isinstance(source, str) or not source:
        raise ValueError("evidence.json must contain artifacts.input_asset or image.source")
    return Path(source).expanduser().resolve(strict=True)


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def image_href(element: ET.Element) -> str:
    for key, value in element.attrib.items():
        if key == "href" or key.endswith("}href"):
            return value
    return ""


def require_int(value: Any, label: str) -> int:
    if not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    return value


def rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return payload
