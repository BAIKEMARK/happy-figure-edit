from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence

from . import doctor, setup_rmbg
from .segmentation import sam3


@dataclass(frozen=True)
class SetupAction:
    name: str
    status: str
    message: str
    hint: str | None = None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare local Happy Figure Edit runtime files")
    parser.add_argument("--dry-run", action="store_true", help="Report actions without writing files or downloading models")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    parser.add_argument("--with-sam3", action="store_true", help="Clone/download SAM3 runtime files into .local")
    parser.add_argument("--sam3-runtime-root", help="Use or write config for an existing SAM3 runtime root")
    parser.add_argument(
        "--sam3-clone-url",
        default="https://github.com/facebookresearch/sam3.git",
        help="SAM3 git clone URL used with --with-sam3",
    )
    parser.add_argument("--with-rmbg", action="store_true", help="Download the optional RMBG-2.0 ONNX model")
    parser.add_argument("--strict", action="store_true", help="Return non-zero when doctor reports optional failures")
    args = parser.parse_args(argv)

    root = doctor.detect_project_root().resolve()
    actions = run_setup(
        root,
        dry_run=args.dry_run,
        with_sam3=args.with_sam3,
        sam3_runtime_root=args.sam3_runtime_root,
        sam3_clone_url=args.sam3_clone_url,
        with_rmbg=args.with_rmbg,
    )
    doctor_payload = doctor.doctor_payload(root)
    payload: dict[str, Any] = {
        "schema": "happyfigure.edit.setup.v1",
        "project_root": str(root),
        "dry_run": args.dry_run,
        "actions": [asdict(action) for action in actions],
        "doctor": doctor_payload,
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_human_report(payload)

    required_failed = any(check["required"] and check["status"] == "fail" for check in doctor_payload["checks"])
    strict_failed = args.strict and any(check["status"] == "fail" for check in doctor_payload["checks"])
    return 1 if required_failed or strict_failed else 0


def run_setup(
    root: Path,
    *,
    dry_run: bool,
    with_sam3: bool,
    sam3_runtime_root: str | None,
    sam3_clone_url: str,
    with_rmbg: bool,
) -> list[SetupAction]:
    runtime_root = resolve_sam3_runtime_root(root, sam3_runtime_root)
    actions = [
        ensure_sam3_config(root, runtime_root=runtime_root, dry_run=dry_run),
        report_resvg(),
    ]
    if with_sam3:
        actions.extend(setup_sam3_runtime(runtime_root, clone_url=sam3_clone_url, dry_run=dry_run))
    elif sam3_runtime_root:
        actions.append(
            SetupAction(
                name="sam3_runtime",
                status="linked",
                message=str(runtime_root),
                hint="Run `hfe doctor` to confirm source, checkpoint, and BPE files exist.",
            )
        )
    if with_rmbg:
        actions.append(install_rmbg(dry_run=dry_run))
    else:
        actions.append(
            SetupAction(
                name="rmbg_model",
                status="skipped",
                message="optional RMBG model download skipped",
                hint="Run `hfe setup --with-rmbg` later if high-quality crop_nobg is needed.",
            )
        )
    return actions


def resolve_sam3_runtime_root(root: Path, value: str | None) -> Path:
    runtime_root = Path(value).expanduser() if value else root / sam3.DEFAULT_SAM3_RUNTIME_ROOT
    if not runtime_root.is_absolute():
        runtime_root = root / runtime_root
    return runtime_root.resolve()


def ensure_sam3_config(root: Path, *, runtime_root: Path, dry_run: bool) -> SetupAction:
    config_dir = root / "config"
    target = config_dir / "sam3_runtime.json"
    source = config_dir / "sam3_runtime.example.json"
    if target.is_file():
        return SetupAction(name="sam3_config", status="ok", message=str(target))
    if not source.is_file():
        return SetupAction(
            name="sam3_config",
            status="fail",
            message=f"missing example config: {source}",
            hint="Restore config/sam3_runtime.example.json.",
        )
    if dry_run:
        return SetupAction(name="sam3_config", status="planned", message=f"copy {source} -> {target}")
    config_dir.mkdir(parents=True, exist_ok=True)
    data = json.loads(source.read_text(encoding="utf-8"))
    runtime_value = str(runtime_root.relative_to(root)) if runtime_root.is_relative_to(root) else str(runtime_root)
    data["sam3_runtime_root"] = {"darwin": runtime_value, "linux": runtime_value, "windows": runtime_value}
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return SetupAction(name="sam3_config", status="written", message=str(target))


def setup_sam3_runtime(runtime_root: Path, *, clone_url: str, dry_run: bool) -> list[SetupAction]:
    source_root = runtime_root / "source" / "sam3"
    models_dir = runtime_root / "models" / "sam3"
    checkpoint = models_dir / "sam3.pt"
    bpe = models_dir / "bpe_simple_vocab_16e6.txt.gz"
    actions = [
        ensure_sam3_source(source_root, clone_url=clone_url, dry_run=dry_run),
        ensure_sam3_bpe(source_root, bpe, dry_run=dry_run),
        ensure_sam3_checkpoint(runtime_root, checkpoint, dry_run=dry_run),
    ]
    return actions


def ensure_sam3_source(source_root: Path, *, clone_url: str, dry_run: bool) -> SetupAction:
    if (source_root / "sam3").is_dir():
        return SetupAction(name="sam3_source", status="ok", message=str(source_root))
    if dry_run:
        return SetupAction(name="sam3_source", status="planned", message=f"git clone --depth 1 {clone_url} {source_root}")
    source_root.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "--depth", "1", clone_url, str(source_root)], check=True)
    return SetupAction(name="sam3_source", status="written", message=str(source_root))


def ensure_sam3_bpe(source_root: Path, target: Path, *, dry_run: bool) -> SetupAction:
    if target.is_file():
        return SetupAction(name="sam3_bpe", status="ok", message=str(target))
    source = find_first_existing(
        [
            source_root / "assets" / target.name,
            source_root / "sam3" / "assets" / target.name,
        ]
    )
    if dry_run:
        source_msg = str(source) if source else f"{source_root}/assets/{target.name}"
        return SetupAction(name="sam3_bpe", status="planned", message=f"copy {source_msg} -> {target}")
    if source is None:
        return SetupAction(
            name="sam3_bpe",
            status="fail",
            message=f"cannot find {target.name} under {source_root}",
            hint="Clone SAM3 first or copy bpe_simple_vocab_16e6.txt.gz into models/sam3.",
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return SetupAction(name="sam3_bpe", status="written", message=str(target))


def ensure_sam3_checkpoint(runtime_root: Path, target: Path, *, dry_run: bool) -> SetupAction:
    if target.is_file():
        return SetupAction(name="sam3_checkpoint", status="ok", message=str(target))
    download_dir = runtime_root / "downloads" / "modelscope_sam3"
    if dry_run:
        return SetupAction(
            name="sam3_checkpoint",
            status="planned",
            message=f"download ModelScope facebook/sam3 and copy sam3.pt -> {target}",
        )
    try:
        from modelscope import snapshot_download
    except ImportError:
        return SetupAction(
            name="sam3_checkpoint",
            status="fail",
            message="modelscope is not installed",
            hint="Run `uv pip install -e .` before `hfe setup --with-sam3`.",
        )
    snapshot_download("facebook/sam3", local_dir=str(download_dir), local_files_only=False)
    candidates = sorted(download_dir.rglob("sam3.pt")) or sorted(download_dir.rglob("*.pt"))
    if not candidates:
        return SetupAction(
            name="sam3_checkpoint",
            status="fail",
            message=f"no .pt checkpoint found under {download_dir}",
            hint="Place a compatible sam3.pt at `.local/drawai_runtime/models/sam3/sam3.pt`.",
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(candidates[0], target)
    return SetupAction(name="sam3_checkpoint", status="written", message=str(target))


def find_first_existing(paths: list[Path]) -> Path | None:
    for path in paths:
        if path.is_file():
            return path
    return None


def report_resvg() -> SetupAction:
    path = shutil.which("resvg")
    if path:
        return SetupAction(name="resvg", status="ok", message=path)
    return SetupAction(
        name="resvg",
        status="manual",
        message="resvg is not installed",
        hint="Install with `brew install resvg` on macOS, or your platform package manager.",
    )


def install_rmbg(*, dry_run: bool) -> SetupAction:
    if dry_run:
        return SetupAction(name="rmbg_model", status="planned", message="run hfe setup-rmbg")
    result = setup_rmbg.main([])
    if result == 0:
        return SetupAction(name="rmbg_model", status="ok", message=str(setup_rmbg.TARGET_PATH))
    return SetupAction(
        name="rmbg_model",
        status="fail",
        message="RMBG setup failed",
        hint="Run `hfe setup-rmbg` for the full error output.",
    )


def print_human_report(payload: dict[str, Any]) -> None:
    print(f"Happy Figure Edit setup: {payload['project_root']}")
    for action in payload["actions"]:
        print(f"[{action['status'].upper()}] {action['name']}: {action['message']}")
        if action.get("hint"):
            print(f"       hint: {action['hint']}")
    print("\nDoctor summary:")
    doctor.print_human_report(payload["doctor"])


if __name__ == "__main__":
    raise SystemExit(main())
