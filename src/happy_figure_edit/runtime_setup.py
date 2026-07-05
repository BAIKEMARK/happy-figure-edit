from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence

from . import doctor, setup_rmbg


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
    parser.add_argument("--with-rmbg", action="store_true", help="Download the optional RMBG-2.0 ONNX model")
    parser.add_argument("--strict", action="store_true", help="Return non-zero when doctor reports optional failures")
    args = parser.parse_args(argv)

    root = doctor.detect_project_root().resolve()
    actions = run_setup(root, dry_run=args.dry_run, with_rmbg=args.with_rmbg)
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


def run_setup(root: Path, *, dry_run: bool, with_rmbg: bool) -> list[SetupAction]:
    actions = [
        ensure_sam3_config(root, dry_run=dry_run),
        report_resvg(),
    ]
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


def ensure_sam3_config(root: Path, *, dry_run: bool) -> SetupAction:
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
    shutil.copy2(source, target)
    return SetupAction(name="sam3_config", status="written", message=str(target))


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
