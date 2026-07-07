#!/usr/bin/env python3
"""Arrow candidate layer for Happy Figure Edit."""
from __future__ import annotations

import json
import math
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from skimage.morphology import skeletonize

from . import sam3


ARROW_CANDIDATES_SCHEMA = "happyfigure.edit.arrow_candidates.v1"
DEFAULT_ARROW_PROMPTS = "arrow,line,connector"
DEFAULT_ARROW_CONFIDENCE_THRESHOLD = 0.40


def detect_arrow_candidates(
    image_path: Path,
    run_dir: Path,
    *,
    prompts: str = DEFAULT_ARROW_PROMPTS,
    write_overlay: bool = True,
) -> tuple[Path, Path | None, dict[str, Any]]:
    image_path = Path(image_path).expanduser().resolve(strict=True)
    run_dir = Path(run_dir).expanduser().resolve()
    arrow_dir = run_dir / "arrows"
    arrow_dir.mkdir(parents=True, exist_ok=True)
    mask_dir = arrow_dir / "masks"
    mask_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(image_path) as opened:
        image = sam3.normalize_image(opened)

    config = sam3.resolve_run_config(
        SimpleNamespace(
            config=None,
            sam3_runtime_root=None,
            device=None,
            python=None,
            prompts=prompts,
            max_masks=None,
            merge_threshold=0.85,
        )
    )
    prompt_specs = arrow_prompt_specs(prompts)
    device = config.device
    if device == "auto":
        import torch

        device = "cuda" if torch.cuda.is_available() else "cpu"

    paths = sam3.Sam3Paths(runtime_root=config.runtime_root)
    paths.validate()
    source_parent = str(paths.source_dir.parent)
    if paths.source_dir.exists() and source_parent not in __import__("sys").path:
        __import__("sys").path.insert(0, source_parent)
    sam3.install_edt_fallback()
    sam3.patch_vitdet_addmm()
    result = sam3.run_segmentation(
        image,
        prompt_specs,
        paths,
        device=device,
        max_masks_per_prompt=config.max_masks,
        merge_threshold=config.merge_threshold,
        include_masks=True,
        mask_dir=mask_dir,
        mask_prefix="ARR",
        mask_rel_base=run_dir,
    )
    regions_path = arrow_dir / "arrow_regions.json"
    regions_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return build_arrow_candidates_from_regions(
        image_path,
        run_dir,
        result.get("regions", []),
        write_overlay=write_overlay,
    )


def build_arrow_candidates_from_regions(
    image_path: Path,
    run_dir: Path,
    regions: list[dict[str, Any]],
    *,
    write_overlay: bool = True,
) -> tuple[Path, Path | None, dict[str, Any]]:
    image_path = Path(image_path).expanduser().resolve(strict=True)
    run_dir = Path(run_dir).expanduser().resolve()
    arrow_dir = run_dir / "arrows"
    clean_dir = arrow_dir / "clean_masks"
    clean_dir.mkdir(parents=True, exist_ok=True)
    candidates = []
    with Image.open(image_path) as opened:
        image = opened.convert("RGB")
        for index, region in enumerate(regions, start=1):
            arrow_id = f"ARR_{index:03d}"
            mask_rel = str(region.get("mask_path") or "")
            mask_path = run_dir / mask_rel if mask_rel else None
            if mask_path is None or not mask_path.is_file():
                candidate = failed_candidate(arrow_id, region, "missing_mask")
            else:
                mask = np.array(Image.open(mask_path).convert("L")) > 0
                mask = suppress_non_arrow_pollution(mask, run_dir, region)
                cleaned = clean_arrow_mask(mask)
                clean_rel = f"arrows/clean_masks/{arrow_id}.png"
                Image.fromarray((cleaned.astype(np.uint8) * 255)).save(run_dir / clean_rel)
                candidate = vectorize_arrow_mask(cleaned, image=image, arrow_id=arrow_id)
                candidate["clean_mask_path"] = clean_rel
            candidate.update(
                {
                    "arrow_id": arrow_id,
                    "bbox": xyxy_to_xywh(region.get("bbox")),
                    "source_prompts": sorted({str(region.get("prompt") or region.get("prompt_id") or "arrow")}),
                    "score": float(region.get("score", 0.0) or 0.0),
                    "mask_path": mask_rel or None,
                }
            )
            candidates.append(candidate)
    payload = {
        "schema": ARROW_CANDIDATES_SCHEMA,
        "source": "sam3_arrow_prompts",
        "policy": {
            "prompts": DEFAULT_ARROW_PROMPTS.split(","),
            "confidence_threshold": DEFAULT_ARROW_CONFIDENCE_THRESHOLD,
            "purpose": "Arrow mask candidate layer; hfe apply preserves ARR candidates as mask-backed crop_nobg assets by default.",
        },
        "image": {"path": str(image_path)},
        "candidates": candidates,
    }
    arrow_path = arrow_dir / "arrow_candidates.json"
    arrow_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    overlay_path = arrow_dir / "arrow_overlay.png" if write_overlay else None
    if overlay_path is not None:
        write_arrow_overlay(image_path, candidates, overlay_path)
        write_clean_mask_overlay(image_path, run_dir, candidates, arrow_dir / "clean_mask_overlay.png")
    return arrow_path, overlay_path, payload


def arrow_prompt_specs(prompts: str) -> list[dict[str, Any]]:
    specs = []
    for text in [part.strip() for part in prompts.split(",") if part.strip()]:
        specs.append(
            {
                "id": text.replace(" ", "_"),
                "text": text,
                "confidence_threshold": DEFAULT_ARROW_CONFIDENCE_THRESHOLD,
            }
        )
    if not specs:
        raise ValueError("detect-arrows requires at least one prompt")
    return specs


def suppress_non_arrow_pollution(mask: np.ndarray, run_dir: Path, region: dict[str, Any]) -> np.ndarray:
    cleaned = mask.copy()
    for bbox in read_ocr_bboxes(run_dir):
        zero_xywh(cleaned, bbox, pad=2)
    region_bbox = xyxy_to_xywh(region.get("bbox"))
    if not valid_xywh(region_bbox):
        return cleaned
    for icon_bbox in read_icon_bboxes(run_dir):
        if xywh_overlap_ratio(region_bbox, icon_bbox) >= 0.8:
            zero_xywh(cleaned, icon_bbox, pad=0)
    return cleaned


def read_ocr_bboxes(run_dir: Path) -> list[list[int]]:
    path = run_dir / "ocr" / "text_spans.json"
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    spans = payload.get("spans")
    if not isinstance(spans, list):
        return []
    return [span["bbox"] for span in spans if isinstance(span, dict) and valid_xywh(span.get("bbox"))]


def read_icon_bboxes(run_dir: Path) -> list[list[int]]:
    path = run_dir / "sam3" / "sam_icon_crops.json"
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    elements = payload.get("elements")
    if not isinstance(elements, list):
        return []
    return [element["bbox"] for element in elements if isinstance(element, dict) and valid_xywh(element.get("bbox"))]


def clean_arrow_mask(mask: np.ndarray, *, min_component_area: int = 16) -> np.ndarray:
    binary = np.asarray(mask).astype(bool)
    if not binary.any():
        return binary
    labels, components, stats, _ = cv2.connectedComponentsWithStats(binary.astype(np.uint8), 8)
    cleaned = np.zeros_like(binary)
    for label in range(1, labels):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if area >= min_component_area:
            cleaned[components == label] = True
    return repair_collinear_mask_gaps(cleaned)


def repair_collinear_mask_gaps(mask: np.ndarray) -> np.ndarray:
    if not mask.any():
        return mask
    repaired = mask.copy()
    ys, xs = np.where(mask)
    width = int(xs.max() - xs.min() + 1)
    height = int(ys.max() - ys.min() + 1)
    if height >= width * 3:
        return repair_axis_gaps(repaired, axis="vertical")
    if width >= height * 3:
        return repair_axis_gaps(repaired, axis="horizontal")
    return repaired


def repair_axis_gaps(mask: np.ndarray, *, axis: str) -> np.ndarray:
    repaired = mask.copy()
    if axis == "vertical":
        occupancy = mask.sum(axis=1)
        active = np.where(occupancy > 0)[0]
        if len(active) < 2:
            return repaired
        start, end = int(active.min()), int(active.max())
        band = dominant_axis_band(mask, axis="vertical")
        if band is None:
            return repaired
        left, right = band
        for row in range(start, end + 1):
            if mask[row, left : right + 1].all():
                continue
            before = nearest_active_index(occupancy, row, -1, start)
            after = nearest_active_index(occupancy, row, 1, end)
            if before is None or after is None:
                continue
            repaired[row, left : right + 1] = True
        return repaired

    occupancy = mask.sum(axis=0)
    active = np.where(occupancy > 0)[0]
    if len(active) < 2:
        return repaired
    start, end = int(active.min()), int(active.max())
    band = dominant_axis_band(mask, axis="horizontal")
    if band is None:
        return repaired
    top, bottom = band
    for col in range(start, end + 1):
        if mask[top : bottom + 1, col].all():
            continue
        before = nearest_active_index(occupancy, col, -1, start)
        after = nearest_active_index(occupancy, col, 1, end)
        if before is None or after is None:
            continue
        repaired[top : bottom + 1, col] = True
    return repaired


def dominant_axis_band(mask: np.ndarray, *, axis: str) -> tuple[int, int] | None:
    projection = mask.sum(axis=0 if axis == "vertical" else 1)
    active = np.where(projection > 0)[0]
    if len(active) == 0:
        return None
    peak = int(projection.max())
    threshold = max(2, int(peak * 0.45))
    strong = np.where(projection >= threshold)[0]
    if len(strong) == 0:
        strong = active
    return int(strong.min()), int(strong.max())


def nearest_active_index(occupancy: np.ndarray, index: int, step: int, limit: int) -> int | None:
    current = index + step
    while (current >= limit if step < 0 else current <= limit):
        if occupancy[current] > 0:
            return int(current)
        current += step
    return None


def vectorize_arrow_mask(
    mask: np.ndarray,
    *,
    image: Image.Image | None = None,
    arrow_id: str = "ARR_001",
) -> dict[str, Any]:
    binary = clean_arrow_mask(mask)
    if int(binary.sum()) < 12:
        return failed_candidate(arrow_id, {"bbox": mask_bbox_xyxy(binary)}, "mask_too_small")
    skeleton = skeletonize(binary)
    points = np.argwhere(skeleton)
    if len(points) < 2:
        return failed_candidate(arrow_id, {"bbox": mask_bbox_xyxy(binary)}, "skeleton_too_short")
    graph = skeleton_graph(points)
    endpoints = [point for point, neighbors in graph.items() if len(neighbors) == 1]
    if len(endpoints) < 2:
        endpoints = farthest_pair(list(graph.keys()))
    start, end, path = longest_endpoint_path(graph, endpoints)
    if len(path) < 2:
        return failed_candidate(arrow_id, {"bbox": mask_bbox_xyxy(binary)}, "path_too_short")
    polyline = simplify_polyline([(x, y) for y, x in path], tolerance=2.0)
    if len(polyline) < 2:
        return failed_candidate(arrow_id, {"bbox": mask_bbox_xyxy(binary)}, "simplified_path_too_short")
    polyline, marker_start, marker_end = orient_polyline_and_detect_markers(binary, polyline)
    stroke = estimate_stroke_color(binary, image)
    stroke_width = estimate_stroke_width(binary, skeleton)
    confidence = 0.55 + (0.15 if marker_start or marker_end else 0.0) + (0.1 if len(polyline) <= 6 else 0.0)
    return {
        "bbox": xyxy_to_xywh(mask_bbox_xyxy(binary)),
        "polyline": [[int(x), int(y)] for x, y in polyline],
        "marker_start": bool(marker_start),
        "marker_end": bool(marker_end),
        "stroke": stroke,
        "stroke_width": round(float(stroke_width), 2),
        "path_type": "polyline",
        "vectorization_status": "ok",
        "confidence": round(min(confidence, 0.9), 3),
    }


def skeleton_graph(points: np.ndarray) -> dict[tuple[int, int], list[tuple[int, int]]]:
    point_set = {tuple(int(v) for v in row) for row in points}
    graph: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for y, x in point_set:
        neighbors = []
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                neighbor = (y + dy, x + dx)
                if neighbor in point_set:
                    neighbors.append(neighbor)
        graph[(y, x)] = neighbors
    return graph


def longest_endpoint_path(
    graph: dict[tuple[int, int], list[tuple[int, int]]],
    endpoints: list[tuple[int, int]],
) -> tuple[tuple[int, int], tuple[int, int], list[tuple[int, int]]]:
    best_path: list[tuple[int, int]] = []
    best_start = endpoints[0]
    best_end = endpoints[-1]
    for start in endpoints:
        parents, distances = bfs_paths(graph, start)
        for end in endpoints:
            if end == start or end not in distances:
                continue
            if distances[end] > len(best_path):
                best_start, best_end = start, end
                best_path = rebuild_path(parents, start, end)
    return best_start, best_end, best_path


def bfs_paths(
    graph: dict[tuple[int, int], list[tuple[int, int]]],
    start: tuple[int, int],
) -> tuple[dict[tuple[int, int], tuple[int, int] | None], dict[tuple[int, int], int]]:
    parents: dict[tuple[int, int], tuple[int, int] | None] = {start: None}
    distances = {start: 0}
    queue: deque[tuple[int, int]] = deque([start])
    while queue:
        node = queue.popleft()
        for neighbor in graph[node]:
            if neighbor in parents:
                continue
            parents[neighbor] = node
            distances[neighbor] = distances[node] + 1
            queue.append(neighbor)
    return parents, distances


def rebuild_path(
    parents: dict[tuple[int, int], tuple[int, int] | None],
    start: tuple[int, int],
    end: tuple[int, int],
) -> list[tuple[int, int]]:
    path = [end]
    current = end
    while current != start:
        parent = parents.get(current)
        if parent is None:
            break
        path.append(parent)
        current = parent
    path.reverse()
    return path


def farthest_pair(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if len(points) <= 2:
        return points
    best = (points[0], points[1], -1.0)
    for left in points[:: max(1, len(points) // 120)]:
        for right in points[:: max(1, len(points) // 120)]:
            distance = (left[0] - right[0]) ** 2 + (left[1] - right[1]) ** 2
            if distance > best[2]:
                best = (left, right, distance)
    return [best[0], best[1]]


def simplify_polyline(points: list[tuple[int, int]], tolerance: float) -> list[tuple[int, int]]:
    if len(points) <= 2:
        return points
    start = points[0]
    end = points[-1]
    max_distance = -1.0
    max_index = 0
    for index, point in enumerate(points[1:-1], start=1):
        distance = point_line_distance(point, start, end)
        if distance > max_distance:
            max_distance = distance
            max_index = index
    if max_distance > tolerance:
        left = simplify_polyline(points[: max_index + 1], tolerance)
        right = simplify_polyline(points[max_index:], tolerance)
        return left[:-1] + right
    return [start, end]


def point_line_distance(point: tuple[int, int], start: tuple[int, int], end: tuple[int, int]) -> float:
    px, py = point
    sx, sy = start
    ex, ey = end
    dx, dy = ex - sx, ey - sy
    if dx == 0 and dy == 0:
        return math.hypot(px - sx, py - sy)
    return abs(dy * px - dx * py + ex * sy - ey * sx) / math.hypot(dx, dy)


def orient_polyline_and_detect_markers(
    mask: np.ndarray,
    polyline: list[tuple[int, int]],
) -> tuple[list[tuple[int, int]], bool, bool]:
    if len(polyline) < 2:
        return polyline, False, False
    start_score = endpoint_head_score(mask, polyline[0], polyline[1])
    end_score = endpoint_head_score(mask, polyline[-1], polyline[-2])
    if start_score > end_score * 1.15 and start_score > 60:
        return list(reversed(polyline)), False, True
    if end_score > start_score * 1.15 and end_score > 60:
        return polyline, False, True
    return polyline, False, False


def endpoint_head_score(mask: np.ndarray, endpoint: tuple[int, int], inward: tuple[int, int]) -> int:
    ex, ey = endpoint
    ix, iy = inward
    dx, dy = ex - ix, ey - iy
    length = math.hypot(dx, dy) or 1.0
    ux, uy = dx / length, dy / length
    return sample_mask_disc(mask, int(round(ex - ux * 8)), int(round(ey - uy * 8)), radius=8)


def sample_mask_disc(mask: np.ndarray, cx: int, cy: int, radius: int) -> int:
    y0, y1 = max(0, cy - radius), min(mask.shape[0], cy + radius + 1)
    x0, x1 = max(0, cx - radius), min(mask.shape[1], cx + radius + 1)
    if y1 <= y0 or x1 <= x0:
        return 0
    yy, xx = np.ogrid[y0:y1, x0:x1]
    disc = (xx - cx) ** 2 + (yy - cy) ** 2 <= radius**2
    return int(mask[y0:y1, x0:x1][disc].sum())


def estimate_stroke_color(mask: np.ndarray, image: Image.Image | None) -> str:
    if image is None or not mask.any():
        return "#333333"
    pixels = np.array(image.convert("RGB"))[mask]
    if len(pixels) == 0:
        return "#333333"
    rgb = np.median(pixels, axis=0).astype(int)
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def estimate_stroke_width(mask: np.ndarray, skeleton: np.ndarray) -> float:
    distance = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3)
    values = distance[skeleton]
    if values.size == 0:
        return 2.0
    return max(1.0, float(np.median(values) * 2.0))


def write_arrow_overlay(image_path: Path, candidates: list[dict[str, Any]], output_path: Path) -> None:
    with Image.open(image_path) as opened:
        image = opened.convert("RGB")
    draw = ImageDraw.Draw(image)
    for candidate in candidates:
        bbox = candidate.get("bbox")
        if valid_xywh(bbox):
            x, y, w, h = bbox
            draw.rectangle([x, y, x + w, y + h], outline="#ff6600", width=3)
            draw.text((x + 3, y + 3), arrow_overlay_label(candidate), fill="#ff6600", font=overlay_font())
        polyline = candidate.get("polyline")
        if isinstance(polyline, list) and len(polyline) >= 2:
            draw.line([tuple(point) for point in polyline], fill="#00aa66", width=2)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path)


def write_clean_mask_overlay(
    image_path: Path,
    run_dir: Path,
    candidates: list[dict[str, Any]],
    output_path: Path,
) -> None:
    with Image.open(image_path) as opened:
        base = opened.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for candidate in candidates:
        clean_rel = candidate.get("clean_mask_path")
        if not isinstance(clean_rel, str):
            continue
        clean_path = run_dir / clean_rel
        if not clean_path.is_file():
            continue
        mask = Image.open(clean_path).convert("L")
        tint = Image.new("RGBA", base.size, (255, 0, 160, 92))
        overlay.alpha_composite(Image.composite(tint, Image.new("RGBA", base.size, (0, 0, 0, 0)), mask))
        bbox = candidate.get("bbox")
        if valid_xywh(bbox):
            x, y, w, h = bbox
            draw.rectangle([x, y, x + w, y + h], outline=(255, 0, 160, 220), width=2)
            draw.text((x + 3, y + 3), arrow_overlay_label(candidate), fill=(255, 0, 160, 255), font=overlay_font())
    output_path.parent.mkdir(parents=True, exist_ok=True)
    Image.alpha_composite(base, overlay).convert("RGB").save(output_path)


def arrow_overlay_label(candidate: dict[str, Any]) -> str:
    arrow_id = str(candidate.get("arrow_id") or "")
    try:
        score = float(candidate.get("score"))
    except (TypeError, ValueError):
        return arrow_id
    return f"{arrow_id} {score:.2f}" if arrow_id else f"{score:.2f}"


def overlay_font() -> ImageFont.ImageFont:
    for path in ("/System/Library/Fonts/Helvetica.ttc",):
        if Path(path).exists():
            return ImageFont.truetype(path, 14)
    return ImageFont.load_default()


def failed_candidate(arrow_id: str, region: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "arrow_id": arrow_id,
        "bbox": xyxy_to_xywh(region.get("bbox")),
        "source_prompts": [str(region.get("prompt") or region.get("prompt_id") or "arrow")],
        "score": float(region.get("score", 0.0) or 0.0),
        "mask_path": region.get("mask_path"),
        "clean_mask_path": None,
        "polyline": [],
        "marker_start": False,
        "marker_end": False,
        "stroke": "#333333",
        "stroke_width": 2.0,
        "path_type": "unknown",
        "vectorization_status": "failed",
        "failure_reason": reason,
        "confidence": 0.2,
    }


def mask_bbox_xyxy(mask: np.ndarray) -> list[int]:
    ys, xs = np.where(mask)
    if len(xs) == 0 or len(ys) == 0:
        return [0, 0, 1, 1]
    return [int(xs.min()), int(ys.min()), int(xs.max() + 1), int(ys.max() + 1)]


def xyxy_to_xywh(bbox: Any) -> list[int]:
    if not isinstance(bbox, list) or len(bbox) != 4:
        return [0, 0, 1, 1]
    x1, y1, x2, y2 = [int(round(float(value))) for value in bbox]
    return [x1, y1, max(1, x2 - x1), max(1, y2 - y1)]


def valid_xywh(bbox: Any) -> bool:
    return (
        isinstance(bbox, list)
        and len(bbox) == 4
        and all(isinstance(value, int) for value in bbox)
        and bbox[2] > 0
        and bbox[3] > 0
    )


def xywh_overlap_ratio(inner: list[int], outer: list[int]) -> float:
    ix, iy, iw, ih = inner
    ox, oy, ow, oh = outer
    area = iw * ih
    if area <= 0:
        return 0.0
    x1, y1 = max(ix, ox), max(iy, oy)
    x2, y2 = min(ix + iw, ox + ow), min(iy + ih, oy + oh)
    return max(0, x2 - x1) * max(0, y2 - y1) / area


def zero_xywh(mask: np.ndarray, bbox: list[int], *, pad: int = 0) -> None:
    x, y, w, h = bbox
    x1 = max(0, x - pad)
    y1 = max(0, y - pad)
    x2 = min(mask.shape[1], x + w + pad)
    y2 = min(mask.shape[0], y + h + pad)
    mask[y1:y2, x1:x2] = False
