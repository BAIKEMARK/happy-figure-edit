from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence

from . import setup_rmbg
from .segmentation import sam3


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    status: str
    required: bool
    message: str
    hint: str | None = None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check Happy Figure Edit installation and runtime dependencies")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    parser.add_argument("--strict", action="store_true", help="Return non-zero when optional runtime checks fail")
    args = parser.parse_args(argv)

    payload = doctor_payload()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_human_report(payload)

    checks = payload["checks"]
    required_failed = any(check["required"] and check["status"] == "fail" for check in checks)
    strict_failed = args.strict and any(check["status"] == "fail" for check in checks)
    return 1 if required_failed or strict_failed else 0


def doctor_payload(project_root: Path | None = None) -> dict[str, Any]:
    root = (project_root or detect_project_root()).resolve()
    checks = run_checks(root)
    return {
        "schema": "happyfigure.edit.doctor.v1",
        "project_root": str(root),
        "python": sys.executable,
        "checks": [asdict(check) for check in checks],
    }


def detect_project_root() -> Path:
    cwd = Path.cwd()
    if (cwd / "SKILL.md").is_file() and (cwd / "pyproject.toml").is_file():
        return cwd
    return Path(__file__).resolve().parents[2]


def run_checks(project_root: Path) -> list[DoctorCheck]:
    checks: list[DoctorCheck] = [
        check_python(),
        check_package_import(),
        check_entrypoint(),
        check_resvg(),
        check_sam3_runtime(project_root),
        check_rmbg_model(),
    ]
    checks.extend(check_python_modules())
    return checks


def check_python() -> DoctorCheck:
    version = sys.version_info
    ok = version >= (3, 9)
    return DoctorCheck(
        name="python",
        status="ok" if ok else "fail",
        required=True,
        message=f"{version.major}.{version.minor}.{version.micro}",
        hint="Use Python 3.9 or newer." if not ok else None,
    )


def check_package_import() -> DoctorCheck:
    try:
        import happy_figure_edit  # noqa: F401
    except Exception as exc:  # pragma: no cover - defensive import check
        return DoctorCheck(
            name="package",
            status="fail",
            required=True,
            message=f"Cannot import happy_figure_edit: {exc}",
            hint="Run `uv pip install -e .` inside the project virtual environment.",
        )
    return DoctorCheck(name="package", status="ok", required=True, message="happy_figure_edit importable")


def check_entrypoint() -> DoctorCheck:
    path = shutil.which("hfe")
    if path:
        return DoctorCheck(name="hfe_entrypoint", status="ok", required=False, message=path)
    invoked = Path(sys.argv[0])
    if invoked.name == "hfe" and invoked.exists():
        return DoctorCheck(name="hfe_entrypoint", status="ok", required=False, message=str(invoked))
    return DoctorCheck(
        name="hfe_entrypoint",
        status="warn",
        required=False,
        message="`hfe` is not on PATH for this shell",
        hint="Use `.venv/bin/hfe` or run `uv pip install -e .` in the active virtual environment.",
    )


def check_resvg() -> DoctorCheck:
    path = shutil.which("resvg")
    if path:
        return DoctorCheck(name="resvg", status="ok", required=False, message=path)
    return DoctorCheck(
        name="resvg",
        status="fail",
        required=False,
        message="resvg not found",
        hint="Install with `brew install resvg` on macOS, or your platform package manager.",
    )


def check_sam3_runtime(project_root: Path) -> DoctorCheck:
    try:
        config = read_sam3_config(project_root)
    except Exception as exc:
        return DoctorCheck(
            name="sam3_runtime",
            status="fail",
            required=False,
            message=f"Cannot read SAM3 config: {exc}",
            hint="Run `hfe setup` to create config/sam3_runtime.json from the example.",
        )

    key = sam3.platform_key()
    root_value = (
        sam3.select_platform_value(config.get("sam3_runtime_root"), key)
        or str(sam3.DEFAULT_SAM3_RUNTIME_ROOT)
    )
    runtime_root = Path(str(root_value)).expanduser()
    if not runtime_root.is_absolute():
        runtime_root = project_root / runtime_root
    paths = sam3.Sam3Paths(runtime_root=runtime_root)
    required_paths = [paths.source_dir, paths.checkpoint, paths.bpe]
    missing = [path for path in required_paths if not path.exists()]
    if missing:
        return DoctorCheck(
            name="sam3_runtime",
            status="fail",
            required=False,
            message="missing " + ", ".join(str(path) for path in missing),
            hint="Install SAM3 runtime under `.local/drawai_runtime` or set DRAWAI_SAM3_RUNTIME_ROOT.",
        )
    return DoctorCheck(name="sam3_runtime", status="ok", required=False, message=str(runtime_root))


def read_sam3_config(project_root: Path) -> dict[str, Any]:
    for candidate in (
        project_root / "config" / "sam3_runtime.json",
        project_root / "config" / "sam3_runtime.example.json",
    ):
        if candidate.is_file():
            data = json.loads(candidate.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"SAM3 config must be a JSON object: {candidate}")
            return data
    return {}


def check_rmbg_model() -> DoctorCheck:
    path = setup_rmbg.TARGET_PATH
    if path.is_file():
        return DoctorCheck(name="rmbg_model", status="ok", required=False, message=str(path))
    return DoctorCheck(
        name="rmbg_model",
        status="warn",
        required=False,
        message="optional RMBG model not installed",
        hint="Run `hfe setup-rmbg` or `hfe setup --with-rmbg` only if you need high-quality crop_nobg.",
    )


def check_python_modules() -> list[DoctorCheck]:
    modules = [
        ("pillow", "PIL"),
        ("python_pptx", "pptx"),
        ("pyyaml", "yaml"),
        ("numpy", "numpy"),
        ("opencv", "cv2"),
        ("rapidocr", "rapidocr"),
        ("onnxruntime", "onnxruntime"),
        ("torch", "torch"),
        ("torchvision", "torchvision"),
        ("timm", "timm"),
        ("modelscope", "modelscope"),
        ("pycocotools", "pycocotools"),
    ]
    return [check_module(name, import_name) for name, import_name in modules]


def check_module(name: str, import_name: str) -> DoctorCheck:
    ok = importlib.util.find_spec(import_name) is not None
    return DoctorCheck(
        name=name,
        status="ok" if ok else "fail",
        required=True,
        message=f"{import_name} import spec {'found' if ok else 'missing'}",
        hint="Run `uv pip install -e .` inside the project virtual environment." if not ok else None,
    )


def print_human_report(payload: dict[str, Any]) -> None:
    print(f"Happy Figure Edit doctor: {payload['project_root']}")
    for check in payload["checks"]:
        marker = {"ok": "OK", "warn": "WARN", "fail": "FAIL"}.get(check["status"], check["status"])
        print(f"[{marker}] {check['name']}: {check['message']}")
        if check.get("hint"):
            print(f"       hint: {check['hint']}")


if __name__ == "__main__":
    raise SystemExit(main())
