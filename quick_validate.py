#!/usr/bin/env python3
"""Quick repository-level validation for the Happy Figure Edit skill package."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


REQUIRED_FILES = [
    "SKILL.md",
    "README.md",
    "pyproject.toml",
    "agents/openai.yaml",
    "prompts/reconstruct_draft.md",
    "prompts/visual_revision.md",
    "src/happy_figure_edit/cli.py",
]

REQUIRED_COMMANDS = [
    "run",
    "prepare",
    "segment-icons",
    "detect-text",
    "detect-arrows",
    "summarize-candidates",
    "apply",
    "asset-review",
    "package",
    "status",
    "doctor",
    "setup",
]

REQUIRED_TEXT = {
    "SKILL.md": [
        "hfe prepare",
        "hfe segment-icons",
        "hfe detect-text",
        "hfe apply",
        "hfe package",
        "candidates.json",
        "candidate_reference.png",
        "model/requests/*.json",
    ],
    "README.md": [
        "hfe run",
        "hfe detect-text",
        "hfe detect-arrows",
        "candidates.json",
        "candidate_reference.png",
        "quick_validate.py",
    ],
    "prompts/reconstruct_draft.md": [
        "JSON only",
        "happyfigure.edit.expert_response.v1",
        "candidates.json",
        "TXT_###",
        "ARR_###",
        "Do not redraw recognized SAM3 icon candidates as SVG",
    ],
    "prompts/visual_revision.md": [
        "JSON only",
        "happyfigure.edit.expert_response.v1",
        "complete replacement",
    ],
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Quick-validate the Happy Figure Edit skill project")
    parser.add_argument("root", nargs="?", default=".", help="Project root containing SKILL.md")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    args = parser.parse_args(argv)

    root = Path(args.root).expanduser().resolve()
    errors: list[str] = []
    warnings: list[str] = []
    validate_required_files(root, errors)
    validate_skill_frontmatter(root, errors)
    validate_required_text(root, errors)
    validate_cli_help(root, errors, warnings)

    payload = {
        "schema": "happyfigure.edit.quick_validate.v1",
        "root": str(root),
        "status": "ok" if not errors else "fail",
        "errors": errors,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif errors:
        print("quick_validate failed")
        for error in errors:
            print(f"- {error}")
        for warning in warnings:
            print(f"- warning: {warning}")
    else:
        print("quick_validate ok")
        if warnings:
            for warning in warnings:
                print(f"- warning: {warning}")
    return 0 if not errors else 1


def validate_required_files(root: Path, errors: list[str]) -> None:
    for relative in REQUIRED_FILES:
        if not (root / relative).is_file():
            errors.append(f"missing required file: {relative}")


def validate_skill_frontmatter(root: Path, errors: list[str]) -> None:
    path = root / "SKILL.md"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if len(lines) < 4 or lines[0].strip() != "---":
        errors.append("SKILL.md must start with YAML frontmatter")
        return
    try:
        end = lines[1:].index("---") + 1
    except ValueError:
        errors.append("SKILL.md frontmatter must end with ---")
        return
    frontmatter = parse_simple_frontmatter(lines[1:end])
    if frontmatter.get("name") != "happy-figure-edit":
        errors.append("SKILL.md frontmatter name must be happy-figure-edit")
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append("SKILL.md frontmatter must contain a non-empty description")


def parse_simple_frontmatter(lines: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in lines:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def validate_required_text(root: Path, errors: list[str]) -> None:
    for relative, required_values in REQUIRED_TEXT.items():
        path = root / relative
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for required in required_values:
            if required not in text:
                errors.append(f"{relative} must mention {required!r}")


def validate_cli_help(root: Path, errors: list[str], warnings: list[str]) -> None:
    env = os.environ.copy()
    src_path = str(root / "src")
    env["PYTHONPATH"] = src_path if not env.get("PYTHONPATH") else f"{src_path}{os.pathsep}{env['PYTHONPATH']}"
    python = root / ".venv" / "bin" / "python"
    executable = str(python) if python.is_file() else sys.executable
    result = subprocess.run(
        [executable, "-m", "happy_figure_edit.cli", "--help"],
        cwd=root,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        warnings.append(f"hfe help check unavailable: {result.stderr.strip() or result.stdout.strip()}")
        return
    help_text = result.stdout
    for command in REQUIRED_COMMANDS:
        if command not in help_text:
            errors.append(f"hfe --help must expose {command!r}")


if __name__ == "__main__":
    raise SystemExit(main())
