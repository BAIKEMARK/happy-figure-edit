#!/usr/bin/env python3
"""Happy Figure Edit Skill Expert MVP runner.

This runner builds the first verifiable artifact pipeline:
image -> evidence package -> baseline Run0 -> fallback SVG -> quality review.
The fallback SVG is evidence-only. PPTX export is deferred until package-run so
iteration stays focused on the final verified SVG.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

from .assets import (
    alpha_edge_fractions,
    edge_diff_values,
    evidence_source_path,
    materialize_element_assets,
    repair_crop_nobg_boundaries,
)
from .exporters.svg_pptx import convert_svg_to_editable_pptx


ASSET_AI_REVIEW_LIMIT = 10


@dataclass(frozen=True)
class ImageInfo:
    source: Path
    width: int
    height: int
    mode: str
    asset_name: str


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "asset-ai-review":
        parser = argparse.ArgumentParser(description="Prepare or write Asset Review top-10 AI/VLM decisions")
        parser.add_argument("command")
        parser.add_argument("--run-dir", required=True, help="Existing run directory with quality_report.json")
        parser.add_argument("--prepare", action="store_true", help="Write the top-10 contact sheet and request JSON")
        parser.add_argument("--decisions", required=False, help="AI/VLM decision JSON for the top asset tiles")
        parser.add_argument("--out", required=False, help="Output path; defaults to <run-dir>/asset_ai_review.json")
        args = parser.parse_args()
        run_dir = Path(args.run_dir).expanduser().resolve(strict=True)
        if args.prepare:
            request_path, contact_path, payload = prepare_asset_ai_review_request(run_dir)
            print(
                json.dumps(
                    {
                        "status": "ok",
                        "asset_ai_review_request": str(request_path),
                        "contact_sheet": str(contact_path),
                        "prepared_candidate_count": payload.get("prepared_candidate_count", 0),
                        "ignored_candidate_count": payload.get("ignored_candidate_count", 0),
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        if not args.decisions:
            parser.error("--decisions is required unless --prepare is used")
        review_path, payload = write_asset_ai_review_file(
            run_dir,
            Path(args.decisions).expanduser().resolve(strict=True),
            Path(args.out).expanduser().resolve() if args.out else None,
        )
        print(
            json.dumps(
                {
                    "status": "ok",
                    "asset_ai_review": str(review_path),
                    "reviewed_candidate_count": payload.get("reviewed_candidate_count", 0),
                    "ignored_candidate_count": payload.get("ignored_candidate_count", 0),
                },
                ensure_ascii=False,
            )
        )
        return 0

    if len(sys.argv) > 1 and sys.argv[1] == "package-run":
        parser = argparse.ArgumentParser(description="Package a Happy Figure Edit run for delivery")
        parser.add_argument("command")
        parser.add_argument("--run-dir", required=True, help="Existing run directory")
        parser.add_argument("--out-dir", required=True, help="Delivery directory")
        parser.add_argument("--basename", required=False, help="Deprecated; ignored to avoid duplicate output copies")
        args = parser.parse_args()
        manifest_path = package_run(
            Path(args.run_dir).expanduser().resolve(strict=True),
            Path(args.out_dir).expanduser().resolve(),
            args.basename,
        )
        print(json.dumps({"status": "ok", "manifest": str(manifest_path)}, ensure_ascii=False))
        return 0

    if len(sys.argv) > 1 and sys.argv[1] == "apply-response":
        parser = argparse.ArgumentParser(description="Apply a Happy Figure Edit Expert response")
        parser.add_argument("command")
        parser.add_argument("--run-dir", required=True, help="Existing run directory")
        parser.add_argument("--response", required=True, help="Expert response JSON path")
        args = parser.parse_args()
        status_path = apply_expert_response(
            Path(args.run_dir).expanduser().resolve(strict=True),
            Path(args.response).expanduser().resolve(strict=True),
        )
        print(json.dumps({"status": "ok", "run": str(status_path)}, ensure_ascii=False))
        return 0

    parser = argparse.ArgumentParser(description="Run Happy Figure Edit Skill Expert MVP")
    parser.add_argument("--image", required=True, help="Input image path")
    parser.add_argument("--out-dir", required=True, help="Output run directory")
    args = parser.parse_args()

    image_path = Path(args.image).expanduser().resolve(strict=True)
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    info = inspect_image(image_path)
    asset_path = copy_input_asset(info, out_dir)
    evidence_path = write_evidence(info, out_dir, asset_path)
    analysis_path = write_baseline_analysis(info, out_dir)
    element_overlay_path = write_element_overlay(out_dir, read_json(analysis_path))
    svg_path = write_fallback_svg(info, out_dir, asset_path)
    quality_path = write_quality_report(out_dir, read_json(analysis_path))
    status_path = write_status(
        out_dir,
        {
            "evidence": evidence_path,
            "element_overlay": element_overlay_path,
            "element_analysis": analysis_path,
            "svg": svg_path,
            "quality_report": quality_path,
        },
    )

    print(json.dumps({"status": "ok", "run": str(status_path)}, ensure_ascii=False))
    return 0


def inspect_image(path: Path) -> ImageInfo:
    with Image.open(path) as image:
        width, height = image.size
        mode = image.mode
    return ImageInfo(
        source=path,
        width=width,
        height=height,
        mode=mode,
        asset_name=safe_asset_name(path),
    )


def safe_asset_name(path: Path) -> str:
    stem = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in path.stem)
    suffix = path.suffix.lower() or ".png"
    return f"{stem}{suffix}"


def copy_input_asset(info: ImageInfo, out_dir: Path) -> Path:
    assets_dir = out_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    target = assets_dir / info.asset_name
    shutil.copy2(info.source, target)
    return target


def overlay_font(size: int) -> ImageFont.ImageFont:
    for candidate in (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Helvetica.ttf",
        "/System/Library/Fonts/PingFang.ttc",
    ):
        path = Path(candidate)
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def draw_overlay_label(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    label: str,
    font: ImageFont.ImageFont,
    *,
    color: tuple[int, int, int, int],
) -> None:
    text_box = draw.textbbox((0, 0), label, font=font)
    pad_x = 6
    pad_y = 4
    x = int(round(xy[0]))
    y = int(round(xy[1]))
    w = text_box[2] - text_box[0] + pad_x * 2
    h = text_box[3] - text_box[1] + pad_y * 2
    draw.rectangle([x, y, x + w, y + h], fill=color)
    draw.text((x + pad_x, y + pad_y), label, fill=(255, 255, 255, 255), font=font)


def write_evidence(info: ImageInfo, out_dir: Path, asset_path: Path) -> Path:
    path = out_dir / "evidence.json"
    payload: dict[str, Any] = {
        "schema": "happyfigure.edit.skill_evidence.v1",
        "mode": "expert_mvp",
        "image": {
            "source": str(info.source),
            "width": info.width,
            "height": info.height,
            "mode": info.mode,
        },
        "artifacts": {
            "input_asset": rel(out_dir, asset_path),
        },
        "candidate_table": [
            {
                "box_id": "B001",
                "bbox": [0, 0, info.width, info.height],
                "kind": "image",
                "baseline_asset_strategy": "crop",
                "reason": "MVP baseline preserves the source image as one exact crop before Expert reconstruction.",
            }
        ],
    }
    write_json(path, payload)
    return path


def write_element_overlay(out_dir: Path, analysis: dict[str, Any]) -> Path:
    path = out_dir / "element_overlay.png"
    evidence = read_json(out_dir / "evidence.json")
    artifacts = evidence.get("artifacts")
    if not isinstance(artifacts, dict) or not isinstance(artifacts.get("input_asset"), str):
        raise ValueError("evidence.json must contain artifacts.input_asset")
    image_path = out_dir / artifacts["input_asset"]
    with Image.open(image_path) as image:
        canvas = image.convert("RGBA")

    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    font = overlay_font(18)
    width, height = canvas.size
    line_width = max(2, min(width, height) // 500)
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        elements = []

    def _overlay_z_order(element: dict[str, Any]) -> tuple[int, int]:
        # Draw broad structural boxes first so crop/crop_nobg icon frames stay on top.
        strategy = element.get("asset_strategy")
        kind = element.get("kind")
        if strategy in ("crop", "crop_nobg"):
            layer = 2
        elif kind == "text":
            layer = 1
        else:
            layer = 0
        bbox = element.get("bbox")
        area = 0
        if (
            isinstance(bbox, list)
            and len(bbox) == 4
            and all(isinstance(v, int) for v in bbox)
        ):
            area = bbox[2] * bbox[3]
        # Within the same layer, draw larger boxes first so smaller ones stay on top.
        return (layer, -area)

    ordered_elements = sorted(
        (element for element in elements if isinstance(element, dict)),
        key=_overlay_z_order,
    )

    for element in ordered_elements:
        if not isinstance(element, dict):
            continue
        bbox = element.get("bbox")
        if not (
            isinstance(bbox, list)
            and len(bbox) == 4
            and all(isinstance(value, int) for value in bbox)
        ):
            continue
        x, y, w, h = bbox
        color = element_overlay_color(element)
        xy = [x, y, x + w, y + h]
        draw.rectangle(xy, outline=color[:3] + (235,), width=line_width, fill=color[:3] + (26,))
        box_id = str(element.get("box_id") or "?")
        kind = str(element.get("kind") or "element")
        strategy = str(element.get("asset_strategy") or "")
        label = f"{box_id} {kind} {strategy}".strip()
        label_y = y - 28 if y >= 28 else y + 4
        draw_overlay_label(draw, (x + 4, label_y), label, font, color=color[:3] + (230,))
        draw_ocr_boundary_risk_overlay(draw, element, line_width, font)

    draw_overlay_label(
        draw,
        (12, 12),
        f"element overlay | {len(elements)} boxes",
        font,
        color=(17, 24, 39, 230),
    )
    Image.alpha_composite(canvas, layer).save(path)
    return path


def element_overlay_color(element: dict[str, Any]) -> tuple[int, int, int, int]:
    strategy = element.get("asset_strategy")
    if strategy == "crop":
        return (147, 51, 234, 255)
    if strategy == "crop_nobg":
        return (245, 158, 11, 255)
    kind = element.get("kind")
    if kind == "text":
        return (37, 99, 235, 255)
    if kind == "container":
        return (16, 185, 129, 255)
    return (34, 197, 94, 255)


def draw_ocr_boundary_risk_overlay(
    draw: ImageDraw.ImageDraw,
    element: dict[str, Any],
    line_width: int,
    font: ImageFont.ImageFont,
) -> None:
    if not element_has_ocr_boundary_risk(element):
        return
    bbox = element.get("bbox")
    if not valid_bbox_xywh(bbox):
        return
    x, y, w, h = bbox
    risk_color = (239, 68, 68, 255)
    draw.rectangle([x, y, x + w, y + h], outline=risk_color, width=max(line_width + 2, 4))
    draw_overlay_label(
        draw,
        (x + 4, y + 4),
        "OCR_RISK",
        font,
        color=(239, 68, 68, 235),
    )
    for text_bbox in ocr_boundary_text_bboxes(element):
        tx1, ty1, tx2, ty2 = text_bbox
        draw.rectangle([tx1, ty1, tx2, ty2], outline=risk_color, width=max(line_width + 1, 3))


def element_has_ocr_boundary_risk(element: dict[str, Any]) -> bool:
    risk = element.get("ocr_text_risk")
    if not isinstance(risk, dict):
        return False
    risks = risk.get("risks")
    return isinstance(risks, list) and "text_crosses_icon_boundary" in risks


def ocr_boundary_text_bboxes(element: dict[str, Any]) -> list[list[int]]:
    risk = element.get("ocr_text_risk")
    if not isinstance(risk, dict):
        return []
    regions = risk.get("text_regions")
    if not isinstance(regions, list):
        return []
    bboxes: list[list[int]] = []
    for region in regions:
        if not isinstance(region, dict) or region.get("placement") != "crosses_icon_boundary":
            continue
        bbox = region.get("bbox")
        if (
            isinstance(bbox, list)
            and len(bbox) == 4
            and all(isinstance(value, int) for value in bbox)
        ):
            bboxes.append(bbox)
    return bboxes


def valid_bbox_xywh(bbox: Any) -> bool:
    return (
        isinstance(bbox, list)
        and len(bbox) == 4
        and all(isinstance(value, int) for value in bbox)
        and bbox[2] > 0
        and bbox[3] > 0
    )


def write_baseline_analysis(info: ImageInfo, out_dir: Path) -> Path:
    path = out_dir / "element_analysis.json"
    payload: dict[str, Any] = {
        "schema": "happyfigure.edit.element_analysis.v1",
        "source": "skill_expert_mvp_baseline",
        "canvas": {"width": info.width, "height": info.height},
        "strategy_summary": "Conservative MVP baseline: preserve the full image as one crop until Expert reconstruction replaces it with editable SVG primitives.",
        "elements": [
            {
                "box_id": "B001",
                "source_candidate_ids": ["B001"],
                "bbox": [0, 0, info.width, info.height],
                "kind": "image",
                "asset_strategy": "crop",
                "confidence": "high",
                "reason": "The fallback artifact must preserve visual fidelity before model-driven decomposition is available.",
                "evidence": ["Original image covers the full canvas."],
            }
        ],
        "review": {"status": "none", "notable_adjustments": []},
    }
    write_json(path, payload)
    return path


def write_fallback_svg(info: ImageInfo, out_dir: Path, asset_path: Path) -> Path:
    path = out_dir / "output.svg"
    href = rel(out_dir, asset_path)
    text = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{info.width}" height="{info.height}" viewBox="0 0 {info.width} {info.height}">
  <title>Happy Figure Edit Expert MVP fallback</title>
  <image href="{escape(href)}" x="0" y="0" width="{info.width}" height="{info.height}" preserveAspectRatio="none" data-box-id="B001" data-asset-strategy="crop"/>
</svg>
"""
    path.write_text(text, encoding="utf-8")
    return path


def apply_expert_response(out_dir: Path, response_path: Path) -> Path:
    evidence = read_json(out_dir / "evidence.json")
    image = evidence.get("image")
    if not isinstance(image, dict):
        raise ValueError("evidence.json must contain image metadata")
    width = require_int(image.get("width"), "evidence.image.width")
    height = require_int(image.get("height"), "evidence.image.height")

    response = read_json(response_path)
    if response.get("schema") != "happyfigure.edit.expert_response.v1":
        raise ValueError(f"Unexpected expert response schema: {response.get('schema')!r}")
    analysis = normalize_element_analysis_shape(response.get("element_analysis"), width, height)
    if not isinstance(analysis, dict):
        raise ValueError("expert response must contain element_analysis object")
    response["element_analysis"] = analysis
    merge_sam3_icon_crops(out_dir, response, analysis)
    merge_arrow_candidates(out_dir, response, analysis)
    validate_element_analysis(analysis, width, height)
    validate_ocr_text_references(out_dir, analysis)
    validate_arrow_candidate_references(out_dir, analysis)
    validate_asset_strategy_policy(response, analysis)
    svg = response.get("svg")
    if not isinstance(svg, str) or not svg.strip():
        raise ValueError("expert response must contain non-empty svg string")
    svg = normalize_svg_canvas_root(svg, width, height)
    response["svg"] = svg
    generated_assets_path = materialize_element_assets(out_dir, analysis)
    svg, inserted_asset_refs = ensure_svg_crop_asset_refs(svg, out_dir, analysis)
    svg, inserted_arrow_refs = ensure_svg_arrow_candidate_refs(svg, out_dir, analysis)
    if inserted_asset_refs:
        response["svg"] = svg
        notes = response.setdefault("notes", [])
        if isinstance(notes, list):
            notes.append(
                f"Auto-inserted {len(inserted_asset_refs)} missing crop asset image reference(s)."
            )
    if inserted_arrow_refs:
        response["svg"] = svg
        notes = response.setdefault("notes", [])
        if isinstance(notes, list):
            notes.append(f"Auto-inserted {len(inserted_arrow_refs)} arrow candidate SVG element(s).")
    validate_svg(svg, out_dir, width, height)

    analysis_path = out_dir / "element_analysis.json"
    svg_path = out_dir / "output.svg"
    write_json(analysis_path, analysis)
    svg_path.write_text(svg.strip() + "\n", encoding="utf-8")
    element_overlay_path = write_element_overlay(out_dir, analysis)
    quality_path = write_quality_report(out_dir, analysis)
    repair_path = repair_crop_nobg_boundaries(out_dir, response, analysis, svg, validate_svg=validate_svg)
    if repair_path is not None:
        analysis = response["element_analysis"]
        svg = response["svg"]
        write_json(analysis_path, analysis)
        svg_path.write_text(svg.strip() + "\n", encoding="utf-8")
        element_overlay_path = write_element_overlay(out_dir, analysis)
        quality_path = write_quality_report(out_dir, analysis)
    response_rel_path = ensure_response_copy(out_dir, response_path)
    response_rel_path.write_text(json.dumps(response, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    outputs = {
        "evidence": out_dir / "evidence.json",
        "element_overlay": element_overlay_path,
        "element_analysis": analysis_path,
        "svg": svg_path,
        "quality_report": quality_path,
    }
    if generated_assets_path is not None:
        outputs["generated_assets"] = generated_assets_path
    text_cleanup_path = out_dir / "text_cleanup_report.json"
    if text_cleanup_path.is_file():
        outputs["text_cleanup_report"] = text_cleanup_path
    if repair_path is not None:
        outputs["crop_repair_report"] = repair_path

    return write_status(
        out_dir,
        outputs,
        mode="expert_applied",
        expert_response=response_rel_path,
        notes=["Expert response applied after local validation."],
    )


def normalize_element_analysis_shape(value: Any, width: int, height: int) -> Any:
    if isinstance(value, dict):
        if value.get("schema") == "happyfigure.edit.element_analysis.v1" and isinstance(value.get("elements"), list):
            if not isinstance(value.get("canvas"), dict):
                value["canvas"] = {"width": width, "height": height}
                value.setdefault("source", "model_response_normalized")
                value.setdefault(
                    "strategy_summary",
                    "Model returned element_analysis without canvas; HFE filled the standard envelope.",
                )
                value.setdefault(
                    "review",
                    {
                        "status": "normalized",
                        "notable_adjustments": ["Filled missing element_analysis.canvas from evidence image dimensions."],
                    },
                )
        return value
    if not isinstance(value, list):
        return value
    return {
        "schema": "happyfigure.edit.element_analysis.v1",
        "source": "model_response_normalized",
        "canvas": {"width": width, "height": height},
        "strategy_summary": "Model returned element_analysis as a bare elements list; HFE wrapped it in the standard object shape.",
        "elements": value,
        "review": {
            "status": "normalized",
            "notable_adjustments": ["Wrapped bare element_analysis list as element_analysis.elements."],
        },
    }


def merge_sam3_icon_crops(out_dir: Path, response: dict[str, Any], analysis: dict[str, Any]) -> int:
    path = out_dir / "sam3" / "sam_icon_crops.json"
    sam_elements = read_sam_icon_candidates(out_dir)
    if sam_elements is None:
        raise FileNotFoundError(
            "apply-response requires SAM3 icon detection results before expert reconstruction: "
            "missing candidates.json sam_icons. Run `hfe segment-icons --run-dir <run-dir> "
            "--prompts icon` and `hfe summarize-candidates --run-dir <run-dir>` first."
        )
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        raise ValueError("element_analysis.elements must be a list before SAM3 icon merge")
    text_risks = read_sam3_icon_text_risks(out_dir)
    sam_by_id: dict[str, dict[str, Any]] = {}
    for index, element in enumerate(sam_elements):
        if not isinstance(element, dict):
            raise ValueError(f"sam_icon_crops element {index} must be an object")
        box_id = element.get("box_id")
        if not isinstance(box_id, str) or not box_id:
            raise ValueError(f"sam_icon_crops element {index} must contain box_id")
        sam_by_id[box_id] = element
    existing_ids = {
        element.get("box_id")
        for element in elements
        if isinstance(element, dict) and isinstance(element.get("box_id"), str)
    }
    reviewed_overrides = 0
    for element in elements:
        if not isinstance(element, dict):
            continue
        box_id = element.get("box_id")
        if not isinstance(box_id, str) or box_id not in sam_by_id:
            continue
        if apply_sam3_metadata_to_existing_element(element, sam_by_id[box_id], text_risks.get(box_id)):
            reviewed_overrides += 1

    merged = 0
    for index, element in enumerate(sam_elements):
        box_id = element.get("box_id")
        if box_id in existing_ids:
            continue
        candidate = dict(element)
        candidate.setdefault("kind", "icon")
        candidate.setdefault("asset_strategy", "crop_nobg")
        candidate.setdefault("source", "sam3")
        candidate.setdefault("locked_by", "sam3")
        candidate.setdefault("review_policy", "preserve_bbox")
        candidate.setdefault("reason", "SAM3 detected icon; keep as cropped image asset.")
        if box_id in text_risks:
            candidate["ocr_text_risk"] = text_risks[box_id]
        if candidate.get("kind") != "icon":
            continue
        if candidate.get("asset_strategy") != "crop_nobg":
            raise ValueError(f"SAM3 icon candidate {box_id} must use asset_strategy='crop_nobg'")
        elements.append(candidate)
        existing_ids.add(box_id)
        merged += 1
    if merged or reviewed_overrides:
        notes = response.setdefault("notes", [])
        if isinstance(notes, list):
            if merged:
                notes.append("Merged {count} SAM3 icon crop candidate(s) from candidates.json.".format(count=merged))
            if reviewed_overrides:
                notes.append(f"Applied {reviewed_overrides} AI/VLM-reviewed SAM3 bbox override(s).")
    return merged


def read_sam_icon_candidates(out_dir: Path) -> list[dict[str, Any]] | None:
    candidate_rows = read_candidates_section(out_dir, "sam_icons")
    if candidate_rows is not None:
        return candidate_rows
    path = out_dir / "sam3" / "sam_icon_crops.json"
    if not path.is_file():
        return None
    payload = read_json(path)
    if payload.get("schema") != "happyfigure.edit.sam3_icon_crops.v1":
        raise ValueError(f"Unexpected SAM3 icon crops schema: {payload.get('schema')!r}")
    rows = payload.get("elements")
    if not isinstance(rows, list):
        raise ValueError("sam_icon_crops.json elements must be a list")
    return [row for row in rows if isinstance(row, dict)]


def read_candidates_section(out_dir: Path, key: str) -> list[dict[str, Any]] | None:
    path = out_dir / "candidates.json"
    if not path.is_file():
        return None
    payload = read_json(path)
    if payload.get("schema") != "happyfigure.edit.candidates.v1":
        raise ValueError(f"Unexpected candidates schema: {payload.get('schema')!r}")
    rows = payload.get(key)
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def keyed_candidate_rows(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        row_id = row.get(key)
        if isinstance(row_id, str) and row_id:
            result[row_id] = row
    return result


def apply_sam3_metadata_to_existing_element(
    element: dict[str, Any],
    sam_element: dict[str, Any],
    text_risk: dict[str, Any] | None,
) -> bool:
    box_id = element.get("box_id")
    element.setdefault("kind", "icon")
    element.setdefault("asset_strategy", "crop_nobg")
    if element.get("asset_strategy") != "crop_nobg":
        raise ValueError(f"SAM3 icon override {box_id} must use asset_strategy='crop_nobg'")
    sam_bbox = sam_element.get("bbox")
    current_bbox = element.get("bbox")
    if not (
        isinstance(sam_bbox, list)
        and len(sam_bbox) == 4
        and all(isinstance(value, int) for value in sam_bbox)
    ):
        return False
    if text_risk is not None:
        element["ocr_text_risk"] = text_risk
    element.setdefault("sam3_region_id", sam_element.get("sam3_region_id"))
    element.setdefault("score", sam_element.get("score"))
    if current_bbox == sam_bbox:
        element.setdefault("source", "sam3")
        element.setdefault("locked_by", "sam3")
        element.setdefault("review_policy", "preserve_bbox")
        return False
    element["source"] = "sam3_ai_review"
    element["locked_by"] = "ai_review"
    element["review_policy"] = "ai_reviewed_sam3_override"
    element["original_sam3_bbox"] = sam_bbox
    element.setdefault("reason", "AI/VLM reviewed and adjusted a clearly wrong SAM3 bbox.")
    return True


def read_sam3_icon_text_risks(out_dir: Path) -> dict[str, dict[str, Any]]:
    candidate_rows = read_candidates_section(out_dir, "risk_items")
    if candidate_rows is not None:
        risks: dict[str, dict[str, Any]] = {}
        for row in candidate_rows:
            box_id = row.get("box_id")
            if isinstance(box_id, str) and box_id:
                risks[box_id] = row
        return risks
    path = out_dir / "sam3" / "sam_icon_text_risks.json"
    if not path.is_file():
        return {}
    payload = read_json(path)
    if payload.get("schema") != "happyfigure.edit.sam3_icon_text_risks.v1":
        raise ValueError(f"Unexpected SAM3 icon text risks schema: {payload.get('schema')!r}")
    rows = payload.get("elements")
    if not isinstance(rows, list):
        raise ValueError("sam_icon_text_risks.json elements must be a list")
    risks: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"sam_icon_text_risks element {index} must be an object")
        box_id = row.get("box_id")
        if isinstance(box_id, str) and box_id:
            risks[box_id] = row
    return risks


def merge_arrow_candidates(out_dir: Path, response: dict[str, Any], analysis: dict[str, Any]) -> int:
    candidates = read_arrow_candidates(out_dir)
    if not candidates:
        return 0
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        raise ValueError("element_analysis.elements must be a list before arrow candidate merge")
    existing_source_ids = {
        source_id
        for element in elements
        if isinstance(element, dict)
        for source_ids in [element.get("source_candidate_ids")]
        if isinstance(source_ids, list)
        for source_id in source_ids
        if isinstance(source_id, str)
    }
    existing_box_ids = {
        element.get("box_id")
        for element in elements
        if isinstance(element, dict) and isinstance(element.get("box_id"), str)
    }
    existing_arrow_bboxes = existing_svg_arrow_bboxes(elements)
    draw_plan: list[dict[str, Any]] = []
    merged = 0
    for arrow_id, candidate in sorted(candidates.items()):
        if arrow_id in existing_source_ids:
            draw_plan.append(arrow_draw_plan_row(candidate, status="already_referenced"))
            continue
        bbox = candidate.get("bbox")
        if not valid_bbox_xywh(bbox):
            draw_plan.append(arrow_draw_plan_row(candidate, status="skipped", reason="invalid_bbox"))
            continue
        if overlaps_existing_svg_arrow(bbox, existing_arrow_bboxes):
            draw_plan.append(arrow_draw_plan_row(candidate, status="already_covered", reason="overlaps_existing_svg_arrow"))
            continue
        box_id = auto_arrow_box_id(arrow_id, existing_box_ids)
        strategy = arrow_candidate_asset_strategy(candidate)
        elements.append(
            {
                "box_id": box_id,
                "source_candidate_ids": [arrow_id],
                "bbox": bbox,
                "kind": "arrow",
                "asset_strategy": strategy,
                "confidence": "medium",
                "source": "arrow_candidate",
                "locked_by": "arrow_candidate",
                "review_policy": "auto_merge_sam3_arrow_candidate",
                "reason": arrow_candidate_merge_reason(candidate, strategy),
                "evidence": [arrow_id],
                "score": candidate.get("score"),
                "candidate_confidence": candidate.get("confidence"),
            }
        )
        existing_source_ids.add(arrow_id)
        existing_box_ids.add(box_id)
        if strategy == "svg_self_draw":
            existing_arrow_bboxes.append(bbox)
        draw_plan.append(arrow_draw_plan_row(candidate, status="auto_merged", strategy=strategy, box_id=box_id))
        merged += 1
    write_arrow_draw_plan(out_dir, draw_plan)
    if merged:
        notes = response.setdefault("notes", [])
        if isinstance(notes, list):
            notes.append(f"Auto-merged {merged} SAM3 arrow candidate(s) from candidates.json.")
    return merged


def arrow_candidate_asset_strategy(candidate: dict[str, Any]) -> str:
    return "crop_nobg"


def arrow_candidate_has_svg_geometry(candidate: dict[str, Any]) -> bool:
    if candidate.get("vectorization_status") != "ok":
        return False
    polyline = candidate.get("polyline")
    if not isinstance(polyline, list) or len(polyline) < 2:
        return False
    return all(isinstance(point, list) and len(point) == 2 for point in polyline)


def arrow_candidate_merge_reason(candidate: dict[str, Any], strategy: str) -> str:
    return "SAM3 detected arrow/line/connector; HFE preserves the original arrow trajectory as a masked crop asset."


def write_arrow_draw_plan(out_dir: Path, rows: list[dict[str, Any]]) -> Path:
    path = out_dir / "arrows" / "arrow_draw_plan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(
        path,
        {
            "schema": "happyfigure.edit.arrow_draw_plan.v1",
            "source": "candidates.json",
            "policy": "draw_every_sam3_arrow_candidate; preserve original arrow trajectory with SAM-mask-backed crop_nobg assets",
            "candidates": rows,
        },
    )
    return path


def arrow_draw_plan_row(
    candidate: dict[str, Any],
    *,
    status: str,
    strategy: str | None = None,
    box_id: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    row = minimal_arrow_candidate_row(candidate)
    row["status"] = status
    if strategy is not None:
        row["asset_strategy"] = strategy
    if box_id is not None:
        row["box_id"] = box_id
    if reason is not None:
        row["reason"] = reason
    return row


def existing_svg_arrow_bboxes(elements: list[Any]) -> list[list[int]]:
    bboxes: list[list[int]] = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        if str(element.get("kind") or "").lower() not in {"arrow", "line", "connector"}:
            continue
        if element.get("asset_strategy") != "svg_self_draw":
            continue
        bbox = element.get("bbox")
        if valid_bbox_xywh(bbox):
            bboxes.append(bbox)
    return bboxes


def overlaps_existing_svg_arrow(candidate_bbox: list[int], existing_bboxes: list[list[int]]) -> bool:
    return any(
        xywh_overlap_ratio(candidate_bbox, existing_bbox) >= 0.65
        or xywh_overlap_ratio(existing_bbox, candidate_bbox) >= 0.65
        for existing_bbox in existing_bboxes
    )


def auto_arrow_box_id(arrow_id: str, existing_box_ids: set[Any]) -> str:
    base = f"AUTO_{arrow_id}"
    if base not in existing_box_ids:
        return base
    index = 2
    while f"{base}_{index}" in existing_box_ids:
        index += 1
    return f"{base}_{index}"


def validate_ocr_text_references(out_dir: Path, analysis: dict[str, Any]) -> None:
    referenced = sorted(ocr_text_candidate_ids_from_analysis(analysis))
    if not referenced:
        return
    spans = read_ocr_text_spans(out_dir)
    if not spans:
        raise FileNotFoundError(
            "expert response references OCR text candidates, but candidates.json has no OCR text spans. "
            "Run `hfe detect-text --run-dir <run-dir>` and `hfe summarize-candidates --run-dir <run-dir>` before apply."
        )
    missing = [text_id for text_id in referenced if text_id not in spans]
    if missing:
        raise ValueError(f"Unknown OCR text candidate reference(s): {', '.join(missing)}")


def validate_arrow_candidate_references(out_dir: Path, analysis: dict[str, Any]) -> None:
    referenced = sorted(arrow_candidate_ids_from_analysis(analysis))
    if not referenced:
        return
    candidates = read_arrow_candidates(out_dir)
    if not candidates:
        raise FileNotFoundError(
            "expert response references arrow candidates, but candidates.json has no arrow candidates. "
            "Run `hfe detect-arrows --run-dir <run-dir>` and `hfe summarize-candidates --run-dir <run-dir>` before apply."
        )
    missing = [arrow_id for arrow_id in referenced if arrow_id not in candidates]
    if missing:
        raise ValueError(f"Unknown arrow candidate reference(s): {', '.join(missing)}")


def read_arrow_candidates(out_dir: Path) -> dict[str, dict[str, Any]]:
    candidate_rows = read_candidates_section(out_dir, "arrow_candidates")
    if candidate_rows is not None:
        return keyed_candidate_rows(candidate_rows, "arrow_id")
    path = out_dir / "arrows" / "arrow_candidates.json"
    if not path.is_file():
        return {}
    payload = read_json(path)
    if payload.get("schema") != "happyfigure.edit.arrow_candidates.v1":
        raise ValueError(f"Unexpected arrow candidates schema: {payload.get('schema')!r}")
    rows = payload.get("candidates")
    if not isinstance(rows, list):
        raise ValueError("arrows/arrow_candidates.json candidates must be a list")
    candidates: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"arrow candidate {index} must be an object")
        arrow_id = row.get("arrow_id")
        if not isinstance(arrow_id, str) or not arrow_id:
            raise ValueError(f"arrow candidate {index} must contain arrow_id")
        candidates[arrow_id] = row
    return candidates


def read_ocr_text_spans(out_dir: Path) -> dict[str, dict[str, Any]]:
    candidate_rows = read_candidates_section(out_dir, "ocr_text_spans")
    if candidate_rows is not None:
        return keyed_candidate_rows(candidate_rows, "text_id")
    path = out_dir / "ocr" / "text_spans.json"
    if not path.is_file():
        return {}
    payload = read_json(path)
    if payload.get("schema") != "happyfigure.edit.ocr_text_spans.v1":
        raise ValueError(f"Unexpected OCR text spans schema: {payload.get('schema')!r}")
    rows = payload.get("spans")
    if not isinstance(rows, list):
        raise ValueError("ocr/text_spans.json spans must be a list")
    spans: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"ocr text span {index} must be an object")
        text_id = row.get("text_id")
        if not isinstance(text_id, str) or not text_id:
            raise ValueError(f"ocr text span {index} must contain text_id")
        spans[text_id] = row
    return spans


def ocr_text_candidate_ids_from_analysis(analysis: dict[str, Any]) -> set[str]:
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        return set()
    ids: set[str] = set()
    for element in elements:
        if not isinstance(element, dict):
            continue
        source_ids = element.get("source_candidate_ids")
        if not isinstance(source_ids, list):
            continue
        for source_id in source_ids:
            if isinstance(source_id, str) and source_id.startswith("TXT_"):
                ids.add(source_id)
    return ids


def arrow_candidate_ids_from_analysis(analysis: dict[str, Any]) -> set[str]:
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        return set()
    ids: set[str] = set()
    for element in elements:
        if not isinstance(element, dict):
            continue
        source_ids = element.get("source_candidate_ids")
        if not isinstance(source_ids, list):
            continue
        for source_id in source_ids:
            if isinstance(source_id, str) and source_id.startswith("ARR_"):
                ids.add(source_id)
    return ids


def package_run(run_dir: Path, out_dir: Path, basename: str | None = None) -> Path:
    pptx_path = ensure_final_pptx(run_dir)
    figma_paths = ensure_figma_delivery(run_dir)
    refresh_packaged_run_status(run_dir, pptx_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    remove_stale_work_only_delivery_files(out_dir)
    copied: list[str] = []
    for filename in [
        "run.json",
        "output.svg",
        "output.pptx",
        "element_overlay.png",
        "rendered.png",
        "diff.png",
    ]:
        source = run_dir / filename
        if source.is_file():
            shutil.copy2(source, out_dir / filename)
            copied.append(filename)
    assets_source = run_dir / "assets"
    if assets_source.is_dir():
        shutil.copytree(assets_source, out_dir / "assets", dirs_exist_ok=True)
        copied.extend(str(path.relative_to(run_dir)) for path in sorted(assets_source.glob("**/*")) if path.is_file())
    figma_source = run_dir / "figma"
    if figma_source.is_dir():
        shutil.copytree(figma_source, out_dir / "figma", dirs_exist_ok=True)
        copied.extend(str(path.relative_to(run_dir)) for path in sorted(figma_source.glob("**/*")) if path.is_file())
    report_path = write_report(out_dir, data_dir=run_dir)
    copied.append(report_path.name)
    details_path = out_dir / "report_details.txt"
    if details_path.is_file():
        copied.append(details_path.name)
    refs = report_relative_refs(out_dir / "report.html")
    missing_refs = [ref for ref in refs if not (out_dir / ref).exists()]
    manifest = {
        "schema": "happyfigure.edit.delivery_package.v1",
        "source_run": str(run_dir),
        "delivery_dir": str(out_dir),
        "copied": sorted(set(copied)),
        "report_refs": refs,
        "missing_report_refs": missing_refs,
    }
    manifest_path = out_dir / "delivery_manifest.json"
    write_json(manifest_path, manifest)
    if missing_refs:
        raise ValueError(f"delivery report has missing relative refs: {missing_refs}")
    return manifest_path


def remove_stale_work_only_delivery_files(out_dir: Path) -> None:
    for filename in [
        "quality_report.json",
        "quality_summary.txt",
        "asset_ai_review.json",
        "crop_repair_report.json",
        "generated_assets.json",
        "element_analysis.json",
        "expert_response.json",
        "output.trace.json",
        "run_status.json",
        "run_manifest.json",
    ]:
        path = out_dir / filename
        if path.is_file():
            path.unlink()
    stale_tiles = out_dir / "asset_review_tiles"
    if stale_tiles.is_dir():
        shutil.rmtree(stale_tiles)


def ensure_asset_review_gate_complete(run_dir: Path) -> None:
    review_path = run_dir / "asset_ai_review.json"
    if not review_path.is_file():
        raise ValueError(
            "package-run requires completed asset-ai-review first. Run "
            "`asset-ai-review --prepare`, review the contact sheet, then run "
            "`asset-ai-review --decisions ...` before packaging."
        )
    quality_path = run_dir / "quality_report.json"
    if not quality_path.is_file():
        raise ValueError("package-run requires quality_report.json from apply-response before packaging.")
    quality = read_json(quality_path)
    summary = quality.get("asset_ai_review_summary") if isinstance(quality, dict) else None
    if not isinstance(summary, dict) or summary.get("status") != "reviewed":
        raise ValueError("package-run requires asset-ai-review decisions to be applied to quality_report.json.")
    action_required = quality.get("asset_action_required")
    if isinstance(action_required, list) and action_required:
        raise ValueError("package-run blocked: asset_action_required is not empty. Fix those crops before packaging.")


def ensure_figma_delivery(run_dir: Path) -> dict[str, Path]:
    evidence = read_json(run_dir / "evidence.json")
    image = evidence.get("image") if isinstance(evidence.get("image"), dict) else {}
    width = require_int(image.get("width"), "evidence.image.width")
    height = require_int(image.get("height"), "evidence.image.height")
    analysis = read_json(run_dir / "element_analysis.json")
    validate_element_analysis(analysis, width, height)
    svg_path = run_dir / "output.svg"
    if not svg_path.is_file():
        raise ValueError(f"Cannot package Figma assets without final output.svg: {svg_path}")
    svg = svg_path.read_text(encoding="utf-8").strip()
    if not svg:
        raise ValueError(f"Cannot package Figma assets with empty output.svg: {svg_path}")
    validate_svg(svg, run_dir, width, height)

    figma_dir = run_dir / "figma"
    figma_dir.mkdir(parents=True, exist_ok=True)
    figma_svg = embed_svg_assets_as_data_uris(svg, run_dir)
    figma_svg = normalize_svg_for_figma(figma_svg)
    figma_svg_path = figma_dir / "output.figma.svg"
    figma_payload_path = figma_dir / "figma_payload.json"
    figma_svg_path.write_text(figma_svg + "\n", encoding="utf-8")
    write_json(
        figma_payload_path,
        {
            "schema": "happyfigure.edit.figma_payload.v1",
            "canvas": {"width": width, "height": height},
            "files": {
                "canonical_svg": "../output.svg",
                "figma_svg": "output.figma.svg",
                "assets_dir": "../assets",
            },
            "svg": svg,
            "figma_svg": figma_svg,
            "element_analysis": analysis,
            "assets": figma_payload_assets(svg, run_dir, analysis),
        },
    )
    return {"figma_svg": figma_svg_path, "figma_payload": figma_payload_path}


def normalize_svg_for_figma(svg: str) -> str:
    """Rewrite ElementTree-style ns0: prefixed SVG into default-namespace SVG.

    Figma's SVG importer requires <svg xmlns="..."> with unprefixed child
    element names (e.g. <rect>, <text>). ElementTree emits <ns0:svg
    xmlns:ns0="..."> with every child prefixed, which Figma rejects with
    "Unable to convert SVG". This normalizer strips the ns0 prefix.
    """
    svg = re.sub(r"\bxmlns:ns0=", "xmlns=", svg)
    svg = re.sub(r"(</?)ns0:", r"\1", svg)
    return svg


def embed_svg_assets_as_data_uris(svg: str, run_dir: Path) -> str:
    def replace(match: re.Match[str]) -> str:
        attr = match.group("attr")
        quote = match.group("quote")
        href = match.group("href")
        asset_path = run_dir / href
        if not asset_path.is_file():
            raise ValueError(f"Cannot embed missing SVG asset for Figma: {href}")
        data = base64.b64encode(asset_path.read_bytes()).decode("ascii")
        return f"{attr}={quote}data:{mime_type_for_asset(asset_path)};base64,{data}{quote}"

    return re.sub(
        r'(?P<attr>(?:href|xlink:href))=(?P<quote>["\'])(?P<href>assets/[^"\']+)(?P=quote)',
        replace,
        svg,
    )


def figma_payload_assets(svg: str, run_dir: Path, analysis: dict[str, Any]) -> dict[str, dict[str, Any]]:
    asset_refs = sorted(set(re.findall(r'(?:href|xlink:href)=["\'](assets/[^"\']+)["\']', svg)))
    by_path: dict[str, str] = {}
    for element in analysis.get("elements", []):
        if not isinstance(element, dict):
            continue
        box_id = element.get("box_id")
        if isinstance(box_id, str) and box_id:
            by_path[f"assets/{box_id}.png"] = box_id

    assets: dict[str, dict[str, Any]] = {}
    for href in asset_refs:
        asset_path = run_dir / href
        if not asset_path.is_file():
            raise ValueError(f"Cannot include missing Figma payload asset: {href}")
        key = by_path.get(href) or Path(href).stem
        assets[key] = {
            "path": f"../{href}",
            "mime_type": mime_type_for_asset(asset_path),
            "byte_size": asset_path.stat().st_size,
            "data_base64": base64.b64encode(asset_path.read_bytes()).decode("ascii"),
        }
    return assets


def mime_type_for_asset(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".gif":
        return "image/gif"
    if suffix == ".webp":
        return "image/webp"
    if suffix == ".svg":
        return "image/svg+xml"
    return "image/png"


def ensure_final_pptx(run_dir: Path) -> Path:
    evidence = read_json(run_dir / "evidence.json")
    image = evidence.get("image") if isinstance(evidence.get("image"), dict) else {}
    width = require_int(image.get("width"), "evidence.image.width")
    height = require_int(image.get("height"), "evidence.image.height")
    analysis = read_json(run_dir / "element_analysis.json")
    validate_element_analysis(analysis, width, height)
    svg_path = run_dir / "output.svg"
    if not svg_path.is_file():
        raise ValueError(f"Cannot package run without final output.svg: {svg_path}")
    svg = svg_path.read_text(encoding="utf-8").strip()
    if not svg:
        raise ValueError(f"Cannot package run with empty output.svg: {svg_path}")
    validate_svg(svg, run_dir, width, height)
    return write_editable_pptx_from_analysis(width, height, run_dir, analysis, svg)


def refresh_packaged_run_status(run_dir: Path, pptx_path: Path) -> Path:
    outputs = {
        "evidence": run_dir / "evidence.json",
        "element_overlay": run_dir / "element_overlay.png",
        "element_analysis": run_dir / "element_analysis.json",
        "svg": run_dir / "output.svg",
        "pptx": pptx_path,
        "pptx_trace": run_dir / "output.trace.json",
        "quality_report": run_dir / "quality_report.json",
    }
    optional_outputs = {
        "generated_assets": run_dir / "generated_assets.json",
        "crop_repair_report": run_dir / "crop_repair_report.json",
        "figma_svg": run_dir / "figma" / "output.figma.svg",
        "figma_payload": run_dir / "figma" / "figma_payload.json",
    }
    for key, path in optional_outputs.items():
        if path.is_file():
            outputs[key] = path
    expert_response = run_dir / "expert_response.json"
    return write_status(
        run_dir,
        outputs,
        mode="packaged",
        expert_response=expert_response if expert_response.is_file() else None,
        notes=["Final SVG verified and exported to editable PPTX during package-run."],
    )

def report_relative_refs(path: Path) -> list[str]:
    if not path.is_file():
        return []
    html = path.read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|data|href)="([^"]+)"', html)
    return [
        ref
        for ref in refs
        if not ref.startswith(("http://", "https://", "data:", "file://", "#"))
        and ".." not in Path(ref).parts
    ]


def validate_element_analysis(analysis: dict[str, Any], width: int, height: int) -> None:
    if analysis.get("schema") != "happyfigure.edit.element_analysis.v1":
        raise ValueError(f"Unexpected element analysis schema: {analysis.get('schema')!r}")
    canvas = analysis.get("canvas")
    if not isinstance(canvas, dict):
        raise ValueError("element_analysis.canvas must be an object")
    if canvas.get("width") != width or canvas.get("height") != height:
        raise ValueError("element_analysis canvas must match evidence image dimensions")
    elements = analysis.get("elements")
    if not isinstance(elements, list) or not elements:
        raise ValueError("element_analysis.elements must be a non-empty list")
    for index, element in enumerate(elements):
        if not isinstance(element, dict):
            raise ValueError(f"element {index} must be an object")
        box_id = element.get("box_id")
        if not isinstance(box_id, str) or not box_id:
            raise ValueError(f"element {index} must contain box_id")
        strategy = element.get("asset_strategy")
        if strategy not in {"svg_self_draw", "crop", "crop_nobg"}:
            raise ValueError(f"element {box_id} has invalid asset_strategy: {strategy!r}")
        bbox = element.get("bbox")
        if (
            not isinstance(bbox, list)
            or len(bbox) != 4
            or not all(isinstance(value, int) for value in bbox)
        ):
            raise ValueError(f"element {box_id} bbox must be four integers")
        x, y, w, h = bbox
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > width or y + h > height:
            raise ValueError(f"element {box_id} bbox is outside the canvas")


def validate_asset_strategy_policy(response: dict[str, Any], analysis: dict[str, Any]) -> None:
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        return
    icon_kinds = {"icon", "logo", "badge", "button", "avatar", "symbol", "glyph"}
    has_crop_nobg = any(
        isinstance(element, dict) and element.get("asset_strategy") == "crop_nobg"
        for element in elements
    )
    for element in elements:
        if not isinstance(element, dict):
            continue
        kind = str(element.get("kind") or "").lower()
        box_id = str(element.get("box_id") or "")
        if kind in icon_kinds and element.get("asset_strategy") == "svg_self_draw":
            raise ValueError(
                f"element {box_id} is kind={kind!r}; icons/logos/badges/buttons/avatars/symbols "
                "must use crop_nobg instead of simplified SVG line art"
            )
    corpus = json.dumps(
        {
            "strategy_summary": analysis.get("strategy_summary"),
            "review": analysis.get("review"),
            "elements": elements,
            "notes": response.get("notes"),
        },
        ensure_ascii=False,
    ).lower()
    mentions_icon_subject = any(
        token in corpus
        for token in [
            "icon",
            "icons",
            "logo",
            "logos",
            "badge",
            "badges",
            "avatar",
            "avatars",
            "symbol",
            "symbols",
            "small icons",
            "complex small",
            "图标",
            "徽标",
            "头像",
            "复杂小符号",
        ]
    )
    mentions_simplification = any(
        token in corpus
        for token in [
            "simplified",
            "simplify",
            "approx",
            "approximate",
            "hand-drawn reconstruction",
            "editable geometry",
            "line art",
            "简化",
            "近似",
            "线条",
        ]
    )
    if mentions_icon_subject and mentions_simplification and not has_crop_nobg:
        raise ValueError(
            "expert response says icon/logo/badge/avatar/symbol content was simplified, "
            "but no crop_nobg element was provided. Split those foreground objects into "
            "tight bbox crop_nobg elements and reference assets/<box_id>.png in the SVG."
        )


def ensure_svg_crop_asset_refs(svg: str, out_dir: Path, analysis: dict[str, Any]) -> tuple[str, list[str]]:
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        return svg, []
    existing_hrefs = svg_image_hrefs(svg)
    insertions: list[str] = []
    inserted_refs: list[str] = []
    for element in elements:
        if not isinstance(element, dict):
            continue
        strategy = element.get("asset_strategy")
        if strategy not in {"crop", "crop_nobg"}:
            continue
        box_id = str(element.get("box_id") or "").strip()
        bbox = element.get("bbox")
        if not box_id or not valid_bbox_xywh(bbox):
            continue
        href = f"assets/{safe_filename(box_id)}.png"
        if href in existing_hrefs:
            continue
        if not (out_dir / href).is_file():
            raise ValueError(f"crop asset for element {box_id} was not generated: {href}")
        x, y, width, height = bbox
        insertions.append(
            '<image '
            f'href="{svg_attr(href)}" '
            f'x="{x}" y="{y}" width="{width}" height="{height}" '
            'preserveAspectRatio="none" '
            f'data-box-id="{svg_attr(box_id)}" '
            f'data-asset-strategy="{svg_attr(str(strategy))}"/>'
        )
        inserted_refs.append(href)
        existing_hrefs.add(href)
    if not insertions:
        return svg, []
    closing = re.search(r"</svg\s*>\s*$", svg, flags=re.IGNORECASE)
    if not closing:
        raise ValueError("SVG root must contain a closing </svg> tag before crop assets can be inserted")
    updated = svg[: closing.start()] + "\n" + "\n".join(insertions) + "\n" + svg[closing.start() :]
    return updated, inserted_refs


def ensure_svg_arrow_candidate_refs(svg: str, out_dir: Path, analysis: dict[str, Any]) -> tuple[str, list[str]]:
    candidates = read_arrow_candidates(out_dir)
    if not candidates:
        return svg, []
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        return svg, []
    existing_ids = set(re.findall(r'data-arrow-candidate-id=["\']([^"\']+)["\']', svg))
    insertions: list[str] = []
    inserted: list[str] = []
    needs_marker = False
    for element in elements:
        if not isinstance(element, dict):
            continue
        if str(element.get("kind") or "").lower() not in {"arrow", "line", "connector"}:
            continue
        if element.get("asset_strategy") != "svg_self_draw":
            continue
        source_ids = element.get("source_candidate_ids")
        if not isinstance(source_ids, list):
            continue
        for source_id in source_ids:
            if not isinstance(source_id, str) or not source_id.startswith("ARR_") or source_id in existing_ids:
                continue
            candidate = candidates.get(source_id)
            if not candidate:
                continue
            arrow_svg = svg_arrow_element_from_candidate(source_id, candidate, str(element.get("box_id") or ""))
            if arrow_svg:
                insertions.append(arrow_svg)
                inserted.append(source_id)
                existing_ids.add(source_id)
                if "marker-" in arrow_svg:
                    needs_marker = True
    if not insertions:
        return svg, []
    closing = re.search(r"</svg\s*>\s*$", svg, flags=re.IGNORECASE)
    if not closing:
        raise ValueError("SVG root must contain a closing </svg> tag before arrow candidates can be inserted")
    defs = arrow_marker_defs() if needs_marker and "id=\"hfe-arrowhead\"" not in svg else ""
    block = "\n".join([defs, *insertions]) if defs else "\n".join(insertions)
    updated = svg[: closing.start()] + "\n" + block + "\n" + svg[closing.start() :]
    return updated, inserted


def svg_arrow_element_from_candidate(arrow_id: str, candidate: dict[str, Any], box_id: str) -> str | None:
    points = arrow_points_from_candidate(candidate)
    if len(points) < 2:
        return None
    stroke = str(candidate.get("stroke") or "#333333")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", stroke):
        stroke = "#333333"
    stroke_width = candidate.get("stroke_width")
    try:
        stroke_width_value = min(6.0, max(1.0, float(stroke_width)))
    except (TypeError, ValueError):
        stroke_width_value = 2.0
    marker_attrs = []
    if candidate.get("marker_start"):
        marker_attrs.append('marker-start="url(#hfe-arrowhead)"')
    if candidate.get("marker_end") or arrow_candidate_defaults_to_marker_end(candidate):
        marker_attrs.append('marker-end="url(#hfe-arrowhead)"')
    common = (
        f'stroke="{svg_attr(stroke)}" stroke-width="{stroke_width_value:.2f}" '
        'fill="none" stroke-linecap="round" stroke-linejoin="round" '
        f'data-arrow-candidate-id="{svg_attr(arrow_id)}" '
        f'data-box-id="{svg_attr(box_id)}"'
    )
    marker_text = (" " + " ".join(marker_attrs)) if marker_attrs else ""
    if len(points) == 2:
        start, end = points
        return (
            f'<line x1="{start[0]}" y1="{start[1]}" x2="{end[0]}" y2="{end[1]}" '
            f"{common}{marker_text}/>"
        )
    point_text = " ".join(f"{x},{y}" for x, y in points)
    return f'<polyline points="{svg_attr(point_text)}" {common}{marker_text}/>'


def arrow_points_from_candidate(candidate: dict[str, Any]) -> list[list[int]]:
    polyline = candidate.get("polyline")
    if isinstance(polyline, list) and len(polyline) >= 2:
        points: list[list[int]] = []
        for point in polyline:
            if not isinstance(point, list) or len(point) != 2:
                return []
            try:
                points.append([int(round(float(point[0]))), int(round(float(point[1])))])
            except (TypeError, ValueError):
                return []
        return points
    bbox = candidate.get("bbox")
    if not valid_bbox_xywh(bbox):
        return []
    x, y, width, height = bbox
    if width >= height:
        inset = max(1, min(width // 5, 8))
        cy = y + height // 2
        return [[x + inset, cy], [x + width - inset, cy]]
    inset = max(1, min(height // 5, 8))
    cx = x + width // 2
    return [[cx, y + inset], [cx, y + height - inset]]


def arrow_candidate_defaults_to_marker_end(candidate: dict[str, Any]) -> bool:
    prompts = candidate.get("source_prompts")
    if isinstance(prompts, list):
        return any(str(prompt).lower() == "arrow" for prompt in prompts)
    return False


def arrow_marker_defs() -> str:
    return (
        '<defs>'
        '<marker id="hfe-arrowhead" markerWidth="18" markerHeight="18" refX="15" refY="9" '
        'orient="auto-start-reverse" markerUnits="userSpaceOnUse">'
        '<path d="M 0 2 L 18 9 L 0 16 z" fill="#333333"/>'
        '</marker>'
        '</defs>'
    )


def svg_image_hrefs(svg: str) -> set[str]:
    root = ET.fromstring(svg)
    return {
        href
        for element in root.iter()
        if local_name(element.tag) == "image"
        for href in [image_href(element)]
        if href
    }


def svg_attr(value: str) -> str:
    return escape(value, {'"': "&quot;"})


def validate_svg(svg: str, out_dir: Path, width: int, height: int) -> None:
    lowered = svg.lower()
    forbidden = [
        "file://",
        "data:",
        "base64",
        "<style",
        "<filter",
        "<mask",
        "<clippath",
        "<foreignobject",
        "<textpath",
        "<symbol",
        "<use",
    ]
    for token in forbidden:
        if token in lowered:
            raise ValueError(f"SVG contains forbidden token: {token}")
    root = ET.fromstring(svg)
    if local_name(root.tag) != "svg":
        raise ValueError("SVG root must be <svg>")
    if root.attrib.get("viewBox") != f"0 0 {width} {height}":
        raise ValueError("SVG viewBox must match evidence image dimensions")
    if root.attrib.get("width") != str(width) or root.attrib.get("height") != str(height):
        raise ValueError("SVG width/height must match evidence image dimensions")
    for element in root.iter():
        for attr_name, attr_value in element.attrib.items():
            if attr_name.endswith("href") and (
                attr_value.startswith("http://")
                or attr_value.startswith("https://")
                or attr_value.startswith("file://")
            ):
                raise ValueError(f"SVG href must not be external or file URL: {attr_value}")
        if local_name(element.tag) == "image":
            href = image_href(element)
            if not href:
                raise ValueError("SVG image element must contain href")
            if href.startswith("/") or ".." in Path(href).parts:
                raise ValueError(f"SVG image href must be a safe relative path: {href}")
            if not href.startswith("assets/"):
                raise ValueError(f"SVG image href must be under assets/: {href}")
            if not (out_dir / href).is_file():
                raise ValueError(f"SVG image href does not exist: {href}")


def normalize_svg_canvas_root(svg: str, width: int, height: int) -> str:
    root = ET.fromstring(svg)
    if local_name(root.tag) != "svg":
        return svg
    if (
        root.attrib.get("width") == str(width)
        and root.attrib.get("height") == str(height)
        and root.attrib.get("viewBox") == f"0 0 {width} {height}"
    ):
        return svg
    match = re.search(r"<svg\b[^>]*>", svg)
    if not match:
        return svg
    tag = match.group(0)
    tag = re.sub(r"\s(?:width|height|viewBox)=(?:\"[^\"]*\"|'[^']*')", "", tag)
    tag = tag[:-1] + f' width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
    return svg[: match.start()] + tag + svg[match.end() :]


def write_editable_pptx_from_analysis(
    width_px: int,
    height_px: int,
    out_dir: Path,
    analysis: dict[str, Any],
    svg: str | None = None,
) -> Path:
    if not svg:
        raise ValueError("DrawAI SVG-to-PPTX export requires a non-empty SVG")
    pptx_path = out_dir / "output.pptx"
    svg_path = out_dir / "output.svg"
    trace_path = out_dir / "output.trace.json"
    if svg_path.read_text(encoding="utf-8").strip() != svg.strip():
        svg_path.write_text(svg.strip() + "\n", encoding="utf-8")
    for generated_path in (pptx_path, trace_path):
        if generated_path.exists() and generated_path.is_file():
            generated_path.unlink()

    ok = convert_svg_to_editable_pptx(
        svg_path,
        pptx_path,
        trace_path=trace_path,
        title=pptx_path.stem,
        subject="Happy Figure Edit native SVG-to-PPTX conversion",
    )
    if not ok or not pptx_path.exists():
        raise RuntimeError(f"DrawAI SVG-to-PPTX converter did not write {pptx_path}")
    return pptx_path


def element_label(element: dict[str, Any]) -> str:
    for key in ("label", "text", "visual_role", "box_id"):
        value = element.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    reason = element.get("reason")
    if isinstance(reason, str) and reason:
        return reason.split(" is ", 1)[0][:80]
    return str(element.get("box_id") or "element")


def ensure_response_copy(out_dir: Path, response_path: Path) -> Path:
    target = out_dir / "expert_response.json"
    if response_path.resolve() != target.resolve():
        shutil.copy2(response_path, target)
    return target


def write_report(out_dir: Path, data_dir: Path | None = None) -> Path:
    data_dir = data_dir or out_dir
    path = out_dir / "report.html"
    input_asset = "assets/attention__nano-banana-pro.png"
    evidence_path = data_dir / "evidence.json"
    if evidence_path.exists():
        try:
            evidence = read_json(evidence_path)
            artifacts = evidence.get("artifacts")
            if isinstance(artifacts, dict) and isinstance(artifacts.get("input_asset"), str):
                input_asset = artifacts["input_asset"]
        except Exception:
            input_asset = "assets/attention__nano-banana-pro.png"
    quality_path = data_dir / "quality_report.json"
    status_text = read_run_status_text(data_dir)
    analysis_text = read_text_if_exists(data_dir / "element_analysis.json", "element_analysis.json not found.")
    quality_text = read_text_if_exists(quality_path, "quality_report.json not found.")
    quality_summary_text = quality_summary_text_from_path(quality_path)
    crop_repair_text = read_text_if_exists(data_dir / "crop_repair_report.json", "crop_repair_report.json not found.")
    top_diff_text = top_component_diff_text(quality_path)
    diff_region_text = actionable_diff_region_text(quality_path)
    details_path = write_report_details(
        out_dir,
        input_asset=input_asset,
        report_dependencies=report_dependency_text(out_dir, input_asset),
        top_diffs=top_diff_text,
        actionable_diff_regions=diff_region_text,
        crop_repair=crop_repair_text,
        status=status_text,
        element_analysis=analysis_text,
        quality_report=quality_text,
    )
    html = report_template_text()
    html = (
        html.replace("__INPUT_ASSET__", escape(input_asset))
        .replace("__QUALITY_SUMMARY__", escape(quality_summary_text))
    )
    path.write_text(html, encoding="utf-8")
    if not details_path.is_file():
        raise RuntimeError(f"report details were not written: {details_path}")
    return path


def write_report_details(
    out_dir: Path,
    *,
    input_asset: str,
    report_dependencies: str,
    top_diffs: str,
    actionable_diff_regions: str,
    crop_repair: str,
    status: str,
    element_analysis: str,
    quality_report: str,
) -> Path:
    path = out_dir / "report_details.txt"
    sections = [
        ("Report Dependencies", report_dependencies),
        ("Top Component Diffs", top_diffs),
        ("Actionable Diff Regions", actionable_diff_regions),
        ("Crop Repair", crop_repair),
        ("Status", status),
        ("Element Analysis", element_analysis),
        ("Quality Report", quality_report),
    ]
    lines = [
        "Happy Figure Edit Detailed Diagnostics",
        f"Input asset: {input_asset}",
        "",
        "This file contains machine-oriented diagnostics removed from report.html.",
    ]
    for title, body in sections:
        lines.extend(["", f"## {title}", body.rstrip() or "(empty)"])
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return path


def report_template_text() -> str:
    resource = resources.files("happy_figure_edit.resources").joinpath("report_template.html")
    if resource.is_file():
        return resource.read_text(encoding="utf-8")
    return "<!doctype html><meta charset=\"utf-8\"><pre>__STATUS__</pre>"


def report_dependency_text(out_dir: Path, input_asset: str) -> str:
    required = [
        input_asset,
        "element_overlay.png",
        "output.svg",
        "rendered.png",
        "diff.png",
        "asset_review_tiles",
        "asset_ai_review.json",
        "crop_repair_report.json",
    ]
    lines = []
    for ref in required:
        status = "ok" if (out_dir / ref).exists() else "missing"
        lines.append(f"{status}: {ref}")
    return "\n".join(lines)


def top_component_diff_text(path: Path) -> str:
    if not path.exists():
        return "quality_report.json not found."
    try:
        quality = read_json(path)
    except Exception as exc:
        return f"Unable to read quality_report.json: {exc}"
    rows = quality.get("top_component_diffs")
    if not isinstance(rows, list):
        rows = quality.get("component_pixel_diff")
    if not isinstance(rows, list) or not rows:
        return "No component pixel diff rows available."
    lines = []
    for row in rows[:10]:
        if not isinstance(row, dict):
            continue
        lines.append(
            f"{row.get('box_id', '?')}: {row.get('label', '')} "
            f"mean_abs_diff={row.get('mean_abs_diff', '?')} bbox={row.get('bbox', '?')}"
        )
    return "\n".join(lines) if lines else "No component pixel diff rows available."


def actionable_diff_region_text(path: Path) -> str:
    if not path.exists():
        return "quality_report.json not found."
    try:
        quality = read_json(path)
    except Exception as exc:
        return f"Unable to read quality_report.json: {exc}"
    rows = quality.get("declared_region_review")
    if not isinstance(rows, list) or not rows:
        rows = quality.get("unassigned_diff_regions")
    if not isinstance(rows, list) or not rows:
        rows = quality.get("diff_regions")
    if not isinstance(rows, list) or not rows:
        return "No actionable diff regions available."
    lines = []
    for row in rows[:10]:
        if not isinstance(row, dict):
            continue
        near_edges = row.get("near_crop_edges")
        if isinstance(near_edges, list) and near_edges:
            edge_text = f" near_crop_edges={near_edges[:3]}"
        else:
            edge_text = ""
        tile = row.get("review_tile")
        tile_text = f" tile={tile}" if isinstance(tile, str) and tile else ""
        lines.append(
            f"priority={row.get('priority', '?')} bbox={row.get('bbox', '?')} "
            f"area={row.get('area', '?')} mean_abs_diff={row.get('mean_abs_diff', '?')} "
            f"suggestion={row.get('suggestion', '')}{edge_text}{tile_text}"
        )
    return "\n".join(lines) if lines else "No actionable diff regions available."


def asset_review_tiles_html_text(path: Path) -> str:
    if not path.exists():
        return "<p class=\"missing\">quality_report.json not found.</p>"
    try:
        quality = read_json(path)
    except Exception as exc:
        return f"<p class=\"missing\">Unable to read quality_report.json: {escape(str(exc))}</p>"
    rows = quality.get("asset_integrity_review")
    if not isinstance(rows, list) or not rows:
        return "<p class=\"missing\">No suspicious asset crops detected.</p>"
    blocks = []
    for row in rows[:12]:
        if not isinstance(row, dict):
            continue
        tile = row.get("review_tile")
        if not isinstance(tile, str) or not tile:
            continue
        blocks.append(
            f'<figure><img src="{escape(tile)}" alt="asset review tile">'
            f"{asset_ai_caption_html(row)}</figure>"
        )
    return "\n".join(blocks) if blocks else "<p class=\"missing\">No suspicious asset crops detected.</p>"


def asset_ai_caption_html(row: dict[str, Any]) -> str:
    box_id = str(row.get("box_id") or "?")
    ai = row.get("ai_review") if isinstance(row.get("ai_review"), dict) else None
    if ai:
        status = ai_action_status(ai)
        verdict = ai_verdict_label(str(ai.get("verdict") or "unknown"))
        reason = str(ai.get("reason") or "未说明原因")
        proposed_fix = str(ai.get("proposed_fix") or "none")
        result = ai_result_label(str(ai.get("result") or "not_applied"))
    else:
        status = "未判定"
        verdict = "未经过 AI/VLM 判定"
        reason = "需要先运行 asset-ai-review。"
        proposed_fix = "none"
        result = "未处理"

    machine = (
        f"risk={row.get('risk_level', '?')} bbox={row.get('bbox', '?')} "
        f"sides={row.get('risk_sides', [])}"
    )
    lines = [
        f"{box_id} · {status}",
        f"判定：{verdict}",
        f"原因：{reason}",
        f"修改方案：{proposed_fix}",
        f"结果：{result}",
        f"机器候选：{machine}",
    ]
    return "<figcaption>" + "".join(f"<div>{escape(line)}</div>" for line in lines) + "</figcaption>"


def ai_action_status(ai: dict[str, Any]) -> str:
    if ai.get("action_required"):
        return "需要修改"
    if ai.get("verdict") == "not_reviewed_by_ai":
        return "未判定"
    return "已接受"


def ai_verdict_label(verdict: str) -> str:
    labels = {
        "actual_clipped": "asset 被裁断",
        "over_includes_text": "文字被包含进 asset",
        "over_includes_neighbor": "周围元素被包含进 asset",
        "over_includes_background": "背景或邻近区域被多裁进 asset",
        "acceptable_crop": "裁切可接受",
        "acceptable_neighbor_diff": "相邻差异可接受",
        "wrong_strategy": "asset 策略不合适",
        "not_reviewed_by_ai": "未经过 AI/VLM 判定",
    }
    return labels.get(verdict, verdict or "未知")


def ai_result_label(result: str) -> str:
    labels = {
        "accepted_no_change": "已接受，不改",
        "accepted": "已接受",
        "pending": "待更新 expert_response",
        "pending_expert_response_update": "待更新 expert_response",
        "candidate_only": "仅候选，未处理",
        "not_applied": "未应用",
    }
    return labels.get(result, result or "未知")


def quality_summary_text_from_path(path: Path) -> str:
    if not path.is_file():
        return "quality_report.json not found."
    try:
        quality = read_json(path)
    except Exception as exc:
        return f"Unable to read quality_report.json: {exc}"
    if not isinstance(quality, dict):
        return "quality_report.json is not an object."
    return build_quality_summary_text(quality)


def build_quality_summary_text(quality: dict[str, Any]) -> str:
    pixel = quality.get("pixel_diff") if isinstance(quality.get("pixel_diff"), dict) else {}
    lines = [
        "Happy Figure Edit quality summary",
        f"pixel_diff.status={pixel.get('status', 'unknown')}",
        f"mean_abs_diff={pixel.get('mean_abs_diff', 'n/a')}",
        "",
        "Review priority:",
        "1. Run Asset Review top-10 first and act only on asset_action_required.",
        "2. Fix incomplete crop/crop_nobg boundaries, over-large crops, and wrong asset strategies.",
        "3. After asset fixes, inspect rendered.png, diff.png, and global quality signals.",
        "4. Inspect declared_region_review and unassigned_diff_regions for missing text, glyphs, or unmodeled elements.",
        "5. Ignore tiny text/icon offsets unless readability or meaning changes.",
        "",
    ]
    ai_summary = quality.get("asset_ai_review_summary")
    if isinstance(ai_summary, dict) and ai_summary:
        lines.extend(
            [
                "Asset AI review summary:",
                f"  source={ai_summary.get('source', 'none')}",
                f"  status={ai_summary.get('status', 'unknown')}",
                f"  reviewed_candidate_count={ai_summary.get('reviewed_candidate_count', 0)}",
                f"  ignored_candidate_count={ai_summary.get('ignored_candidate_count', 0)}",
                f"  action_required_count={ai_summary.get('action_required_count', 0)}",
                f"  accepted_count={ai_summary.get('accepted_count', 0)}",
                f"  policy={ai_summary.get('policy', '')}",
                "",
            ]
        )
    ocr_review = quality.get("ocr_text_review")
    if isinstance(ocr_review, dict) and ocr_review:
        lines.extend(
            [
                "ocr_text_review:",
                f"  referenced_span_count={ocr_review.get('referenced_span_count', 0)}",
                f"  unreferenced_text_candidates={len(ocr_review.get('unreferenced_text_candidates') or [])}",
                f"  text_mismatches={len(ocr_review.get('text_mismatches') or [])}",
                f"  crop_coverage_warnings={len(ocr_review.get('crop_coverage_warnings') or [])}",
                f"  icon_boundary_conflicts={len(ocr_review.get('icon_boundary_conflicts') or [])}",
                f"  suppressed_from_label_review={ocr_review.get('suppressed_from_label_review_count', 0)}",
            ]
        )
        for row in (ocr_review.get("text_mismatches") or [])[:ASSET_AI_REVIEW_LIMIT]:
            if isinstance(row, dict):
                lines.append(
                    f"  text_mismatches: text_id={row.get('text_id')} box_id={row.get('box_id')} "
                    f"ocr={row.get('ocr_text')!r} element={row.get('element_text')!r}"
                )
        for row in (ocr_review.get("icon_boundary_conflicts") or [])[:ASSET_AI_REVIEW_LIMIT]:
            if isinstance(row, dict):
                lines.append(
                    f"  icon_boundary_text_conflict: text_id={row.get('text_id')} text={row.get('text')!r} "
                    f"bbox={row.get('bbox')}"
                )
        lines.append("")
    sections = [
        ("asset_integrity_review", quality.get("asset_integrity_review")),
        ("asset_action_required", quality.get("asset_action_required")),
        ("asset_accepted", quality.get("asset_accepted")),
        ("granularity_warnings", quality.get("granularity_warnings")),
        ("declared_region_review", quality.get("declared_region_review")),
        ("unassigned_diff_regions", quality.get("unassigned_diff_regions")),
    ]
    for title, rows in sections:
        lines.append(f"{title}:")
        if not isinstance(rows, list) or not rows:
            lines.append("  none")
            lines.append("")
            continue
        limit = ASSET_AI_REVIEW_LIMIT
        for index, row in enumerate(rows[:limit], start=1):
            if not isinstance(row, dict):
                continue
            tile = row.get("review_tile") or row.get("path")
            tile_text = f" tile={tile}" if isinstance(tile, str) and tile else ""
            if title == "granularity_warnings":
                lines.append(
                    f"  {index}. box_id={row.get('box_id')} kind={row.get('kind')} "
                    f"asset_strategy={row.get('asset_strategy')} bbox={row.get('bbox')} "
                    f"canvas_fraction={row.get('canvas_fraction')} warning={row.get('warning')}"
                )
            elif title == "asset_integrity_review":
                tile_text = f" tile={row.get('review_tile')}" if isinstance(row.get("review_tile"), str) else ""
                ai = row.get("ai_review") if isinstance(row.get("ai_review"), dict) else {}
                if ai:
                    lines.append(
                        f"  {index}. {row.get('box_id')} {ai_action_status(ai)} | "
                        f"判定={ai_verdict_label(str(ai.get('verdict') or 'unknown'))} | "
                        f"原因={ai.get('reason', '')} | "
                        f"修改方案={ai.get('proposed_fix', 'none')} | "
                        f"结果={ai_result_label(str(ai.get('result') or 'not_applied'))} | "
                        f"机器候选 risk={row.get('risk_level')} bbox={row.get('bbox')} "
                        f"sides={row.get('risk_sides')}{tile_text}"
                    )
                else:
                    lines.append(
                        f"  {index}. box_id={row.get('box_id')} strategy={row.get('asset_strategy')} "
                        f"bbox={row.get('bbox')} risk={row.get('risk_level')} "
                        f"sides={row.get('risk_sides')} suggestion={row.get('suggestion')}{tile_text}"
                    )
            elif title in {"asset_action_required", "asset_accepted"}:
                tile_text = f" tile={row.get('review_tile')}" if isinstance(row.get("review_tile"), str) else ""
                ai = row.get("ai_review") if isinstance(row.get("ai_review"), dict) else {}
                lines.append(
                    f"  {index}. {row.get('box_id')} {ai_action_status(ai)} | "
                    f"判定={ai_verdict_label(str(ai.get('verdict') or 'unknown'))} | "
                    f"原因={ai.get('reason', '')} | "
                    f"修改方案={ai.get('proposed_fix', 'none')} | "
                    f"结果={ai_result_label(str(ai.get('result') or 'not_applied'))} | "
                    f"bbox={row.get('bbox')}{tile_text}"
                )
            else:
                lines.append(
                    f"  {index}. bbox={row.get('bbox')} area={row.get('area')} "
                    f"mean_abs_diff={row.get('mean_abs_diff', 'n/a')} "
                    f"coverage={row.get('coverage_status', 'n/a')} "
                    f"suggestion={row.get('suggestion', '')}{tile_text}"
                )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def read_text_if_exists(path: Path, fallback: str) -> str:
    if path.exists():
        return path.read_text(encoding="utf-8")
    return fallback


def write_quality_report(out_dir: Path, analysis: dict[str, Any]) -> Path:
    remove_legacy_region_review_tiles(out_dir)
    path = out_dir / "quality_report.json"
    canvas = analysis.get("canvas") if isinstance(analysis.get("canvas"), dict) else {}
    width = canvas.get("width")
    height = canvas.get("height")
    elements = analysis.get("elements")
    components: list[dict[str, Any]] = []
    if isinstance(elements, list):
        for element in elements:
            if not isinstance(element, dict):
                continue
            bbox = element.get("bbox")
            if not (
                isinstance(bbox, list)
                and len(bbox) == 4
                and all(isinstance(value, int) for value in bbox)
            ):
                continue
            x, y, w, h = bbox
            components.append(
                {
                    "box_id": element.get("box_id"),
                    "label": element_label(element),
                    "kind": element.get("kind"),
                    "asset_strategy": element.get("asset_strategy"),
                    "bbox": bbox,
                    "center": [round(x + w / 2, 2), round(y + h / 2, 2)],
                    "area": w * h,
                    "canvas_fraction": round((w * h) / (width * height), 6)
                    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0
                    else None,
                    "bbox_diff": {
                        "status": "self_baseline",
                        "dx": 0,
                        "dy": 0,
                        "dw": 0,
                        "dh": 0,
                    },
                }
            )
    (
        pixel_diff,
        component_pixel_diff,
        diff_regions,
        unassigned_diff_regions,
        declared_region_review,
        asset_integrity_review,
        asset_ai_review_summary,
        asset_action_required,
        asset_accepted,
    ) = compute_pixel_diff(out_dir, components)
    top_component_diffs = component_pixel_diff[:10]
    granularity_warnings = component_granularity_warnings(components)
    ocr_text_review = build_ocr_text_review(out_dir, analysis)
    arrow_review = build_arrow_review(out_dir, analysis)
    payload = {
        "schema": "happyfigure.edit.quality_report.v1",
        "component_count": len(components),
        "components": components,
        "ocr_text_review": ocr_text_review,
        "arrow_review": arrow_review,
        "granularity_warnings": granularity_warnings,
        "pixel_diff": pixel_diff,
        "component_pixel_diff": component_pixel_diff,
        "top_component_diffs": top_component_diffs,
        "diff_regions": diff_regions,
        "unassigned_diff_regions": unassigned_diff_regions,
        "declared_region_review": declared_region_review,
        "asset_integrity_review": asset_integrity_review,
        "asset_ai_review_summary": asset_ai_review_summary,
        "asset_action_required": asset_action_required,
        "asset_accepted": asset_accepted,
    }
    write_json(path, payload)
    stale_summary = out_dir / "quality_summary.txt"
    if stale_summary.exists():
        stale_summary.unlink()
    for stale_report in [out_dir / "report.html", out_dir / "report_details.txt"]:
        if stale_report.exists():
            stale_report.unlink()
    return path


def build_arrow_review(out_dir: Path, analysis: dict[str, Any]) -> dict[str, Any]:
    candidates = read_arrow_candidates(out_dir)
    if not candidates:
        return {}
    referenced = arrow_candidate_ids_from_analysis(analysis)
    unreferenced: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for arrow_id, candidate in candidates.items():
        if candidate.get("vectorization_status") != "ok":
            failed.append(minimal_arrow_candidate_row(candidate))
            continue
        confidence = float(candidate.get("confidence", 0.0) or 0.0)
        if arrow_id not in referenced and confidence >= 0.75:
            unreferenced.append(
                {
                    **minimal_arrow_candidate_row(candidate),
                    "suggestion": "High-confidence arrow candidate was not referenced; verify whether the response missed a connector.",
                }
            )
    return {
        "schema": "happyfigure.edit.arrow_review.v1",
        "source": "candidates.json",
        "candidate_count": len(candidates),
        "referenced_arrow_count": len(referenced),
        "unreferenced_high_confidence": unreferenced,
        "failed_vectorization": failed,
    }


def minimal_arrow_candidate_row(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "arrow_id": candidate.get("arrow_id"),
        "bbox": candidate.get("bbox"),
        "score": candidate.get("score"),
        "confidence": candidate.get("confidence"),
        "vectorization_status": candidate.get("vectorization_status"),
        "polyline": candidate.get("polyline"),
        "marker_start": candidate.get("marker_start"),
        "marker_end": candidate.get("marker_end"),
    }


def build_ocr_text_review(out_dir: Path, analysis: dict[str, Any]) -> dict[str, Any]:
    spans = read_ocr_text_spans(out_dir)
    if not spans:
        return {}
    elements = analysis.get("elements")
    if not isinstance(elements, list):
        elements = []
    referenced_ids = ocr_text_candidate_ids_from_analysis(analysis)
    text_mismatches: list[dict[str, Any]] = []
    unreferenced: list[dict[str, Any]] = []
    crop_coverage_warnings: list[dict[str, Any]] = []
    icon_boundary_conflicts: list[dict[str, Any]] = []
    for element in elements:
        if not isinstance(element, dict) or element.get("kind") != "text":
            continue
        element_text = element.get("text")
        if not isinstance(element_text, str) or not element_text.strip():
            continue
        source_ids = element.get("source_candidate_ids")
        if not isinstance(source_ids, list):
            continue
        for source_id in source_ids:
            if not isinstance(source_id, str) or not source_id.startswith("TXT_"):
                continue
            span = spans.get(source_id)
            if not span:
                continue
            ocr_text = str(span.get("text") or "")
            if texts_obviously_different(ocr_text, element_text):
                text_mismatches.append(
                    {
                        "text_id": source_id,
                        "box_id": element.get("box_id"),
                        "ocr_text": ocr_text,
                        "element_text": element_text,
                        "warning": "OCR candidate text differs from expert text; verify manually.",
                    }
                )
    crop_elements = [
        element
        for element in elements
        if isinstance(element, dict) and element.get("asset_strategy") in {"crop", "crop_nobg"}
    ]
    for text_id, span in spans.items():
        if span.get("role_hint") == "icon_boundary_text_conflict":
            icon_boundary_conflicts.append(minimal_ocr_span_row(span))
        if text_id not in referenced_ids and not bool(span.get("suppress_from_label_review")):
            unreferenced.append(
                {
                    **minimal_ocr_span_row(span),
                    "suggestion": "Unreferenced OCR text candidate; agent may need to cite it or draw it as SVG text.",
                }
            )
        if span.get("role_hint") == "inside_icon_or_logo":
            continue
        span_bbox = span.get("bbox")
        if not valid_bbox_xywh(span_bbox):
            continue
        for element in crop_elements:
            element_bbox = element.get("bbox")
            if not valid_bbox_xywh(element_bbox):
                continue
            coverage = xywh_overlap_ratio(span_bbox, element_bbox)
            if coverage >= 0.85:
                crop_coverage_warnings.append(
                    {
                        **minimal_ocr_span_row(span),
                        "box_id": element.get("box_id"),
                        "asset_strategy": element.get("asset_strategy"),
                        "coverage_ratio": round(coverage, 4),
                        "warning": "OCR text is mostly inside a raster crop; split into SVG text unless it belongs inside an icon/logo.",
                    }
                )
                break
    return {
        "schema": "happyfigure.edit.ocr_text_review.v1",
        "source": "candidates.json" if spans else None,
        "span_count": len(spans),
        "referenced_span_count": len(referenced_ids),
        "suppressed_from_label_review_count": sum(
            1 for span in spans.values() if bool(span.get("suppress_from_label_review"))
        ),
        "text_mismatches": text_mismatches,
        "unreferenced_text_candidates": unreferenced,
        "crop_coverage_warnings": crop_coverage_warnings,
        "icon_boundary_conflicts": icon_boundary_conflicts,
    }


def texts_obviously_different(a: str, b: str) -> bool:
    left = normalize_text_for_comparison(a)
    right = normalize_text_for_comparison(b)
    if not left or not right:
        return False
    return left != right


def normalize_text_for_comparison(text: str) -> str:
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE).casefold()


def minimal_ocr_span_row(span: dict[str, Any]) -> dict[str, Any]:
    return {
        "text_id": span.get("text_id"),
        "text": span.get("text"),
        "bbox": span.get("bbox"),
        "score": span.get("score"),
        "role_hint": span.get("role_hint"),
    }


def xywh_overlap_ratio(inner: list[int], outer: list[int]) -> float:
    ix1, iy1, iw, ih = inner
    ox1, oy1, ow, oh = outer
    inner_area = iw * ih
    if inner_area <= 0:
        return 0.0
    ix2, iy2 = ix1 + iw, iy1 + ih
    ox2, oy2 = ox1 + ow, oy1 + oh
    x1 = max(ix1, ox1)
    y1 = max(iy1, oy1)
    x2 = min(ix2, ox2)
    y2 = min(iy2, oy2)
    overlap = max(0, x2 - x1) * max(0, y2 - y1)
    return overlap / inner_area


def remove_legacy_region_review_tiles(out_dir: Path) -> None:
    legacy = out_dir / "review_tiles"
    if legacy.is_dir():
        shutil.rmtree(legacy)


def compute_pixel_diff(
    out_dir: Path,
    components: list[dict[str, Any]],
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, Any],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    try:
        evidence = read_json(out_dir / "evidence.json")
        image = evidence.get("image") if isinstance(evidence.get("image"), dict) else {}
        width = require_int(image.get("width"), "evidence.image.width")
        height = require_int(image.get("height"), "evidence.image.height")
        source = evidence_source_path(out_dir, evidence)
        rendered = render_svg_with_resvg(out_dir, width, height)
        original = Image.open(source).convert("RGB").resize((width, height))
        rendered_img = Image.open(rendered).convert("RGB").resize((width, height))
        diff = ImageChops.difference(original, rendered_img)
        diff_path = out_dir / "diff.png"
        amplified = diff.point(lambda value: min(255, value * 4))
        amplified.save(diff_path)
        stat = ImageStat.Stat(diff)
        mean_abs = round(sum(stat.mean) / len(stat.mean), 4)
        rms = round(sum(value * value for value in stat.rms) ** 0.5 / len(stat.rms), 4)
        component_rows = component_diffs(diff, components)
        diff_regions = connected_diff_regions(diff, components)
        unassigned_regions = [
            region
            for region in diff_regions
            if region["coverage_status"] == "unassigned"
        ][:20]
        declared_review = [
            region
            for region in diff_regions
            if region["coverage_status"] == "weakly_covered"
        ][:20]
        asset_integrity_review = write_asset_review_tiles(out_dir, original, rendered_img, diff, components)
        asset_ai_review = load_asset_ai_review(out_dir)
        asset_ai_split = apply_asset_ai_review_rows(asset_integrity_review, asset_ai_review, limit=ASSET_AI_REVIEW_LIMIT)
        return (
            {
                "status": "ok",
                "rendered_png": rel(out_dir, rendered),
                "diff_png": rel(out_dir, diff_path),
                "mean_abs_diff": mean_abs,
                "rms_diff": rms,
                "note": "Pixel diff compares current rendered SVG against the original image. High values indicate visual mismatch or layout drift.",
            },
            component_rows,
            diff_regions,
            unassigned_regions,
            declared_review,
            asset_ai_split["asset_integrity_review"],
            asset_ai_split["asset_ai_review_summary"],
            asset_ai_split["asset_action_required"],
            asset_ai_split["asset_accepted"],
        )
    except Exception as exc:
        return (
            {
                "status": "unavailable",
                "reason": str(exc),
            },
            [],
            [],
            [],
            [],
            [],
            {},
            [],
            [],
        )


def render_svg_with_resvg(out_dir: Path, width: int, height: int) -> Path:
    rendered = out_dir / "rendered.png"
    resvg = shutil.which("resvg")
    if not resvg:
        raise RuntimeError(
            "resvg is required for pixel diff rendering. Install it with `brew install resvg` "
            "or continue without pixel diff; SVG/PPTX generation is unaffected."
        )
    result = subprocess.run(
        [
            resvg,
            "--resources-dir",
            str(out_dir),
            "--width",
            str(width),
            "--height",
            str(height),
            str(out_dir / "output.svg"),
            str(rendered),
        ],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"resvg failed to render output.svg: {detail}")
    if not rendered.is_file():
        raise RuntimeError("resvg completed but did not create rendered.png")
    return rendered


def component_diffs(diff: Image.Image, components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    width, height = diff.size
    for component in components:
        bbox = component.get("bbox")
        if not (
            isinstance(bbox, list)
            and len(bbox) == 4
            and all(isinstance(value, int) for value in bbox)
        ):
            continue
        x, y, w, h = bbox
        left = max(0, x)
        top = max(0, y)
        right = min(width, x + w)
        bottom = min(height, y + h)
        if right <= left or bottom <= top:
            continue
        crop = diff.crop((left, top, right, bottom))
        stat = ImageStat.Stat(crop)
        mean_abs = round(sum(stat.mean) / len(stat.mean), 4)
        rows.append(
            {
                "box_id": component.get("box_id"),
                "label": component.get("label"),
                "bbox": bbox,
                "mean_abs_diff": mean_abs,
            }
        )
    rows.sort(key=lambda item: item["mean_abs_diff"], reverse=True)
    return rows


def write_asset_review_tiles(
    out_dir: Path,
    original: Image.Image,
    rendered: Image.Image,
    raw_diff: Image.Image,
    components: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    review_dir = out_dir / "asset_review_tiles"
    if review_dir.exists():
        shutil.rmtree(review_dir)
    review_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    text_baselines = svg_text_baseline_points(out_dir / "output.svg")
    for component in components:
        strategy = component.get("asset_strategy")
        if strategy not in {"crop", "crop_nobg"}:
            continue
        row = asset_integrity_row(out_dir, raw_diff, component, text_baselines=text_baselines)
        if row is None:
            continue
        rows.append(row)

    rows.sort(key=lambda item: (item.get("priority", 0), item.get("risk_score", 0)), reverse=True)
    selected = rows[:24]
    for index, row in enumerate(selected, start=1):
        tile_path = review_dir / f"asset_{index:02d}_{safe_filename(str(row.get('box_id') or 'asset'))}.png"
        write_asset_review_tile(
            tile_path,
            original,
            rendered,
            out_dir / str(row.get("asset_path")),
            row.get("bbox"),
            str(row.get("suggestion") or "asset integrity review"),
        )
        row["review_tile"] = rel(out_dir, tile_path)
    return selected


def write_asset_ai_review_file(
    out_dir: Path,
    decisions_path: Path,
    output_path: Path | None = None,
    limit: int = ASSET_AI_REVIEW_LIMIT,
) -> tuple[Path, dict[str, Any]]:
    quality = read_json(out_dir / "quality_report.json")
    rows = quality.get("asset_integrity_review")
    if not isinstance(rows, list):
        rows = []
    decisions = read_json(decisions_path)
    payload = build_ai_review_payload(
        schema="happyfigure.edit.asset_ai_review.v1",
        source=decisions.get("source", "codex_gpt_vlm"),
        rows=rows,
        decisions=decisions,
        limit=limit,
        key_field="box_id",
        tile_field="review_tile",
        policy="AI/VLM must judge exactly the top 10 algorithmic Asset Review candidates as one batch; lower-ranked candidates are ignored in this pass.",
    )
    target = output_path or out_dir / "asset_ai_review.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json(target, payload)
    refresh_quality_with_ai_review(out_dir, asset_review=payload)
    return target, payload


def prepare_asset_ai_review_request(
    out_dir: Path,
    limit: int = ASSET_AI_REVIEW_LIMIT,
) -> tuple[Path, Path, dict[str, Any]]:
    quality = read_json(out_dir / "quality_report.json")
    rows = quality.get("asset_integrity_review")
    if not isinstance(rows, list):
        rows = []
    candidates = [row for row in rows[:limit] if isinstance(row, dict)]
    request_candidates: list[dict[str, Any]] = []
    for rank, row in enumerate(candidates, start=1):
        box_id = str(row.get("box_id") or "").strip()
        tile = str(row.get("review_tile") or "").strip()
        if not box_id:
            raise ValueError("Asset AI review candidate missing box_id")
        if not tile:
            raise ValueError(f"Asset AI review candidate {box_id} missing review_tile")
        tile_path = out_dir / tile
        if not tile_path.is_file():
            raise ValueError(f"Asset AI review tile missing: {tile}")
        request_candidates.append(
            {
                "candidate_rank": rank,
                "contact_sheet_label": f"{rank:02d}",
                "box_id": box_id,
                "review_tile": tile,
                "bbox": row.get("bbox"),
                "risk_level": row.get("risk_level"),
                "risk_score": row.get("risk_score"),
                "risk_sides": row.get("risk_sides"),
                "algorithmic_suggestion": row.get("suggestion", ""),
            }
        )

    contact_path = out_dir / f"asset_review_top{limit}_contact.png"
    write_asset_ai_contact_sheet(out_dir, request_candidates, contact_path)
    request_path = out_dir / "asset_ai_review_request.json"
    payload = {
        "schema": "happyfigure.edit.asset_ai_review_request.v1",
        "candidate_limit": limit,
        "prepared_candidate_count": len(request_candidates),
        "ignored_candidate_count": max(0, len(rows) - len(request_candidates)),
        "contact_sheet": rel(out_dir, contact_path),
        "policy": (
            "Review the contact sheet as one VLM batch. Perform an edge-by-edge crop integrity "
            "check for every candidate: inspect left, right, top, bottom separately. Mark "
            "actual_clipped whenever any visible part of an icon, document glyph, pictogram, "
            "person, magnifier, thumbnail, network node, UI detail, or other small asset is cut "
            "off by an edge. Also flag crops that include extra labels, neighboring lines, arrows, "
            "borders, icons, or panel fragments. Do not accept a crop with a generic 'looks "
            "complete' reason: reason must name the inspected edges and the visual evidence. "
            "Every proposed_fix must give a concrete side or direction, such as expand left/right "
            "to keep the full icon, expand bottom to keep the complete document glyph, or shrink "
            "bottom to exclude the caption while keeping the label as separate SVG text. Background "
            "color or alpha-edge differences alone are not actionable."
        ),
        "required_decision_fields": [
            "box_id",
            "verdict",
            "action_required",
            "proposed_fix",
            "result",
            "reason",
        ],
        "allowed_verdicts": [
            "actual_clipped",
            "over_includes_text",
            "over_includes_neighbor",
            "acceptable_crop",
            "wrong_strategy",
        ],
        "candidates": request_candidates,
    }
    write_json(request_path, payload)
    return request_path, contact_path, payload


def write_asset_ai_contact_sheet(out_dir: Path, candidates: list[dict[str, Any]], path: Path) -> None:
    if not candidates:
        Image.new("RGB", (640, 140), "white").save(path)
        return
    columns = min(5, max(1, len(candidates)))
    thumb_w = 300
    thumb_h = 180
    label_h = 34
    gap = 14
    margin = 18
    rows = (len(candidates) + columns - 1) // columns
    sheet_w = margin * 2 + columns * thumb_w + (columns - 1) * gap
    sheet_h = margin * 2 + rows * (thumb_h + label_h) + (rows - 1) * gap
    sheet = Image.new("RGB", (sheet_w, sheet_h), "white")
    draw = ImageDraw.Draw(sheet)
    font = overlay_font(16)
    for index, candidate in enumerate(candidates):
        row = index // columns
        column = index % columns
        x = margin + column * (thumb_w + gap)
        y = margin + row * (thumb_h + label_h + gap)
        tile_path = out_dir / str(candidate["review_tile"])
        with Image.open(tile_path) as tile_image:
            tile = contact_sheet_visual_tile(tile_image.convert("RGB"))
        scale = min(thumb_w / max(1, tile.width), thumb_h / max(1, tile.height), 1.0)
        resized = tile.resize((max(1, round(tile.width * scale)), max(1, round(tile.height * scale))))
        draw.rectangle([x, y, x + thumb_w - 1, y + thumb_h + label_h - 1], outline=(190, 196, 205), width=1)
        draw.text(
            (x + 8, y + 8),
            contact_sheet_label_text(candidate),
            fill=(0, 0, 0),
            font=font,
        )
        image_x = x + (thumb_w - resized.width) // 2
        image_y = y + label_h + (thumb_h - resized.height) // 2
        sheet.paste(resized, (image_x, image_y))
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)


def contact_sheet_label_text(candidate: dict[str, Any]) -> str:
    return f"{candidate.get('contact_sheet_label', '?')} {candidate.get('box_id', '?')}"


def contact_sheet_visual_tile(tile: Image.Image) -> Image.Image:
    return tile.crop(contact_sheet_visual_crop_box(tile.width, tile.height))


def contact_sheet_visual_crop_box(width: int, height: int) -> tuple[int, int, int, int]:
    top_text = 54
    bottom_text = 44
    if height <= top_text + bottom_text + 24:
        return (0, 0, width, height)
    return (0, top_text, width, height - bottom_text)



def build_ai_review_payload(
    *,
    schema: str,
    source: Any,
    rows: list[Any],
    decisions: dict[str, Any],
    limit: int,
    key_field: str,
    tile_field: str,
    policy: str,
) -> dict[str, Any]:
    candidates = [row for row in rows[:limit] if isinstance(row, dict)]
    candidate_keys: list[str] = []
    for row in candidates:
        key = str(row.get(key_field) or "").strip()
        tile = str(row.get(tile_field) or "").strip()
        if not key:
            raise ValueError(f"AI review candidate missing {key_field}")
        if not tile:
            raise ValueError(f"AI review candidate {key} missing {tile_field}")
        candidate_keys.append(key)

    raw_decisions = decisions.get("decisions")
    if not isinstance(raw_decisions, list):
        raise ValueError("AI review decisions JSON must contain a decisions list")

    by_key: dict[str, dict[str, Any]] = {}
    for decision in raw_decisions:
        if not isinstance(decision, dict):
            raise ValueError("AI review decision rows must be JSON objects")
        key = str(decision.get(key_field) or "").strip()
        if not key:
            raise ValueError(f"AI review decision missing {key_field}")
        if key in by_key:
            raise ValueError(f"Duplicate AI review decision for {key}")
        by_key[key] = decision

    extra = sorted(set(by_key) - set(candidate_keys))
    if extra:
        raise ValueError(f"AI review decisions include candidates outside the top-{limit}: {extra}")
    missing = [key for key in candidate_keys if key not in by_key]
    if missing:
        raise ValueError(f"AI review decisions missing top-{limit} candidates: {missing}")

    normalized: list[dict[str, Any]] = []
    for rank, row in enumerate(candidates, start=1):
        key = str(row.get(key_field) or "").strip()
        decision = by_key[key]
        action_required = decision.get("action_required")
        if not isinstance(action_required, bool):
            raise ValueError(f"AI review decision {key} must use boolean action_required")
        verdict = str(decision.get("verdict") or "").strip()
        if not verdict:
            raise ValueError(f"AI review decision {key} missing verdict")
        normalized.append(
            {
                "candidate_rank": rank,
                key_field: key,
                "review_tile": row.get(tile_field),
                "bbox": row.get("bbox"),
                "verdict": verdict,
                "action_required": action_required,
                "proposed_fix": str(decision.get("proposed_fix") or "none"),
                "result": str(decision.get("result") or "not_applied"),
                "reason": str(decision.get("reason") or ""),
                "algorithmic_suggestion": row.get("suggestion", ""),
            }
        )

    return {
        "schema": schema,
        "source": str(source or "codex_gpt_vlm"),
        "candidate_policy": policy,
        "candidate_limit": limit,
        "reviewed_candidate_count": len(candidates),
        "ignored_candidate_count": max(0, len(rows) - len(candidates)),
        "decisions": normalized,
    }


def refresh_quality_with_ai_review(
    out_dir: Path,
    *,
    asset_review: dict[str, Any] | None = None,
) -> None:
    quality_path = out_dir / "quality_report.json"
    if not quality_path.is_file():
        return
    quality = read_json(quality_path)
    if asset_review is None:
        asset_review = load_asset_ai_review(out_dir)

    asset_rows = quality.get("asset_integrity_review")
    if isinstance(asset_rows, list):
        asset_split = apply_asset_ai_review_rows(asset_rows, asset_review, limit=ASSET_AI_REVIEW_LIMIT)
        quality.update(asset_split)

    write_json(quality_path, quality)
    stale_summary = out_dir / "quality_summary.txt"
    if stale_summary.exists():
        stale_summary.unlink()
    for stale_report in [out_dir / "report.html", out_dir / "report_details.txt"]:
        if stale_report.exists():
            stale_report.unlink()


def load_asset_ai_review(out_dir: Path) -> dict[str, Any] | None:
    path = out_dir / "asset_ai_review.json"
    if not path.is_file():
        return None
    try:
        payload = read_json(path)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def apply_asset_ai_review_rows(
    asset_rows: list[dict[str, Any]],
    ai_review: dict[str, Any] | None,
    limit: int = ASSET_AI_REVIEW_LIMIT,
) -> dict[str, Any]:
    candidates = [row for row in asset_rows[:limit] if isinstance(row, dict)]
    ignored_count = max(0, len(asset_rows) - len(candidates))
    decisions: dict[str, dict[str, Any]] = {}
    if isinstance(ai_review, dict) and isinstance(ai_review.get("decisions"), list):
        for decision in ai_review["decisions"]:
            if not isinstance(decision, dict):
                continue
            box_id = str(decision.get("box_id") or "").strip()
            if not box_id:
                continue
            decisions[box_id] = {
                "box_id": box_id,
                "verdict": decision.get("verdict", "unknown"),
                "action_required": bool(decision.get("action_required")),
                "proposed_fix": decision.get("proposed_fix", "none"),
                "result": decision.get("result", "not_applied"),
                "reason": decision.get("reason", ""),
            }

    action_required: list[dict[str, Any]] = []
    accepted: list[dict[str, Any]] = []
    reviewed_rows: list[dict[str, Any]] = []
    for row in candidates:
        box_id = str(row.get("box_id") or "")
        ai = decisions.get(
            box_id,
            {
                "box_id": box_id,
                "verdict": "not_reviewed_by_ai",
                "action_required": False,
                "proposed_fix": "none",
                "result": "candidate_only",
                "reason": "No AI decision was supplied for this top-10 asset candidate.",
            },
        )
        merged = dict(row)
        merged["ai_review"] = ai
        reviewed_rows.append(merged)
        if ai.get("action_required"):
            action_required.append(merged)
        elif ai.get("verdict") != "not_reviewed_by_ai":
            accepted.append(merged)

    has_decisions = isinstance(ai_review, dict) and isinstance(ai_review.get("decisions"), list)
    summary = {
        "schema": "happyfigure.edit.asset_ai_review_summary.v1",
        "source": ai_review.get("source", "none") if isinstance(ai_review, dict) else "none",
        "status": "reviewed" if has_decisions else "missing_ai_review",
        "reviewed_candidate_count": len(candidates),
        "ignored_candidate_count": ignored_count,
        "action_required_count": len(action_required),
        "accepted_count": len(accepted),
        "policy": "Only top-10 algorithmic asset candidates are eligible for AI gating in this pass.",
    }
    return {
        "asset_integrity_review": reviewed_rows + asset_rows[limit:],
        "asset_ai_review_summary": summary,
        "asset_action_required": action_required,
        "asset_accepted": accepted,
    }


def asset_integrity_row(
    out_dir: Path,
    raw_diff: Image.Image,
    component: dict[str, Any],
    *,
    text_baselines: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    box_id = str(component.get("box_id") or "").strip()
    bbox = component.get("bbox")
    if not box_id or not (
        isinstance(bbox, list)
        and len(bbox) == 4
        and all(isinstance(value, int) for value in bbox)
    ):
        return None
    asset_path = out_dir / "assets" / f"{safe_filename(box_id)}.png"
    if not asset_path.is_file():
        return None

    edge_alpha: dict[str, float] = {}
    if component.get("asset_strategy") == "crop_nobg":
        with Image.open(asset_path) as asset:
            edge_alpha = alpha_edge_fractions(asset.convert("RGBA").getchannel("A"))

    risk_sides: list[str] = []
    side_details: dict[str, Any] = {}
    internal_risks: list[dict[str, Any]] = []
    risk_score = 0
    text_hits = text_baselines_inside_bbox(bbox, text_baselines or [])
    if text_hits:
        risk_score += 8
        internal_risks.append(
            {
                "type": "declared_text_inside_asset_bbox",
                "count": len(text_hits),
                "labels": [hit.get("text", "") for hit in text_hits[:5]],
                "reason": "editable SVG text baseline falls inside this asset bbox",
            }
        )
    for side in ("left", "right", "top", "bottom"):
        values = edge_diff_values(raw_diff, bbox, side, 24)
        numeric = [value for value in values if value is not None]
        high_values = [value for value in numeric if value >= 32]
        alpha_fraction = edge_alpha.get(side, 0.0)
        max_diff = max(numeric) if numeric else 0.0
        high_run = longest_high_run(values, 32)
        side_risk = False
        reasons: list[str] = []
        if alpha_fraction >= 0.2:
            reasons.append("foreground alpha touches crop edge; supporting signal only")
        elif alpha_fraction >= 0.03 and max_diff >= 48:
            reasons.append("thin foreground edge near outside diff; supporting signal only")
        if len(high_values) >= 3 and (max_diff >= 60 or high_run >= 2):
            side_risk = True
            risk_score += 3 if alpha_fraction >= 0.03 else 2
            reasons.append("raw diff continues outside crop bbox")
        elif max_diff >= 128:
            reasons.append("strong single-pixel outside edge ignored as non-actionable noise")
        if side_risk:
            risk_sides.append(side)
        side_details[side] = {
            "alpha_edge_fraction": alpha_fraction,
            "max_outside_diff": round(max_diff, 4),
            "high_diff_count": len(high_values),
            "longest_high_run": high_run,
            "reasons": reasons,
        }

    if not risk_sides and not internal_risks:
        return None

    risk_level = "high" if risk_score >= 6 else "medium"
    strategy = component.get("asset_strategy")
    suggestion = (
        "suspected crop_nobg boundary issue; inspect whether the foreground is clipped or the crop includes neighboring text/objects. Background/alpha edge differences alone are not actionable."
        if strategy == "crop_nobg"
        else "suspected crop boundary issue; inspect whether the raster region is clipped or includes neighboring text/objects."
    )
    return {
        "box_id": box_id,
        "kind": component.get("kind"),
        "asset_strategy": strategy,
        "bbox": bbox,
        "asset_path": f"assets/{safe_filename(box_id)}.png",
        "risk_level": risk_level,
        "risk_score": risk_score,
        "priority": 4 if internal_risks else (3 if risk_level == "high" else 2),
        "risk_sides": risk_sides,
        "side_details": side_details,
        "internal_risks": internal_risks,
        "suggestion": suggestion,
    }


def longest_high_run(values: list[float | None], threshold: float) -> int:
    best = 0
    current = 0
    for value in values:
        if value is not None and value >= threshold:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return best


def svg_text_baseline_points(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return []
    points: list[dict[str, Any]] = []
    for element in root.iter():
        if local_name(element.tag) != "text":
            continue
        parent_x = parse_svg_number(element.attrib.get("x"))
        current_y = parse_svg_number(element.attrib.get("y")) or 0.0
        for child in element:
            if local_name(child.tag) != "tspan":
                continue
            x = parse_svg_number(child.attrib.get("x"))
            if x is None:
                x = parent_x
            if x is None:
                continue
            dy = parse_svg_number(child.attrib.get("dy"))
            if dy is not None:
                current_y += dy
            text = "".join(child.itertext()).strip()
            points.append({"x": x, "y": current_y, "text": text})
    return points


def text_baselines_inside_bbox(bbox: list[int], points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    x, y, w, h = bbox
    right = x + w
    bottom = y + h
    hits: list[dict[str, Any]] = []
    for point in points:
        px = point.get("x")
        py = point.get("y")
        if isinstance(px, (int, float)) and isinstance(py, (int, float)) and x <= px <= right and y <= py <= bottom:
            hits.append(point)
    return hits


def parse_svg_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace("px", ""))
    except ValueError:
        return None


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def write_asset_review_tile(
    path: Path,
    original: Image.Image,
    rendered: Image.Image,
    asset_path: Path,
    bbox: Any,
    suggestion: str,
) -> None:
    if not (
        isinstance(bbox, list)
        and len(bbox) == 4
        and all(isinstance(value, int) for value in bbox)
    ):
        return
    x, y, w, h = bbox
    pad = 40
    crop_box = (
        max(0, x - pad),
        max(0, y - pad),
        min(original.width, x + w + pad),
        min(original.height, y + h + pad),
    )
    original_crop = original.crop(crop_box).convert("RGB")
    rendered_crop = rendered.crop(crop_box).convert("RGB")
    local_box = [x - crop_box[0], y - crop_box[1], x - crop_box[0] + w - 1, y - crop_box[1] + h - 1]
    for crop in (original_crop, rendered_crop):
        draw = ImageDraw.Draw(crop)
        draw.rectangle(local_box, outline=(220, 20, 20), width=3)

    with Image.open(asset_path) as asset_image:
        asset = checkerboard_composite(asset_image.convert("RGBA"))
    panels = [
        panel_with_title("original bbox context", original_crop, f"bbox={bbox}"),
        panel_with_title("asset on checkerboard", asset, asset_path.name),
        panel_with_title("rendered bbox context", rendered_crop, f"bbox={bbox}"),
    ]
    width = sum(panel.width for panel in panels) + 18 * (len(panels) - 1)
    height = max(panel.height for panel in panels) + 44
    sheet = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(sheet)
    draw.text((8, height - 34), suggestion[:180], fill=(0, 0, 0))
    offset = 0
    for panel in panels:
        sheet.paste(panel, (offset, 0))
        offset += panel.width + 18
    sheet.save(path)


def checkerboard_composite(image: Image.Image) -> Image.Image:
    rgba = image.convert("RGBA")
    tile = 10
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    draw = ImageDraw.Draw(background)
    for y in range(0, rgba.height, tile):
        for x in range(0, rgba.width, tile):
            if (x // tile + y // tile) % 2:
                draw.rectangle([x, y, x + tile - 1, y + tile - 1], fill=(225, 230, 238, 255))
    background.alpha_composite(rgba)
    return background.convert("RGB")


def panel_with_title(title: str, image: Image.Image, subtitle: str) -> Image.Image:
    scale = min(1.0, 360 / max(1, image.width))
    resized = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))))
    panel = Image.new("RGB", (resized.width, resized.height + 54), "white")
    draw = ImageDraw.Draw(panel)
    draw.text((8, 8), title, fill=(0, 0, 0))
    draw.text((8, 28), subtitle[:80], fill=(80, 80, 80))
    panel.paste(resized, (0, 54))
    return panel


def safe_filename(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in value)


def connected_diff_regions(diff: Image.Image, components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rgb_diff = diff.convert("RGB")
    width, height = rgb_diff.size
    pixels = rgb_diff.load()
    threshold = 48
    min_area = max(18, (width * height) // 30000)
    seen: set[tuple[int, int]] = set()
    rows: list[dict[str, Any]] = []

    for y in range(height):
        for x in range(width):
            if (x, y) in seen or max(pixels[x, y]) < threshold:
                continue
            queue = [(x, y)]
            seen.add((x, y))
            component_pixels: list[tuple[int, int]] = []
            total = 0
            while queue:
                cx, cy = queue.pop()
                component_pixels.append((cx, cy))
                total += sum(pixels[cx, cy]) / 3
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if (
                        0 <= nx < width
                        and 0 <= ny < height
                        and (nx, ny) not in seen
                        and max(pixels[nx, ny]) >= threshold
                    ):
                        seen.add((nx, ny))
                        queue.append((nx, ny))
            if len(component_pixels) < min_area:
                continue
            xs = [point[0] for point in component_pixels]
            ys = [point[1] for point in component_pixels]
            bbox = [min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1]
            row = annotate_diff_region(bbox, len(component_pixels), total / len(component_pixels), components)
            rows.append(row)

    rows.sort(key=lambda item: (item["priority"], item["area"], item["mean_abs_diff"]), reverse=True)
    return rows[:50]


def annotate_diff_region(
    bbox: list[int],
    area: int,
    mean_diff: float,
    components: list[dict[str, Any]],
) -> dict[str, Any]:
    overlaps: list[dict[str, Any]] = []
    edge_contacts: list[dict[str, Any]] = []
    max_overlap = 0.0
    max_strong_overlap = 0.0
    weak_overlaps: list[dict[str, Any]] = []
    strong_overlaps: list[dict[str, Any]] = []
    for component in components:
        component_bbox = component.get("bbox")
        if not (
            isinstance(component_bbox, list)
            and len(component_bbox) == 4
            and all(isinstance(value, int) for value in component_bbox)
        ):
            continue
        overlap = bbox_overlap_fraction(bbox, component_bbox)
        if overlap:
            max_overlap = max(max_overlap, overlap)
            overlap_row = {
                "box_id": component.get("box_id"),
                "kind": component.get("kind"),
                "asset_strategy": component.get("asset_strategy"),
                "overlap_fraction": overlap,
            }
            overlaps.append(overlap_row)
            if is_strong_coverage_component(component):
                max_strong_overlap = max(max_strong_overlap, overlap)
                strong_overlaps.append(overlap_row)
            else:
                weak_overlaps.append(overlap_row)
        sides = nearby_bbox_sides(bbox, component_bbox, margin=8)
        if sides and component.get("asset_strategy") in {"crop", "crop_nobg"}:
            edge_contacts.append(
                {
                    "box_id": component.get("box_id"),
                    "asset_strategy": component.get("asset_strategy"),
                    "sides": sides,
                }
            )

    overlaps.sort(key=lambda item: item["overlap_fraction"], reverse=True)
    weak_overlaps.sort(key=lambda item: item["overlap_fraction"], reverse=True)
    strong_overlaps.sort(key=lambda item: item["overlap_fraction"], reverse=True)
    coverage_status = "strongly_covered"
    if not overlaps or max_overlap < 0.25:
        coverage_status = "unassigned"
    elif weak_overlaps and max_strong_overlap < 0.25:
        coverage_status = "weakly_covered"

    suggestion = "inspect_high_diff_region"
    priority = 1
    if edge_contacts and max_overlap < 0.75:
        suggestion = "crop_boundary_check: high diff touches or sits just outside a crop/crop_nobg bbox; inspect whether the crop was cut incomplete."
        priority = 3
    elif coverage_status == "unassigned":
        suggestion = "missing_text_or_unmodeled_element: high diff is not covered by declared elements; inspect for missing text, glyph, or crop_nobg."
        priority = 2
    elif coverage_status == "weakly_covered":
        suggestion = "declared_region_review: high diff is only covered by a broad zone/panel/container; inspect the local tile for missing internal text, icons, connectors, or materially wrong structure."
        priority = 2
    elif overlaps[0].get("asset_strategy") == "svg_self_draw":
        suggestion = "declared_svg_region_diff: inspect missing characters, wrong text, or materially wrong SVG geometry; ignore tiny acceptable offsets."
        priority = 2

    return {
        "bbox": bbox,
        "area": area,
        "mean_abs_diff": round(mean_diff, 4),
        "max_overlap_fraction": round(max_overlap, 4),
        "max_strong_overlap_fraction": round(max_strong_overlap, 4),
        "coverage_status": coverage_status,
        "overlapping_elements": overlaps[:5],
        "weak_covering_elements": weak_overlaps[:5],
        "strong_covering_elements": strong_overlaps[:5],
        "near_crop_edges": edge_contacts[:5],
        "priority": priority,
        "suggestion": suggestion,
    }


def component_granularity_warnings(components: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for component in components:
        if component.get("asset_strategy") != "svg_self_draw":
            continue
        fraction = component.get("canvas_fraction")
        if not isinstance(fraction, (int, float)):
            continue
        kind = str(component.get("kind") or "").lower()
        warning: str | None = None
        if kind in weak_svg_kinds() and fraction >= 0.01:
            warning = "Broad structural/svg element; do not let it hide missing internal icons, cards, text, or connectors."
        elif fraction >= 0.035:
            warning = "Large svg_self_draw element; split into smaller semantic elements before trusting diff coverage."
        if warning is None:
            continue
        rows.append(
            {
                "box_id": component.get("box_id"),
                "label": component.get("label"),
                "kind": component.get("kind"),
                "asset_strategy": component.get("asset_strategy"),
                "bbox": component.get("bbox"),
                "area": component.get("area"),
                "canvas_fraction": fraction,
                "warning": warning,
            }
        )
    rows.sort(key=lambda item: item.get("canvas_fraction") or 0, reverse=True)
    return rows[:20]


def is_strong_coverage_component(component: dict[str, Any]) -> bool:
    if component.get("asset_strategy") in {"crop", "crop_nobg"}:
        return True
    kind = str(component.get("kind") or "").lower()
    fraction = component.get("canvas_fraction")
    if kind in weak_svg_kinds():
        return False
    if isinstance(fraction, (int, float)) and fraction >= 0.035:
        return False
    return True


def weak_svg_kinds() -> set[str]:
    return {
        "arrow",
        "background",
        "card",
        "connector",
        "container",
        "graph",
        "group",
        "label",
        "labels",
        "layer",
        "line",
        "module",
        "network",
        "panel",
        "region",
        "section",
        "text",
        "zone",
    }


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


def nearby_bbox_sides(region: list[int], bbox: list[int], margin: int) -> list[str]:
    rx, ry, rw, rh = region
    bx, by, bw, bh = bbox
    r_right = rx + rw
    r_bottom = ry + rh
    b_right = bx + bw
    b_bottom = by + bh
    vertical_overlap = ry < b_bottom and r_bottom > by
    horizontal_overlap = rx < b_right and r_right > bx
    sides: list[str] = []
    if vertical_overlap and abs(r_right - bx) <= margin:
        sides.append("left")
    if vertical_overlap and abs(rx - b_right) <= margin:
        sides.append("right")
    if horizontal_overlap and abs(r_bottom - by) <= margin:
        sides.append("top")
    if horizontal_overlap and abs(ry - b_bottom) <= margin:
        sides.append("bottom")
    return sides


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


def write_status(
    out_dir: Path,
    outputs: dict[str, Path],
    *,
    mode: str = "expert_mvp",
    expert_response: Path | None = None,
    notes: list[str] | None = None,
) -> Path:
    payload = {
        "schema": "happyfigure.edit.skill_run_status.v1",
        "status": "ok",
        "mode": mode,
        "outputs": {key: rel(out_dir, value) for key, value in outputs.items()},
        "notes": notes or [
            "MVP fallback preserves the source image as one crop.",
            "Full editable reconstruction requires the next Expert model pass.",
        ],
    }
    if expert_response is not None:
        payload["expert_response"] = rel(out_dir, expert_response)
    path = write_run_status(out_dir, payload)
    if "report" in outputs:
        write_report(out_dir)
    return path


def read_run_record(out_dir: Path) -> dict[str, Any]:
    path = out_dir / "run.json"
    if path.is_file():
        try:
            payload = read_json(path)
            if isinstance(payload, dict):
                return payload
        except Exception:
            pass
    return {"schema": "happyfigure.edit.run.v1"}


def write_run_status(out_dir: Path, status: dict[str, Any]) -> Path:
    record = read_run_record(out_dir)
    record["schema"] = "happyfigure.edit.run.v1"
    record["status"] = status
    path = out_dir / "run.json"
    write_json(path, record)
    stale = out_dir / "run_status.json"
    if stale.exists():
        stale.unlink()
    stale_manifest = out_dir / "run_manifest.json"
    if stale_manifest.exists():
        stale_manifest.unlink()
    return path


def read_run_status_text(out_dir: Path) -> str:
    record = read_run_record(out_dir)
    status = record.get("status")
    if isinstance(status, dict):
        return json.dumps(status, ensure_ascii=False, indent=2)
    return "run.json status will be available after status is written."


def rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return payload


if __name__ == "__main__":
    raise SystemExit(main())
