from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


class CliLayoutTest(unittest.TestCase):
    def run_module_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        return subprocess.run(
            [sys.executable, "-m", "happy_figure_edit.cli", *args],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def test_hfe_cli_exposes_main_commands(self) -> None:
        result = self.run_module_cli("--help")

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        for command in [
            "prepare",
            "segment-icons",
            "apply",
            "asset-review",
            "package",
            "status",
            "setup-rmbg",
        ]:
            self.assertIn(command, result.stdout)

    def test_package_uses_src_layout_and_packaged_vendor(self) -> None:
        self.assertTrue((ROOT / "pyproject.toml").is_file())
        self.assertTrue((SRC / "happy_figure_edit" / "workflow.py").is_file())
        self.assertTrue((SRC / "happy_figure_edit" / "resources" / "report_template.html").is_file())
        self.assertTrue(
            (SRC / "happy_figure_edit" / "_vendor" / "svg_pptx_converter" / "__init__.py").is_file()
        )
        self.assertFalse((ROOT / "_vendor").exists())

    def test_only_svg_pptx_adapter_imports_packaged_vendor(self) -> None:
        offenders: list[Path] = []
        for path in (SRC / "happy_figure_edit").rglob("*.py"):
            if "_vendor" in path.relative_to(SRC).parts:
                continue
            text = path.read_text(encoding="utf-8")
            if "_vendor" not in text:
                continue
            if path.relative_to(SRC).as_posix() != "happy_figure_edit/exporters/svg_pptx.py":
                offenders.append(path.relative_to(ROOT))

        self.assertEqual(offenders, [])

    def test_legacy_setup_rmbg_help_does_not_run_installer(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "setup_rmbg.py"), "--help"],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("Install the optional RMBG-2.0 ONNX model", result.stdout)
        self.assertNotIn("Downloading", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
