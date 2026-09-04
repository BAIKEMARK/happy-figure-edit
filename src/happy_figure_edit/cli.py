from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import candidate_reference, doctor, run_runtime, runtime_setup, setup_rmbg, workflow
from .segmentation import arrows, ocr_text, sam3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hfe", description="Happy Figure Edit CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="Prepare a figure reconstruction run directory")
    prepare.add_argument("--image", required=True, help="Input image path")
    prepare.add_argument("--run-dir", required=True, help="Output run directory")

    segment = subparsers.add_parser("segment-icons", help="Run SAM3 icon candidate detection for a run")
    segment.add_argument("--run-dir", required=True, help="Existing run directory with evidence.json")
    segment.add_argument("--prompts", default="icon", help="Comma-separated SAM3 prompt texts")
    segment.add_argument("--skip-ocr-label-check", action="store_true", help="Skip RapidOCR icon text-risk probing")

    detect_text = subparsers.add_parser("detect-text", help="Run full-image OCR text candidate detection for a run")
    detect_text.add_argument("--run-dir", required=True, help="Existing run directory with evidence.json")
    detect_text.add_argument("--text-score", type=float, default=0.5, help="Minimum OCR confidence score")

    detect_arrows = subparsers.add_parser("detect-arrows", help="Run SAM3 arrow/line/connector candidate detection for a run")
    detect_arrows.add_argument("--run-dir", required=True, help="Existing run directory with evidence.json")
    detect_arrows.add_argument("--prompts", default=arrows.DEFAULT_ARROW_PROMPTS, help="Comma-separated SAM3 prompt texts")

    summarize = subparsers.add_parser("summarize-candidates", help="Summarize SAM/OCR candidates for model stages")
    summarize.add_argument("--run-dir", required=True, help="Existing run directory")

    run = subparsers.add_parser("run", help="Run the workflow-first reconstruction pipeline")
    run.add_argument("--image", help="Input image path; required unless --project-dir is provided")
    run.add_argument("--output-root", default="outputs", help="Root for default outputs/<image-stem> project directories")
    run.add_argument("--project-dir", help="Project directory containing work/ and delivery/")
    run.add_argument("--agent-mode", choices=["api", "host"], default="api", help="Model execution mode")
    run.add_argument("--agent-config", help="Agent model config YAML; defaults to agents/openai.yaml in api mode")
    run.add_argument("--resume", action="store_true", help="Resume an existing run directory")
    run.add_argument(
        "--until",
        choices=run_runtime.RUN_STAGES,
        help="Stop after a workflow stage for debugging",
    )

    apply = subparsers.add_parser("apply", help="Apply an expert response JSON to a run")
    apply.add_argument("--run-dir", required=True, help="Existing run directory")
    apply.add_argument("--response", required=True, help="Expert response JSON path")

    asset_review = subparsers.add_parser("asset-review", help="Prepare or apply asset AI review decisions")
    asset_review.add_argument("--run-dir", required=True, help="Existing run directory")
    asset_review.add_argument("--prepare", action="store_true", help="Write review request and contact sheet")
    asset_review.add_argument("--decisions", help="AI/VLM decision JSON for the top asset tiles")
    asset_review.add_argument("--out", help="Output review path; defaults to <run-dir>/asset_ai_review.json")

    package = subparsers.add_parser("package", help="Package a run for delivery")
    package.add_argument("--run-dir", required=True, help="Existing run directory")
    package.add_argument("--out-dir", required=True, help="Delivery directory")

    status = subparsers.add_parser("status", help="Read a run status summary")
    status.add_argument("--run-dir", required=True, help="Existing run directory")

    doctor_parser = subparsers.add_parser("doctor", help="Check installation and runtime dependencies")
    doctor_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    doctor_parser.add_argument("--strict", action="store_true", help="Return non-zero when optional runtime checks fail")

    setup_parser = subparsers.add_parser("setup", help="Prepare local runtime config and optional models")
    setup_parser.add_argument("--dry-run", action="store_true", help="Report actions without writing files")
    setup_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    setup_parser.add_argument("--with-sam3", action="store_true", help="Clone/download SAM3 runtime files into .local")
    setup_parser.add_argument("--sam3-runtime-root", help="Use or write config for an existing SAM3 runtime root")
    setup_parser.add_argument("--sam3-clone-url", help="SAM3 git clone URL used with --with-sam3")
    setup_parser.add_argument("--with-rmbg", action="store_true", help="Download optional RMBG-2.0 ONNX model")
    setup_parser.add_argument("--strict", action="store_true", help="Return non-zero when doctor reports optional failures")

    subparsers.add_parser("setup-rmbg", help="Install the optional RMBG-2.0 ONNX model")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "prepare":
        return _call_workflow(["--image", args.image, "--out-dir", args.run_dir])
    if args.command == "segment-icons":
        return _segment_icons(args)
    if args.command == "detect-text":
        return _detect_text(args)
    if args.command == "detect-arrows":
        return _detect_arrows(args)
    if args.command == "summarize-candidates":
        return _summarize_candidates(args)
    if args.command == "run":
        return _run_workflow(args)
    if args.command == "apply":
        return _call_workflow(["apply-response", "--run-dir", args.run_dir, "--response", args.response])
    if args.command == "asset-review":
        workflow_args = ["asset-ai-review", "--run-dir", args.run_dir]
        if args.prepare:
            workflow_args.append("--prepare")
        if args.decisions:
            workflow_args.extend(["--decisions", args.decisions])
        if args.out:
            workflow_args.extend(["--out", args.out])
        return _call_workflow(workflow_args)
    if args.command == "package":
        return _call_workflow(["package-run", "--run-dir", args.run_dir, "--out-dir", args.out_dir])
    if args.command == "status":
        return _print_status(Path(args.run_dir).expanduser().resolve(strict=True))
    if args.command == "doctor":
        return doctor.main(_doctor_argv(args))
    if args.command == "setup":
        return runtime_setup.main(_setup_argv(args))
    if args.command == "setup-rmbg":
        return setup_rmbg.main()
    raise AssertionError(f"Unhandled command: {args.command}")


def _call_workflow(argv: list[str]) -> int:
    old_argv = sys.argv
    try:
        sys.argv = ["hfe", *argv]
        return int(workflow.main())
    finally:
        sys.argv = old_argv


def _doctor_argv(args: argparse.Namespace) -> list[str]:
    argv: list[str] = []
    if args.json:
        argv.append("--json")
    if args.strict:
        argv.append("--strict")
    return argv


def _setup_argv(args: argparse.Namespace) -> list[str]:
    argv: list[str] = []
    if args.dry_run:
        argv.append("--dry-run")
    if args.json:
        argv.append("--json")
    if args.with_rmbg:
        argv.append("--with-rmbg")
    if args.with_sam3:
        argv.append("--with-sam3")
    if args.sam3_runtime_root:
        argv.extend(["--sam3-runtime-root", args.sam3_runtime_root])
    if args.sam3_clone_url:
        argv.extend(["--sam3-clone-url", args.sam3_clone_url])
    if args.strict:
        argv.append("--strict")
    return argv


def _segment_icons(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).expanduser().resolve(strict=True)
    image_path = _segment_image_path(run_dir)
    sam_args = [
        "--image",
        str(image_path),
        "--out-dir",
        str(run_dir / "sam3"),
        "--prompts",
        args.prompts,
    ]
    if args.skip_ocr_label_check:
        sam_args.append("--skip-ocr-label-check")
    old_argv = sys.argv
    try:
        sys.argv = ["hfe segment-icons", *sam_args]
        sam3.main()
        candidate_reference.remove_legacy_overlays(run_dir)
        return 0
    except SystemExit as exc:
        return int(exc.code or 0)
    finally:
        sys.argv = old_argv


def _detect_text(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).expanduser().resolve(strict=True)
    image_path = _segment_image_path(run_dir)
    text_path, overlay_path, payload = ocr_text.detect_text_spans(
        image_path,
        run_dir,
        text_score=args.text_score,
        write_overlay=False,
    )
    result = {
        "status": "ok",
        "text_spans": str(text_path),
        "span_count": len(payload.get("spans", [])) if isinstance(payload.get("spans"), list) else 0,
    }
    candidate_reference.remove_legacy_overlays(run_dir)
    print(json.dumps(result, ensure_ascii=False))
    return 0


def _detect_arrows(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).expanduser().resolve(strict=True)
    image_path = _segment_image_path(run_dir)
    candidates_path, overlay_path, payload = arrows.detect_arrow_candidates(
        image_path,
        run_dir,
        prompts=args.prompts,
        write_overlay=False,
    )
    result = {
        "status": "ok",
        "arrow_candidates": str(candidates_path),
        "candidate_count": len(payload.get("candidates", [])) if isinstance(payload.get("candidates"), list) else 0,
    }
    candidate_reference.remove_legacy_overlays(run_dir)
    print(json.dumps(result, ensure_ascii=False))
    return 0


def _summarize_candidates(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).expanduser().resolve(strict=True)
    path = run_runtime.summarize_candidates(run_dir)
    image_path = _segment_image_path(run_dir)
    reference_path = candidate_reference.write_candidate_reference(image_path, run_dir)
    arrow_contact_sheet = candidate_reference.write_arrow_contact_sheet(image_path, run_dir)
    result = {"status": "ok", "candidates": str(path), "candidate_reference": str(reference_path)}
    if arrow_contact_sheet is not None:
        result["arrow_contact_sheet"] = str(arrow_contact_sheet)
    print(
        json.dumps(result, ensure_ascii=False)
    )
    return 0


def _run_workflow(args: argparse.Namespace) -> int:
    image = Path(args.image).expanduser() if args.image else None
    run_dir, out_dir = run_runtime.resolve_project_paths(
        image=image,
        output_root=Path(args.output_root).expanduser(),
        project_dir=Path(args.project_dir).expanduser() if args.project_dir else None,
    )
    result = run_runtime.run_workflow(
        run_runtime.RunOptions(
            image=image,
            run_dir=run_dir,
            out_dir=out_dir,
            agent_mode=args.agent_mode,
            agent_config=Path(args.agent_config).expanduser() if args.agent_config else None,
            resume=args.resume,
            until=args.until,
        )
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _segment_image_path(run_dir: Path) -> Path:
    evidence = workflow.read_json(run_dir / "evidence.json")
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


def _print_status(run_dir: Path) -> int:
    run_path = run_dir / "run.json"
    quality_path = run_dir / "quality_report.json"
    run_record = workflow.read_json(run_path) if run_path.is_file() else {}
    manifest = run_record.get("manifest") if isinstance(run_record, dict) else None
    run_status = manifest.get("status") if isinstance(manifest, dict) else run_record.get("status")
    payload = {
        "schema": "happyfigure.edit.cli_status.v1",
        "run_dir": str(run_dir),
        "run": run_record,
        "run_status": run_status,
        "quality_summary": workflow.quality_summary_text_from_path(quality_path) if quality_path.is_file() else None,
        "outputs": {
            "output_svg": (run_dir / "output.svg").is_file(),
            "output_pptx": (run_dir / "output.pptx").is_file(),
            "quality_report": (run_dir / "quality_report.json").is_file(),
            "element_overlay": (run_dir / "element_overlay.png").is_file(),
            "candidates": (run_dir / "candidates.json").is_file(),
            "candidate_reference": (run_dir / "candidate_reference.png").is_file(),
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
