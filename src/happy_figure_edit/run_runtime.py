from __future__ import annotations

import base64
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from PIL import Image
import yaml

from . import candidate_reference, workflow
from .segmentation import arrows, ocr_text, sam3


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_AGENT_IMAGE_MAX_BYTES = 2_500_000
DEFAULT_AGENT_IMAGE_MAX_PIXELS = 2_200_000
DEFAULT_AGENT_IMAGE_MAX_LONG_EDGE = 1600
DEFAULT_AGENT_IMAGE_MIN_LONG_EDGE = 1200
DEFAULT_AGENT_IMAGE_INLINE_ORIGINAL_MAX_BYTES = 250_000
DEFAULT_AGENT_IMAGE_JPEG_QUALITY = 78
RUN_STAGES = [
    "prepare",
    "segment-icons",
    "detect-text",
    "detect-arrows",
    "summarize-candidates",
    "reconstruct_draft",
    "apply",
    "visual_revision",
    "package",
]


@dataclass(frozen=True)
class RunOptions:
    image: Path | None
    run_dir: Path
    out_dir: Path | None
    agent_mode: str
    agent_config: Path | None
    resume: bool
    until: str | None


class RuntimeHooks(Protocol):
    def prepare(self, image: Path, run_dir: Path) -> None: ...

    def segment_icons(self, run_dir: Path) -> None: ...

    def detect_text(self, run_dir: Path) -> None: ...

    def detect_arrows(self, run_dir: Path) -> None: ...

    def apply(self, run_dir: Path, response: Path) -> None: ...

    def package(self, run_dir: Path, out_dir: Path) -> None: ...


class DefaultHooks:
    def prepare(self, image: Path, run_dir: Path) -> None:
        old_argv = sys.argv
        try:
            sys.argv = ["hfe run prepare", "--image", str(image), "--out-dir", str(run_dir)]
            workflow.main()
        finally:
            sys.argv = old_argv

    def segment_icons(self, run_dir: Path) -> None:
        image = input_image_path(run_dir)
        old_argv = sys.argv
        try:
            sys.argv = [
                "hfe run segment-icons",
                "--image",
                str(image),
                "--out-dir",
                str(run_dir / "sam3"),
                "--prompts",
                "icon",
            ]
            sam3.main()
            candidate_reference.remove_legacy_overlays(run_dir)
        finally:
            sys.argv = old_argv

    def detect_text(self, run_dir: Path) -> None:
        ocr_text.detect_text_spans(input_image_path(run_dir), run_dir, write_overlay=False)
        candidate_reference.remove_legacy_overlays(run_dir)

    def detect_arrows(self, run_dir: Path) -> None:
        arrows.detect_arrow_candidates(input_image_path(run_dir), run_dir, write_overlay=False)
        candidate_reference.remove_legacy_overlays(run_dir)

    def apply(self, run_dir: Path, response: Path) -> None:
        workflow.apply_expert_response(run_dir, response)

    def package(self, run_dir: Path, out_dir: Path) -> None:
        workflow.package_run(run_dir, out_dir)


def log_progress(message: str) -> None:
    print(f"[hfe] {message}", file=sys.stderr, flush=True)


def resolve_project_paths(
    *,
    image: Path | None,
    output_root: Path,
    project_dir: Path | None,
) -> tuple[Path, Path]:
    if project_dir is not None:
        return project_dir / "work", project_dir / "delivery"
    if image is None:
        raise ValueError("--image is required unless --project-dir is provided")
    project = output_root / image.stem
    return project / "work", project / "delivery"


def run_workflow(options: RunOptions, *, hooks: RuntimeHooks | None = None) -> dict[str, Any]:
    """Run the workflow and persist a terminal failure record on exceptions."""
    try:
        return _run_workflow(options, hooks=hooks)
    except Exception as exc:
        run_dir = options.run_dir.expanduser().resolve()
        if run_dir.is_dir():
            manifest = load_manifest(run_dir)
            stage = failed_stage_name(manifest)
            details = {
                "error_type": type(exc).__name__,
                "error": str(exc)[:2000],
            }
            record_stage(run_dir, manifest, stage, "failed", details)
            result = {
                "status": "failed",
                "stage": stage,
                "error_type": details["error_type"],
                "error": details["error"],
                "run_dir": str(run_dir),
            }
            finish_manifest(run_dir, manifest, "failed", result)
            try:
                write_artifacts_index(run_dir, options.out_dir.expanduser().resolve() if options.out_dir else None)
            except OSError:
                pass
        raise


def _run_workflow(options: RunOptions, *, hooks: RuntimeHooks | None = None) -> dict[str, Any]:
    load_dotenv(PROJECT_ROOT / ".env")
    hooks = hooks or DefaultHooks()
    run_dir = options.run_dir.expanduser().resolve()
    out_dir = options.out_dir.expanduser().resolve() if options.out_dir is not None else None
    if options.agent_mode not in {"api", "host"}:
        raise ValueError("--agent-mode must be either 'api' or 'host'")
    if options.until is not None and options.until not in RUN_STAGES:
        raise ValueError(f"Unknown --until stage: {options.until}")
    run_dir.mkdir(parents=True, exist_ok=True)

    manifest = load_manifest(run_dir)
    if options.image is None and not (options.resume and (run_dir / "evidence.json").is_file()):
        raise ValueError("--image is required unless --resume is used with an existing evidence.json")

    if should_run_prepare(options, run_dir):
        log_progress(f"prepare: {options.image}")
        hooks.prepare(options.image.expanduser().resolve(strict=True), run_dir)  # type: ignore[union-attr]
        record_stage(run_dir, manifest, "prepare", "complete")
    else:
        log_progress("prepare: skipped existing evidence")
        record_stage(run_dir, manifest, "prepare", "skipped")
    if stop_at(options, "prepare"):
        return stop_result(run_dir, manifest, "prepare")

    if not (options.resume and candidate_stage_exists(run_dir, "sam_icons", run_dir / "sam3" / "sam_icon_crops.json")):
        log_progress("segment-icons: running SAM3 icon detection")
        hooks.segment_icons(run_dir)
        record_stage(run_dir, manifest, "segment-icons", "complete")
    else:
        log_progress("segment-icons: skipped existing SAM3 icon candidates")
        record_stage(run_dir, manifest, "segment-icons", "skipped")
    if stop_at(options, "segment-icons"):
        return stop_result(run_dir, manifest, "segment-icons")

    if not (options.resume and candidate_stage_exists(run_dir, "ocr_text_spans", run_dir / "ocr" / "text_spans.json")):
        log_progress("detect-text: running OCR text candidate detection")
        hooks.detect_text(run_dir)
        record_stage(run_dir, manifest, "detect-text", "complete")
    else:
        log_progress("detect-text: skipped existing OCR text candidates")
        record_stage(run_dir, manifest, "detect-text", "skipped")
    if stop_at(options, "detect-text"):
        return stop_result(run_dir, manifest, "detect-text")

    if not (options.resume and candidate_stage_exists(run_dir, "arrow_candidates", run_dir / "arrows" / "arrow_candidates.json")):
        log_progress("detect-arrows: running SAM3 arrow/line/connector detection")
        hooks.detect_arrows(run_dir)
        record_stage(run_dir, manifest, "detect-arrows", "complete")
    else:
        log_progress("detect-arrows: skipped existing arrow candidates")
        record_stage(run_dir, manifest, "detect-arrows", "skipped")
    if stop_at(options, "detect-arrows"):
        return stop_result(run_dir, manifest, "detect-arrows")

    log_progress("summarize-candidates: writing candidates.json, candidate reference, and arrow contact sheet")
    candidates_path = summarize_candidates(run_dir)
    source_image_path = input_image_path(run_dir)
    reference_path = candidate_reference.write_candidate_reference(source_image_path, run_dir)
    arrow_contact_sheet_path = candidate_reference.write_arrow_contact_sheet(source_image_path, run_dir)
    summarize_outputs = {"output": rel(run_dir, candidates_path), "candidate_reference": rel(run_dir, reference_path)}
    if arrow_contact_sheet_path is not None:
        summarize_outputs["arrow_contact_sheet"] = rel(run_dir, arrow_contact_sheet_path)
    record_stage(
        run_dir,
        manifest,
        "summarize-candidates",
        "complete",
        summarize_outputs,
    )
    if stop_at(options, "summarize-candidates"):
        return stop_result(run_dir, manifest, "summarize-candidates")

    response_path = run_dir / "expert_response.json"
    if not response_path.is_file():
        log_progress(f"reconstruct_draft: requesting model via {options.agent_mode}")
        model_result = run_model_stage("reconstruct_draft", options, run_dir, response_path)
        if model_result["status"] == "awaiting_model_response":
            record_stage(run_dir, manifest, "reconstruct_draft", "awaiting_model_response", model_result)
            write_artifacts_index(run_dir, out_dir)
            return finish_manifest(run_dir, manifest, "awaiting_model_response", model_result)
        record_stage(run_dir, manifest, "reconstruct_draft", "complete", model_result)
    else:
        log_progress("reconstruct_draft: skipped existing expert_response.json")
        validate_model_response_shape(read_json(response_path), run_dir, "reconstruct_draft")
        record_stage(run_dir, manifest, "reconstruct_draft", "skipped", {"response": rel(run_dir, response_path)})
    if stop_at(options, "reconstruct_draft"):
        return stop_result(run_dir, manifest, "reconstruct_draft")

    log_progress("apply: validating response and rendering SVG")
    hooks.apply(run_dir, response_path)
    record_stage(run_dir, manifest, "apply", "complete", {"response": rel(run_dir, response_path)})
    if stop_at(options, "apply"):
        return stop_result(run_dir, manifest, "apply")

    log_progress("visual_revision: checking quality report")
    revision_result = run_visual_revision_loop(options, run_dir, response_path, hooks, manifest)
    if revision_result["status"] in {"awaiting_model_response", "revision_limit_reached"}:
        write_artifacts_index(run_dir, out_dir)
        return finish_manifest(run_dir, manifest, revision_result["status"], revision_result)
    if stop_at(options, "visual_revision"):
        return stop_result(run_dir, manifest, "visual_revision")

    if out_dir is None:
        raise ValueError("--out-dir is required when running through package")
    log_progress(f"package: writing delivery files to {out_dir}")
    hooks.package(run_dir, out_dir)
    record_stage(run_dir, manifest, "package", "complete", {"out_dir": str(out_dir)})
    result = {
        "status": "complete",
        "run_dir": str(run_dir),
        "out_dir": str(out_dir),
        "revision_count": revision_result["revision_count"],
    }
    write_artifacts_index(run_dir, out_dir)
    return finish_manifest(run_dir, manifest, "complete", result)


def should_run_prepare(options: RunOptions, run_dir: Path) -> bool:
    return not (options.resume and (run_dir / "evidence.json").is_file())


def stop_at(options: RunOptions, stage: str) -> bool:
    return options.until == stage


def stop_result(run_dir: Path, manifest: dict[str, Any], stage: str) -> dict[str, Any]:
    result = {"status": "stopped", "until": stage, "run_dir": str(run_dir)}
    write_artifacts_index(run_dir, None)
    return finish_manifest(run_dir, manifest, "stopped", result)


def failed_stage_name(manifest: dict[str, Any]) -> str:
    """Return the next stage after the last recorded stage for failure reporting."""
    stages = manifest.get("stages")
    last = stages[-1] if isinstance(stages, list) and stages else {}
    if isinstance(last, dict) and last.get("status") == "failed" and last.get("name") in RUN_STAGES:
        return str(last["name"])
    recorded = last.get("name") if isinstance(last, dict) else None
    if recorded in RUN_STAGES:
        index = RUN_STAGES.index(recorded)
        if index + 1 < len(RUN_STAGES):
            return RUN_STAGES[index + 1]
    return RUN_STAGES[0]


def run_visual_revision_loop(
    options: RunOptions,
    run_dir: Path,
    response_path: Path,
    hooks: RuntimeHooks,
    manifest: dict[str, Any],
) -> dict[str, Any]:
    config = load_agent_config(options.agent_config) if options.agent_mode == "api" and options.agent_config else {}
    max_rounds = int(config.get("stages", {}).get("visual_revision", {}).get("max_rounds", 2) or 2)
    revision_count = 0
    while revision_count < max_rounds and quality_requests_revision(run_dir):
        model_result = run_model_stage("visual_revision", options, run_dir, response_path)
        if model_result["status"] == "awaiting_model_response":
            record_stage(run_dir, manifest, "visual_revision", "awaiting_model_response", model_result)
            return model_result
        revision_count += 1
        hooks.apply(run_dir, response_path)
        record_stage(run_dir, manifest, "visual_revision", "complete", {"round": revision_count})
    if revision_count == 0:
        record_stage(run_dir, manifest, "visual_revision", "skipped", {"reason": "quality did not request revision"})
    if revision_count >= max_rounds and quality_requests_revision(run_dir):
        result = {
            "status": "revision_limit_reached",
            "stage": "visual_revision",
            "revision_count": revision_count,
            "max_rounds": max_rounds,
            "run_dir": str(run_dir),
        }
        record_stage(run_dir, manifest, "visual_revision", "revision_limit_reached", result)
        return result
    return {"status": "complete", "revision_count": revision_count}


def quality_requests_revision(run_dir: Path) -> bool:
    path = run_dir / "quality_report.json"
    if not path.is_file():
        return False
    try:
        payload = read_json(path)
    except Exception:
        return False
    return bool(payload.get("needs_revision") or payload.get("workflow_revision_required"))


def run_model_stage(stage: str, options: RunOptions, run_dir: Path, response_path: Path) -> dict[str, Any]:
    request_path = write_agent_request(stage, options, run_dir)
    if options.agent_mode == "host":
        host_response = model_response_path(run_dir, stage)
        if not host_response.is_file():
            return {
                "status": "awaiting_model_response",
                "mode": "host",
                "stage": stage,
                "request": rel(run_dir, request_path),
                "expected_response": rel(run_dir, host_response),
            }
        response = load_model_response(host_response)
        write_valid_model_response(stage, response, run_dir, response_path)
        return {"status": "complete", "mode": "host", "stage": stage, "response": rel(run_dir, response_path)}

    config = load_agent_config(required_config(options.agent_config))
    response = call_model_provider(config, stage, request_path, run_dir)
    write_valid_model_response(stage, response, run_dir, response_path)
    return {"status": "complete", "mode": "api", "stage": stage, "response": rel(run_dir, response_path)}


def model_dir(run_dir: Path) -> Path:
    return run_dir / "model"


def model_request_path(run_dir: Path, stage: str) -> Path:
    return model_dir(run_dir) / "requests" / f"{stage}.json"


def model_response_path(run_dir: Path, stage: str) -> Path:
    return model_dir(run_dir) / "responses" / f"{stage}.json"


def model_images_dir(run_dir: Path) -> Path:
    return model_dir(run_dir) / "images"


def model_api_calls_path(run_dir: Path) -> Path:
    return model_dir(run_dir) / "api_calls.jsonl"


def write_valid_model_response(stage: str, response: dict[str, Any], run_dir: Path, response_path: Path) -> None:
    response_copy = model_response_path(run_dir, stage)
    invalid_copy = model_response_path(run_dir, f"{stage}.invalid")
    response_copy.parent.mkdir(parents=True, exist_ok=True)
    try:
        validate_model_response_shape(response, run_dir, stage)
    except RuntimeError:
        write_json(invalid_copy, response)
        raise
    if invalid_copy.exists():
        invalid_copy.unlink()
    write_json(response_path, response)
    write_json(response_copy, response)


def validate_model_response_shape(response: dict[str, Any], run_dir: Path, stage: str) -> None:
    errors: list[str] = []
    if response.get("schema") != "happyfigure.edit.expert_response.v1":
        errors.append("schema must be happyfigure.edit.expert_response.v1")
    analysis = response.get("element_analysis")
    if not isinstance(analysis, dict):
        errors.append("element_analysis must be an object")
    else:
        if analysis.get("schema") != "happyfigure.edit.element_analysis.v1":
            errors.append("element_analysis.schema must be happyfigure.edit.element_analysis.v1")
        canvas = analysis.get("canvas")
        if not isinstance(canvas, dict):
            errors.append("element_analysis.canvas must be an object")
        else:
            width, height = evidence_image_size(run_dir)
            if width is not None and canvas.get("width") != width:
                errors.append(f"element_analysis.canvas.width must be {width}")
            if height is not None and canvas.get("height") != height:
                errors.append(f"element_analysis.canvas.height must be {height}")
            if width is None and not isinstance(canvas.get("width"), int):
                errors.append("element_analysis.canvas.width must be an integer")
            if height is None and not isinstance(canvas.get("height"), int):
                errors.append("element_analysis.canvas.height must be an integer")
        elements = analysis.get("elements")
        if not isinstance(elements, list) or not elements:
            errors.append("element_analysis.elements must be a non-empty list")
        if not isinstance(analysis.get("review"), dict):
            errors.append("element_analysis.review must be an object")
        if not isinstance(analysis.get("strategy_summary"), str) or not analysis.get("strategy_summary", "").strip():
            errors.append("element_analysis.strategy_summary must be a non-empty string")
    if not isinstance(response.get("svg"), str) or not response.get("svg", "").lstrip().startswith("<svg"):
        errors.append("svg must be an SVG string starting with <svg")
    if not isinstance(response.get("notes"), list):
        errors.append("notes must be a list")
    if errors:
        raise RuntimeError(f"Invalid model response for {stage}: " + "; ".join(errors))


def evidence_image_size(run_dir: Path) -> tuple[int | None, int | None]:
    evidence = read_json_if_exists(run_dir / "evidence.json", {})
    image = evidence.get("image") if isinstance(evidence.get("image"), dict) else {}
    width = image.get("width") if isinstance(image, dict) else None
    height = image.get("height") if isinstance(image, dict) else None
    return (width if isinstance(width, int) else None, height if isinstance(height, int) else None)


def required_config(path: Path | None) -> Path:
    if path is not None:
        return path
    default = PROJECT_ROOT / "agents" / "openai.yaml"
    if default.is_file():
        return default
    raise ValueError("--agent-config is required for --agent-mode api")


def write_agent_request(stage: str, options: RunOptions, run_dir: Path) -> Path:
    config = load_agent_config(options.agent_config) if options.agent_config and options.agent_config.is_file() else {}
    stage_config = config.get("stages", {}).get(stage, {}) if isinstance(config.get("stages"), dict) else {}
    prompt_path = resolve_repo_path(stage_config.get("prompt") or f"prompts/{stage}.md")
    prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.is_file() else ""
    artifacts = agent_artifacts(run_dir, stage)
    visual_kwargs = {
        "max_bytes": int_setting(stage_config, "agent_image_max_bytes", "HFE_AGENT_IMAGE_MAX_BYTES", DEFAULT_AGENT_IMAGE_MAX_BYTES),
        "max_pixels": int_setting(stage_config, "agent_image_max_pixels", "HFE_AGENT_IMAGE_MAX_PIXELS", DEFAULT_AGENT_IMAGE_MAX_PIXELS),
        "max_long_edge": int_setting(stage_config, "agent_image_max_long_edge", "HFE_AGENT_IMAGE_MAX_LONG_EDGE", DEFAULT_AGENT_IMAGE_MAX_LONG_EDGE),
        "min_long_edge": int_setting(stage_config, "agent_image_min_long_edge", "HFE_AGENT_IMAGE_MIN_LONG_EDGE", DEFAULT_AGENT_IMAGE_MIN_LONG_EDGE),
        "inline_original_max_bytes": int_setting(
            stage_config,
            "agent_image_inline_original_max_bytes",
            "HFE_AGENT_IMAGE_INLINE_ORIGINAL_MAX_BYTES",
            DEFAULT_AGENT_IMAGE_INLINE_ORIGINAL_MAX_BYTES,
        ),
        "jpeg_quality": int_setting(stage_config, "agent_image_jpeg_quality", "HFE_AGENT_IMAGE_JPEG_QUALITY", DEFAULT_AGENT_IMAGE_JPEG_QUALITY),
    }
    visual_input = None
    original_image = artifacts.get("original_image")
    if isinstance(original_image, str) and Path(original_image).is_file():
        visual_input = build_model_visual_input(run_dir, stage, Path(original_image), **visual_kwargs)
    candidate_reference_visual_input = None
    candidate_reference_path = run_dir / "candidate_reference.png"
    if candidate_reference_path.is_file():
        candidate_reference_visual_input = build_model_visual_input(
            run_dir, f"{stage}_candidate_reference", candidate_reference_path, **visual_kwargs
        )
    extra_visual_inputs: dict[str, dict[str, Any]] = {}
    for artifact_name in ["arrow_contact_sheet", "rendered", "diff"]:
        artifact_ref_value = artifacts.get(artifact_name)
        if not isinstance(artifact_ref_value, str):
            continue
        artifact_path = run_dir / artifact_ref_value
        if artifact_path.is_file():
            extra_visual_inputs[artifact_name] = build_model_visual_input(
                run_dir, f"{stage}_{artifact_name}", artifact_path, **visual_kwargs
            )
    payload = {
        "schema": "happyfigure.edit.agent_request.v1",
        "stage": stage,
        "agent_mode": options.agent_mode,
        "response_schema": stage_config.get("response_schema", "happyfigure.edit.expert_response.v1"),
        "prompt_path": rel(PROJECT_ROOT, prompt_path) if prompt_path.exists() else str(prompt_path),
        "prompt": prompt,
        "runtime_contract": runtime_contract(stage),
        "run_dir": str(run_dir),
        "artifacts": artifacts,
        "visual_input": visual_input,
        "candidate_reference_visual_input": candidate_reference_visual_input,
        "extra_visual_inputs": extra_visual_inputs,
        "embedded_artifacts": embedded_agent_artifacts(run_dir, artifacts),
    }
    path = model_request_path(run_dir, stage)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload)
    return path


def build_model_visual_input(
    run_dir: Path,
    stage: str,
    image_path: Path,
    *,
    max_bytes: int = DEFAULT_AGENT_IMAGE_MAX_BYTES,
    max_pixels: int = DEFAULT_AGENT_IMAGE_MAX_PIXELS,
    max_long_edge: int = DEFAULT_AGENT_IMAGE_MAX_LONG_EDGE,
    min_long_edge: int = DEFAULT_AGENT_IMAGE_MIN_LONG_EDGE,
    inline_original_max_bytes: int = DEFAULT_AGENT_IMAGE_INLINE_ORIGINAL_MAX_BYTES,
    jpeg_quality: int = DEFAULT_AGENT_IMAGE_JPEG_QUALITY,
) -> dict[str, Any]:
    image_path = image_path.expanduser().resolve()
    with Image.open(image_path) as image:
        width, height = image.size
        source = image.convert("RGBA" if image.mode == "RGBA" else "RGB")
    original_bytes = image_path.stat().st_size
    pixels = width * height
    base = {
        "schema": "happyfigure.edit.visual_input.v1",
        "stage": stage,
        "original_image": str(image_path),
        "original_size": [width, height],
        "original_file_size_bytes": original_bytes,
        "coordinate_system_required": "original_image_pixels",
        "thresholds": {
            "max_bytes": max_bytes,
            "max_pixels": max_pixels,
            "max_long_edge": max_long_edge,
            "min_long_edge": min_long_edge,
        },
    }
    if original_bytes <= max_bytes and pixels <= max_pixels and original_bytes <= inline_original_max_bytes:
        return {
            **base,
            "kind": "original",
            "image": str(image_path),
            "preview_size": [width, height],
            "preview_file_size_bytes": original_bytes,
            "scale_x": 1.0,
            "scale_y": 1.0,
        }

    model_images = model_images_dir(run_dir)
    model_images.mkdir(parents=True, exist_ok=True)
    preview_path = model_images / f"{stage}.jpg"

    if pixels <= max_pixels:
        save_optimized_jpeg(source, preview_path, quality=jpeg_quality)
        optimized_bytes = preview_path.stat().st_size
        if optimized_bytes <= max_bytes:
            return {
                **base,
                "kind": "optimized_original_size",
                "image": rel(run_dir, preview_path),
                "preview_size": [width, height],
                "preview_file_size_bytes": optimized_bytes,
                "scale_x": 1.0,
                "scale_y": 1.0,
            }

    target_long_edge = model_preview_long_edge(width, height, max_pixels, max_long_edge, min_long_edge)
    while True:
        preview_size = scaled_size(width, height, target_long_edge)
        preview = source.resize(preview_size, resampling_filter())
        save_optimized_jpeg(preview, preview_path, quality=jpeg_quality)
        preview_bytes = preview_path.stat().st_size
        if preview_bytes <= max_bytes or target_long_edge <= min_long_edge:
            break
        next_edge = max(min_long_edge, int(target_long_edge * 0.875))
        if next_edge == target_long_edge:
            break
        target_long_edge = next_edge

    return {
        **base,
        "kind": "downsampled_preview",
        "image": rel(run_dir, preview_path),
        "preview_size": [preview_size[0], preview_size[1]],
        "preview_file_size_bytes": preview_bytes,
        "scale_x": round(preview_size[0] / width, 6),
        "scale_y": round(preview_size[1] / height, 6),
    }


def model_preview_long_edge(
    width: int,
    height: int,
    max_pixels: int,
    max_long_edge: int,
    min_long_edge: int,
) -> int:
    long_edge = max(width, height)
    target = min(long_edge, max_long_edge)
    pixels = width * height
    if pixels > max_pixels > 0:
        pixel_scale = (max_pixels / pixels) ** 0.5
        target = min(target, max(1, int(long_edge * pixel_scale)))
    return max(1, min(long_edge, max(min_long_edge, target)))


def scaled_size(width: int, height: int, target_long_edge: int) -> tuple[int, int]:
    long_edge = max(width, height)
    if target_long_edge >= long_edge:
        return width, height
    scale = target_long_edge / long_edge
    return max(1, round(width * scale)), max(1, round(height * scale))


def save_optimized_jpeg(image: Image.Image, path: Path, *, quality: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rgb = image.convert("RGB")
    rgb.save(path, format="JPEG", quality=max(35, min(95, quality)), optimize=True, progressive=True)


def resampling_filter() -> int:
    return getattr(getattr(Image, "Resampling", Image), "LANCZOS")


def runtime_contract(stage: str) -> dict[str, Any]:
    contract: dict[str, Any] = {
        "schema": "happyfigure.edit.runtime_contract.v1",
        "stage": stage,
        "svg_asset_handling": (
            "hfe apply inserts raster image references for crop/crop_nobg elements "
            "that are present after deterministic asset merging."
        ),
    }
    if stage == "reconstruct_draft":
        contract.update(
            {
                "sam_icon_crops_auto_merged_by_apply": True,
                "arrow_candidates_require_model_svg_or_mask_fallback": True,
                "model_output_scope": (
                    "Do not enumerate unchanged SAM_ICON candidates in element_analysis or SVG. "
                    "hfe apply automatically merges candidates.json sam_icons as locked crop_nobg assets. "
                    "Reconstruct every visible arrow as model-authored SVG geometry. Detected ARR candidates count as "
                    "vectorized only when element_analysis and the SVG both carry the same ARR id; otherwise hfe apply "
                    "falls back to the candidate's locked mask-backed crop_nobg asset. "
                    "Only mention a SAM_ICON id if you need to override a clearly wrong bbox or classification; "
                    "use ARR ids for every detected arrow and AI_ARROW ids for visually discovered arrows."
                ),
            }
        )
    return contract


def agent_artifacts(run_dir: Path, stage: str) -> dict[str, Any]:
    artifacts: dict[str, Any] = {
        "evidence": artifact_ref(run_dir, "evidence.json"),
        "candidates": artifact_ref(run_dir, "candidates.json"),
        "candidate_reference": artifact_ref(run_dir, "candidate_reference.png"),
        "arrow_contact_sheet": artifact_ref(run_dir, candidate_reference.ARROW_CONTACT_SHEET_REL_PATH),
        "original_image": str(input_image_path(run_dir)) if (run_dir / "evidence.json").is_file() else None,
    }
    if stage == "visual_revision":
        artifacts.update(
            {
                "current_response": artifact_ref(run_dir, "expert_response.json"),
                "rendered": artifact_ref(run_dir, "rendered.png"),
                "diff": artifact_ref(run_dir, "diff.png"),
                "quality_report": artifact_ref(run_dir, "quality_report.json"),
            }
        )
    return artifacts


def artifact_ref(run_dir: Path, rel_path: str) -> str | None:
    path = run_dir / rel_path
    return rel_path if path.exists() else None


def embedded_agent_artifacts(run_dir: Path, artifacts: dict[str, Any]) -> dict[str, Any]:
    embedded: dict[str, Any] = {}
    for name, ref in artifacts.items():
        if not isinstance(ref, str):
            continue
        path = Path(ref)
        if path.is_absolute():
            continue
        artifact_path = run_dir / path
        if not artifact_path.is_file():
            continue
        suffix = artifact_path.suffix.lower()
        if suffix == ".json":
            embedded[name] = read_json(artifact_path)
        elif suffix in {".txt", ".md"}:
            embedded[name] = artifact_path.read_text(encoding="utf-8")
    candidates = embedded.get("candidates")
    if isinstance(candidates, dict):
        embedded["candidate_summary"] = candidate_summary_from_candidates(candidates)
    quality_report = embedded.get("quality_report")
    if isinstance(quality_report, dict):
        embedded["quality_summary"] = workflow.build_quality_summary_text(quality_report)
    return embedded


def call_model_provider(config: dict[str, Any], stage: str, request_path: Path, run_dir: Path) -> dict[str, Any]:
    provider = str(config.get("provider") or "").strip().lower()
    stage_config = config.get("stages", {}).get(stage, {}) if isinstance(config.get("stages"), dict) else {}
    started = time.time()
    if provider == "openai":
        usage: dict[str, Any] = {}
        try:
            response = call_openai(stage_config, request_path, usage_out=usage)
            append_api_call(run_dir, stage, provider, stage_config, request_path, started, "ok", usage=usage)
            return response
        except Exception as exc:
            append_api_call(run_dir, stage, provider, stage_config, request_path, started, "error", error=str(exc))
            raise
    raise ValueError(f"Unsupported agent provider: {provider!r}")


def call_openai(
    stage_config: dict[str, Any],
    request_path: Path,
    *,
    http_post_json: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
    api_key: str | None = None,
    usage_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    model = str(stage_config.get("model") or "").strip()
    if not model or "${" in model:
        raise RuntimeError("OpenAI stage config must define model, for example ${HFE_RECONSTRUCT_MODEL}.")
    api_key = (api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")).strip()
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is required for agent provider 'openai'.")
    request = read_json(request_path)
    request_for_model = model_request_payload(request)
    content: list[dict[str, Any]] = [
        {
            "type": "input_text",
            "text": (
                f"{request.get('prompt', '')}\n\n"
                "Return the requested JSON only.\n\n"
                f"Agent request:\n{json.dumps(request_for_model, ensure_ascii=False, separators=(',', ':'))}"
            ),
        }
    ]
    image_paths = model_image_paths(request)
    for image in image_paths:
        content.append({"type": "input_image", "image_url": image_data_url(image)})
    body: dict[str, Any] = {"model": model, "input": [{"role": "user", "content": content}]}
    if bool_setting(stage_config, "strict_response_schema", "HFE_STRICT_RESPONSE_SCHEMA", True):
        body["text"] = {
            "format": {
                "type": "json_schema",
                "name": "happyfigure_edit_expert_response_v1",
                "strict": True,
                "schema": expert_response_json_schema(),
            }
        }
    reasoning_effort = str(stage_config.get("model_reasoning_effort") or os.environ.get("HFE_MODEL_REASONING_EFFORT") or "").strip()
    if reasoning_effort and "${" not in reasoning_effort:
        body["reasoning"] = {"effort": reasoning_effort}
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "curl/8.7.1",
        "Accept": "*/*",
    }
    url = responses_url(str(stage_config.get("api_base_url") or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com"))
    max_retries = int_setting(stage_config, "max_retries", "HFE_API_MAX_RETRIES", 2)
    retry_backoff = float_setting(stage_config, "retry_backoff_seconds", "HFE_API_RETRY_BACKOFF_SECONDS", 2.0)
    timeout = float_setting(stage_config, "api_timeout_seconds", "HFE_API_TIMEOUT_SECONDS", 180.0)
    http_call = http_post_json or (lambda call_url, call_body, call_headers: post_json(call_url, call_body, call_headers, timeout=timeout))
    print(
        f"[hfe api] calling Responses API stage={request.get('stage')} model={model} "
        f"images={len(image_paths)} strict_schema={'text' in body} timeout={timeout:g}s",
        file=sys.stderr,
        flush=True,
    )
    try:
        payload = call_openai_body(
            http_call,
            url,
            body,
            headers,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff,
        )
    except StrictResponseSchemaUnsupported:
        fallback_body = {key: value for key, value in body.items() if key != "text"}
        payload = call_openai_body(
            http_call,
            url,
            fallback_body,
            headers,
            max_retries=max_retries,
            retry_backoff_seconds=retry_backoff,
        )
    text = extract_response_text(payload)
    if usage_out is not None and isinstance(payload.get("usage"), dict):
        usage_out.update(normalize_api_usage(payload["usage"]))
    return json.loads(text)


def model_request_payload(request: dict[str, Any]) -> dict[str, Any]:
    payload = dict(request)
    payload.pop("prompt", None)
    return payload


class StrictResponseSchemaUnsupported(RuntimeError):
    pass


def call_openai_body(
    http_call: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]],
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    *,
    max_retries: int,
    retry_backoff_seconds: float,
) -> dict[str, Any]:
    def operation() -> dict[str, Any]:
        try:
            payload = http_call(url, body, headers)
            raise_for_provider_error(payload)
            return payload
        except Exception as exc:
            if "text" in body and is_strict_response_schema_fallback_error(exc):
                raise StrictResponseSchemaUnsupported(str(exc)) from exc
            raise

    return call_with_retries(
        operation,
        max_retries=max_retries,
        retry_backoff_seconds=retry_backoff_seconds,
    )


def is_strict_response_schema_fallback_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return any(
        token in message
        for token in [
            "invalid_json_schema",
            "text.format.schema",
            "response_format",
            "structured output",
            "stream did not contain a response payload",
        ]
    )


def call_with_retries(
    operation: Callable[[], dict[str, Any]],
    *,
    max_retries: int,
    retry_backoff_seconds: float,
) -> dict[str, Any]:
    attempt = 0
    while True:
        try:
            return operation()
        except Exception as exc:
            if attempt >= max_retries or not is_transient_api_error(exc):
                raise
            delay = retry_backoff_seconds * (2**attempt)
            print(
                f"[hfe api] retrying request after network setup error "
                f"({attempt + 1}/{max_retries}): {exc}",
                file=sys.stderr,
            )
            if delay > 0:
                time.sleep(delay)
            attempt += 1


def is_transient_api_error(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if not isinstance(exc, urllib.error.URLError):
        return False
    message = str(getattr(exc, "reason", exc)).lower()
    retryable_network_setup_tokens = [
        "temporary failure in name resolution",
        "name or service not known",
        "nodename nor servname",
        "connection refused",
        "network is unreachable",
    ]
    return any(token in message for token in retryable_network_setup_tokens)


def post_json(url: str, body: dict[str, Any], headers: dict[str, str], *, timeout: float = 180.0) -> dict[str, Any]:
    data = json.dumps(body, ensure_ascii=False).encode()
    http_request = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(http_request, timeout=timeout) as response:
            if "text/event-stream" in (response.headers.get("Content-Type") or ""):
                return read_responses_sse(response)
            text = response.read().decode("utf-8")
            return json.loads(text)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenAI Responses API failed: HTTP {exc.code}: {detail}") from exc


def read_responses_sse(response: Any) -> dict[str, Any]:
    latest_response: dict[str, Any] | None = None
    output_text_parts: list[str] = []
    raw_sample: list[str] = []
    while True:
        raw_line = response.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if line and len(raw_sample) < 12:
            raw_sample.append(line[:500])
        if not line.startswith("data:"):
            continue
        parsed = parse_responses_sse_data(line.removeprefix("data:").strip(), output_text_parts)
        if parsed is not None:
            latest_response = parsed
            if parsed.get("status") == "completed":
                return parsed
    if output_text_parts:
        return {"output_text": "".join(output_text_parts)}
    if latest_response is not None:
        return latest_response
    raise RuntimeError("OpenAI Responses API stream did not contain a response payload. " + format_sse_sample(raw_sample))


def parse_responses_sse(text: str) -> dict[str, Any]:
    latest_response: dict[str, Any] | None = None
    output_text_parts: list[str] = []
    raw_sample: list[str] = []
    for line in text.splitlines():
        if line and len(raw_sample) < 12:
            raw_sample.append(line[:500])
        if not line.startswith("data:"):
            continue
        data = line.removeprefix("data:").strip()
        parsed = parse_responses_sse_data(data, output_text_parts)
        if parsed is not None:
            latest_response = parsed
            if parsed.get("status") == "completed":
                return parsed
    if output_text_parts:
        return {"output_text": "".join(output_text_parts)}
    if latest_response is not None:
        return latest_response
    raise RuntimeError("OpenAI Responses API stream did not contain a response payload. " + format_sse_sample(raw_sample))


def format_sse_sample(lines: list[str]) -> str:
    if not lines:
        return "No SSE data lines were received."
    return "raw stream sample: " + " | ".join(lines)


def parse_responses_sse_data(data: str, output_text_parts: list[str]) -> dict[str, Any] | None:
    if not data or data == "[DONE]":
        return None
    payload = json.loads(data)
    if not isinstance(payload, dict):
        return None
    if payload.get("type") == "response.output_text.delta":
        delta = payload.get("delta")
        if isinstance(delta, str):
            output_text_parts.append(delta)
    response = payload.get("response")
    if isinstance(response, dict):
        if output_text_parts and not response.get("output"):
            response["output_text"] = "".join(output_text_parts)
        return response
    return None


def responses_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if not base:
        base = "https://api.openai.com"
    if base.endswith("/responses"):
        return base
    if base.endswith("/v1"):
        return f"{base}/responses"
    return f"{base}/v1/responses"


def image_data_url(path: Path) -> str:
    suffix = path.suffix.lower()
    media = "image/jpeg" if suffix in {".jpg", ".jpeg"} else "image/png"
    return f"data:{media};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def expert_response_json_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema", "element_analysis", "svg", "notes"],
        "properties": {
            "schema": {"type": "string", "enum": ["happyfigure.edit.expert_response.v1"]},
            "element_analysis": {
                "type": "object",
                "additionalProperties": False,
                "required": ["schema", "source", "canvas", "strategy_summary", "elements", "review"],
                "properties": {
                    "schema": {"type": "string", "enum": ["happyfigure.edit.element_analysis.v1"]},
                    "source": {"type": "string"},
                    "canvas": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["width", "height"],
                        "properties": {
                            "width": {"type": "integer", "minimum": 1},
                            "height": {"type": "integer", "minimum": 1},
                        },
                    },
                    "strategy_summary": {"type": "string"},
                    "elements": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": [
                                "box_id",
                                "source_candidate_ids",
                                "bbox",
                                "kind",
                                "asset_strategy",
                                "text",
                                "confidence",
                                "reason",
                                "evidence",
                            ],
                            "properties": {
                                "box_id": {"type": "string"},
                                "source_candidate_ids": {"type": "array", "items": {"type": "string"}},
                                "bbox": {
                                    "type": "array",
                                    "minItems": 4,
                                    "maxItems": 4,
                                    "items": {"type": "integer"},
                                },
                                "kind": {"type": "string"},
                                "asset_strategy": {"type": "string", "enum": ["svg_self_draw", "crop", "crop_nobg"]},
                                "text": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                                "confidence": {"anyOf": [{"type": "string"}, {"type": "number"}]},
                                "reason": {"type": "string"},
                                "evidence": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                    "review": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["status", "notable_adjustments"],
                        "properties": {
                            "status": {"type": "string"},
                            "notable_adjustments": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
            },
            "svg": {"type": "string"},
            "notes": {"type": "array", "items": {"type": "string"}},
        },
    }


def model_image_paths(request: dict[str, Any]) -> list[Path]:
    paths: list[Path] = []
    for key in ["visual_input", "candidate_reference_visual_input"]:
        path = visual_input_image_path(request, key)
        if path is not None and path not in paths:
            paths.append(path)
    extra_visual_inputs = request.get("extra_visual_inputs")
    if isinstance(extra_visual_inputs, dict):
        for key in ["arrow_contact_sheet", "rendered", "diff"]:
            visual_input = extra_visual_inputs.get(key)
            if not isinstance(visual_input, dict):
                continue
            path = visual_input_image_path({**request, key: visual_input}, key)
            if path is not None and path not in paths:
                paths.append(path)
    if paths:
        return paths
    fallback = original_artifact_image_path(request)
    return [fallback] if fallback is not None else []


def visual_input_image_path(request: dict[str, Any], key: str) -> Path | None:
    run_dir = Path(str(request.get("run_dir"))).expanduser() if request.get("run_dir") else None
    visual_input = request.get(key)
    if isinstance(visual_input, dict) and isinstance(visual_input.get("image"), str):
        path = Path(visual_input["image"]).expanduser()
        if not path.is_absolute() and run_dir is not None:
            path = run_dir / path
        if path.is_file():
            return path.resolve()
    return None


def original_artifact_image_path(request: dict[str, Any]) -> Path | None:
    artifacts = request.get("artifacts")
    image = artifacts.get("original_image") if isinstance(artifacts, dict) else None
    if isinstance(image, str):
        path = Path(image).expanduser()
        if path.is_file():
            return path.resolve()
    return None


def extract_response_text(payload: dict[str, Any]) -> str:
    raise_for_provider_error(payload)
    output_text = payload.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()
    for item in payload.get("output", []) if isinstance(payload.get("output"), list) else []:
        for content in item.get("content", []) if isinstance(item, dict) and isinstance(item.get("content"), list) else []:
            if isinstance(content, dict):
                text = content.get("text")
                if isinstance(text, str) and text.strip():
                    return text.strip()
    raise RuntimeError("OpenAI response did not contain output JSON text.")


def raise_for_provider_error(payload: dict[str, Any]) -> None:
    error = payload.get("error")
    if not error:
        return
    if isinstance(error, dict):
        error_type = str(error.get("type") or "provider_error")
        message = str(error.get("message") or error)
    else:
        error_type = "provider_error"
        message = str(error)
    message = compact_error_message(message)
    raise RuntimeError(f"OpenAI Responses API provider error ({error_type}): {message}")


def compact_error_message(message: str, *, limit: int = 600) -> str:
    normalized = " ".join(message.split())
    return normalized if len(normalized) <= limit else normalized[:limit] + "...(truncated)"


def append_api_call(
    run_dir: Path,
    stage: str,
    provider: str,
    stage_config: dict[str, Any],
    request_path: Path,
    started: float,
    status: str,
    error: str | None = None,
    usage: dict[str, Any] | None = None,
) -> None:
    record = {
        "schema": "happyfigure.edit.api_call.v1",
        "stage": stage,
        "provider": provider,
        "model": stage_config.get("model"),
        "request": rel(run_dir, request_path),
        "status": status,
        "elapsed_ms": round((time.time() - started) * 1000, 2),
    }
    if error:
        record["error"] = error
    if usage:
        record["usage"] = usage
    path = model_api_calls_path(run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def normalize_api_usage(usage: dict[str, Any]) -> dict[str, Any]:
    output_details = usage.get("output_tokens_details")
    reasoning_tokens = output_details.get("reasoning_tokens") if isinstance(output_details, dict) else None
    normalized = {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": usage.get("total_tokens"),
    }
    return {key: value for key, value in normalized.items() if isinstance(value, int)}


def load_model_response(path: Path) -> dict[str, Any]:
    payload = read_json(path)
    if isinstance(payload.get("expert_response"), dict):
        payload = payload["expert_response"]
    if payload.get("schema") != "happyfigure.edit.expert_response.v1":
        raise ValueError(f"Model response must use schema happyfigure.edit.expert_response.v1: {path}")
    return payload


def candidate_stage_exists(run_dir: Path, key: str, legacy_path: Path) -> bool:
    candidates_path = run_dir / "candidates.json"
    if candidates_path.is_file():
        payload = read_json(candidates_path)
        rows = payload.get(key)
        return isinstance(rows, list)
    return legacy_path.is_file()


def summarize_candidates(run_dir: Path) -> Path:
    payload = build_candidates_payload(run_dir)
    path = run_dir / "candidates.json"
    write_json(path, payload)
    stale_summary = run_dir / "candidate_summary.json"
    if stale_summary.exists():
        stale_summary.unlink()
    remove_merged_candidate_artifacts(run_dir)
    return path


def build_candidates_payload(run_dir: Path) -> dict[str, Any]:
    existing = run_dir / "candidates.json"
    legacy_inputs = [
        run_dir / "sam3" / "sam_icon_crops.json",
        run_dir / "sam3" / "sam_icon_text_risks.json",
        run_dir / "ocr" / "text_spans.json",
        run_dir / "arrows" / "arrow_candidates.json",
    ]
    if existing.is_file() and not any(path.is_file() for path in legacy_inputs):
        payload = read_json(existing)
        if payload.get("schema") == "happyfigure.edit.candidates.v1":
            return payload
    sam = read_json_if_exists(run_dir / "sam3" / "sam_icon_crops.json", {})
    risks = read_json_if_exists(run_dir / "sam3" / "sam_icon_text_risks.json", {})
    ocr = read_json_if_exists(run_dir / "ocr" / "text_spans.json", {})
    arrow_payload = read_json_if_exists(run_dir / "arrows" / "arrow_candidates.json", {})
    sam_elements = sam.get("elements", []) if isinstance(sam.get("elements"), list) else []
    risk_elements = risks.get("elements", []) if isinstance(risks.get("elements"), list) else []
    spans = ocr.get("spans", []) if isinstance(ocr.get("spans"), list) else []
    arrow_candidates = (
        arrow_payload.get("candidates", []) if isinstance(arrow_payload.get("candidates"), list) else []
    )
    return {
        "schema": "happyfigure.edit.candidates.v1",
        "counts": {
            "sam_icons": len(sam_elements),
            "ocr_text_spans": len(spans),
            "arrow_candidates": len(arrow_candidates),
            "sam_icon_text_risks": len(risk_elements),
        },
        "sam_icons": [
            {
                **row,
                "reference_label": reference_label(row.get("box_id"), "I"),
                "asset_strategy": row.get("asset_strategy", "crop_nobg"),
            }
            for row in sam_elements
            if isinstance(row, dict)
        ],
        "ocr_text_spans": [
            {
                **row,
                "reference_label": reference_label(row.get("text_id"), "T"),
            }
            for row in spans
            if isinstance(row, dict)
        ],
        "arrow_candidates": [
            normalized_arrow_candidate(row)
            for row in arrow_candidates
            if isinstance(row, dict)
        ],
        "risk_items": risk_elements,
        "notes": [
            "OCR spans are evidence, not automatic SVG text.",
            "SAM icon candidates remain crop_nobg image assets by default.",
            "Arrow candidates should be reconstructed as model-authored SVG; mask-backed crop_nobg is fallback only.",
        ],
    }


def normalized_arrow_candidate(row: dict[str, Any]) -> dict[str, Any]:
    candidate = dict(row)
    candidate["reference_label"] = reference_label(row.get("arrow_id"), "A")
    if candidate.get("clean_mask_path"):
        candidate.pop("mask_path", None)
    return candidate


def remove_merged_candidate_artifacts(run_dir: Path) -> None:
    for rel_path in [
        "sam3/sam_icon_crops.json",
        "sam3/sam_icon_text_risks.json",
        "sam3/sam_regions.json",
        "ocr/text_spans.json",
        "arrows/arrow_candidates.json",
        "arrows/arrow_regions.json",
    ]:
        path = run_dir / rel_path
        if path.exists():
            path.unlink()
    raw_mask_dir = run_dir / "arrows" / "masks"
    if raw_mask_dir.exists():
        shutil.rmtree(raw_mask_dir)
    for rel_dir in ["sam3", "ocr"]:
        path = run_dir / rel_dir
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()


def candidate_summary_from_candidates(candidates: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "happyfigure.edit.candidate_summary.v1",
        "source": "candidates.json",
        "counts": candidates.get("counts", {}),
        "sam_icons": candidates.get("sam_icons", []),
        "ocr_text_spans": candidates.get("ocr_text_spans", []),
        "arrow_candidates": candidates.get("arrow_candidates", []),
        "risk_items": candidates.get("risk_items", []),
        "notes": candidates.get("notes", []),
    }


def reference_label(source_id: Any, prefix: str) -> str | None:
    if not isinstance(source_id, str) or not source_id:
        return None
    digits = "".join(ch for ch in source_id if ch.isdigit())
    if not digits:
        return None
    return f"{prefix}{int(digits):03d}"


def load_agent_config(path: Path | None) -> dict[str, Any]:
    load_dotenv(PROJECT_ROOT / ".env")
    if path is None:
        return {}
    raw = path.expanduser().read_text(encoding="utf-8")
    resolved = substitute_env(raw)
    payload = yaml.safe_load(resolved) or {}
    if not isinstance(payload, dict):
        raise ValueError(f"Agent config must be a mapping: {path}")
    return payload


def substitute_env(text: str) -> str:
    for key, value in os.environ.items():
        text = text.replace("${" + key + "}", value)
    return text


def int_setting(config: dict[str, Any], key: str, env_key: str, default: int) -> int:
    value = config.get(key)
    if value is None or (isinstance(value, str) and "${" in value):
        value = os.environ.get(env_key)
    if value in (None, ""):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def float_setting(config: dict[str, Any], key: str, env_key: str, default: float) -> float:
    value = config.get(key)
    if value is None or (isinstance(value, str) and "${" in value):
        value = os.environ.get(env_key)
    if value in (None, ""):
        return default
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return default


def bool_setting(config: dict[str, Any], key: str, env_key: str, default: bool) -> bool:
    value = config.get(key)
    if value is None or (isinstance(value, str) and "${" in value):
        value = os.environ.get(env_key)
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def load_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    loaded: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = strip_env_value(value.strip())
        if not key:
            continue
        loaded[key] = value
        os.environ.setdefault(key, value)
    return loaded


def strip_env_value(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    if " #" in value:
        return value.split(" #", 1)[0].rstrip()
    return value


def resolve_repo_path(value: Any) -> Path:
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def input_image_path(run_dir: Path) -> Path:
    evidence = read_json(run_dir / "evidence.json")
    image = evidence.get("image")
    if isinstance(image, dict) and isinstance(image.get("source"), str):
        source = Path(image["source"]).expanduser()
        if source.is_file():
            return source.resolve()
    artifacts = evidence.get("artifacts")
    if isinstance(artifacts, dict) and isinstance(artifacts.get("input_asset"), str):
        copied = run_dir / artifacts["input_asset"]
        if copied.is_file():
            return copied.resolve()
    raise FileNotFoundError(f"Cannot resolve input image for run: {run_dir}")


def load_manifest(run_dir: Path) -> dict[str, Any]:
    record = load_run_record(run_dir)
    manifest = record.get("manifest")
    if isinstance(manifest, dict):
        return manifest
    return {"schema": "happyfigure.edit.run_manifest.v1", "status": "running", "stages": []}


def load_run_record(run_dir: Path) -> dict[str, Any]:
    path = run_dir / "run.json"
    if path.is_file():
        try:
            payload = read_json(path)
            if isinstance(payload, dict):
                return payload
        except Exception:
            pass
    return {"schema": "happyfigure.edit.run.v1"}


def write_run_manifest(run_dir: Path, manifest: dict[str, Any]) -> None:
    record = load_run_record(run_dir)
    record["schema"] = "happyfigure.edit.run.v1"
    record["manifest"] = manifest
    write_json(run_dir / "run.json", record)
    stale = run_dir / "run_manifest.json"
    if stale.exists():
        stale.unlink()


def record_stage(
    run_dir: Path,
    manifest: dict[str, Any],
    name: str,
    status: str,
    details: dict[str, Any] | None = None,
) -> None:
    stages = manifest.setdefault("stages", [])
    if not isinstance(stages, list):
        stages = []
        manifest["stages"] = stages
    stages.append({"name": name, "status": status, "time": timestamp(), "details": details or {}})
    manifest["status"] = "running"
    write_run_manifest(run_dir, manifest)


def finish_manifest(run_dir: Path, manifest: dict[str, Any], status: str, result: dict[str, Any]) -> dict[str, Any]:
    manifest["status"] = status
    manifest["result"] = result
    manifest["updated_at"] = timestamp()
    write_run_manifest(run_dir, manifest)
    return result


def write_artifacts_index(run_dir: Path, out_dir: Path | None) -> Path:
    entries: list[dict[str, Any]] = []
    for rel_path in [
        "evidence.json",
        "candidates.json",
        "candidate_reference.png",
        "expert_response.json",
        "element_analysis.json",
        "output.svg",
        "rendered.png",
        "diff.png",
        "quality_report.json",
        "generated_assets.json",
        "run.json",
    ]:
        path = run_dir / rel_path
        if path.exists():
            entries.append({"path": rel_path, "kind": artifact_kind(path), "size_bytes": path.stat().st_size})
    for folder in ["sam3", "ocr", "arrows", "model", "assets"]:
        base = run_dir / folder
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file():
                entries.append({"path": rel(run_dir, path), "kind": artifact_kind(path), "size_bytes": path.stat().st_size})
    if out_dir is not None and out_dir.exists():
        for path in sorted(out_dir.rglob("*")):
            if path.is_file():
                entries.append(
                    {
                        "path": portable_artifact_path(run_dir, path),
                        "kind": "delivery",
                        "size_bytes": path.stat().st_size,
                    }
                )
    payload = {"schema": "happyfigure.edit.artifacts_index.v1", "run_dir": str(run_dir), "artifacts": entries}
    path = run_dir / "artifacts_index.json"
    write_json(path, payload)
    return path


def portable_artifact_path(root: Path, path: Path) -> str:
    """Represent an artifact without embedding an absolute machine path."""
    return Path(os.path.relpath(path, root)).as_posix()


def artifact_kind(path: Path) -> str:
    if path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
        return "image"
    if path.suffix.lower() == ".json":
        return "json"
    if path.suffix.lower() == ".svg":
        return "svg"
    if path.suffix.lower() == ".pptx":
        return "pptx"
    return "file"


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def read_json_if_exists(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    return read_json(path) if path.is_file() else default


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def rel(base: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base))
    except ValueError:
        return str(path)


def timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
