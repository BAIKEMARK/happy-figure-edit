#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap Happy Figure Edit with uv")
    parser.add_argument("--venv-dir", default=".venv", help="Virtual environment directory, e.g. .venv or .env")
    parser.add_argument("--python", help="Python version or executable passed to `uv venv --python`")
    parser.add_argument("--uv-bin", default="uv", help="uv executable name or path")
    parser.add_argument("--with-sam3", action="store_true", help="Clone/download SAM3 runtime files during setup")
    parser.add_argument("--sam3-runtime-root", help="Use an existing SAM3 runtime root instead of .local/drawai_runtime")
    parser.add_argument("--with-rmbg", action="store_true", help="Download optional RMBG model during setup")
    parser.add_argument("--strict", action="store_true", help="Run `hfe doctor --strict` after setup")
    parser.add_argument("--dry-run", action="store_true", help="Print commands without running them")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parents[1]
    uv = shutil.which(args.uv_bin)
    if uv is None:
        print(
            "uv is required for bootstrap. Install it first: https://docs.astral.sh/uv/getting-started/installation/",
            file=sys.stderr,
        )
        return 1

    venv_dir = Path(args.venv_dir)
    python_path = venv_python(root / venv_dir)
    hfe_path = venv_script(root / venv_dir, "hfe")

    commands: list[list[str]] = [[uv, "venv", str(venv_dir)]]
    if args.python:
        commands[0].extend(["--python", args.python])
    commands.append([uv, "pip", "install", "--python", str(python_path), "-e", "."])
    setup_cmd = [str(hfe_path), "setup"]
    if args.with_sam3:
        setup_cmd.append("--with-sam3")
    if args.sam3_runtime_root:
        setup_cmd.extend(["--sam3-runtime-root", args.sam3_runtime_root])
    if args.with_rmbg:
        setup_cmd.append("--with-rmbg")
    commands.append(setup_cmd)
    doctor_cmd = [str(hfe_path), "doctor"]
    if args.strict:
        doctor_cmd.append("--strict")
    commands.append(doctor_cmd)

    env = os.environ.copy()
    for command in commands:
        printable = " ".join(command)
        print(f"+ {printable}")
        if args.dry_run:
            continue
        subprocess.run(command, cwd=root, env=env, check=True)
    return 0


def venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def venv_script(venv_dir: Path, name: str) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / f"{name}.exe"
    return venv_dir / "bin" / name


if __name__ == "__main__":
    raise SystemExit(main())
