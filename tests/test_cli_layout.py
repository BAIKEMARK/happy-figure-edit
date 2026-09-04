from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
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
            "detect-text",
            "detect-arrows",
            "summarize-candidates",
            "run",
            "apply",
            "asset-review",
            "package",
            "status",
            "doctor",
            "setup",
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

    def test_doctor_json_reports_installation_checks(self) -> None:
        result = self.run_module_cli("doctor", "--json")

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "happyfigure.edit.doctor.v1")
        check_names = {check["name"] for check in payload["checks"]}
        for required in ["python", "package", "hfe_entrypoint", "resvg", "sam3_runtime", "rapidocr"]:
            self.assertIn(required, check_names)

    def test_setup_dry_run_reports_actions_without_installing_models(self) -> None:
        result = self.run_module_cli("setup", "--dry-run", "--json", "--with-sam3")

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema"], "happyfigure.edit.setup.v1")
        self.assertTrue(any(action["name"] == "sam3_config" for action in payload["actions"]))
        self.assertTrue(any(action["name"] == "sam3_source" for action in payload["actions"]))
        self.assertTrue(any(action["name"] == "sam3_checkpoint" for action in payload["actions"]))

    def test_uv_bootstrap_help_is_available_for_fresh_clone_install(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "bootstrap_uv.py"), "--help"],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("uv", result.stdout)
        self.assertIn("--with-sam3", result.stdout)

    def test_detect_text_help_is_available(self) -> None:
        result = self.run_module_cli("detect-text", "--help")

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("--run-dir", result.stdout)
        self.assertIn("--text-score", result.stdout)
        self.assertNotIn("--no-overlay", result.stdout)

    def test_detect_arrows_help_is_available(self) -> None:
        result = self.run_module_cli("detect-arrows", "--help")

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("--run-dir", result.stdout)
        self.assertIn("--prompts", result.stdout)
        self.assertNotIn("--no-overlay", result.stdout)

    def test_run_help_is_available(self) -> None:
        result = self.run_module_cli("run", "--help")

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        for flag in [
            "--image",
            "--output-root",
            "--project-dir",
            "--agent-mode",
            "--agent-config",
            "--resume",
            "--until",
        ]:
            self.assertIn(flag, result.stdout)
        self.assertNotIn("--run-dir", result.stdout)
        self.assertNotIn("--out-dir", result.stdout)
        self.assertIn("detect-arrows", result.stdout)

    def test_status_reads_runtime_manifest_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "run.json").write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.run.v1",
                        "manifest": {
                            "schema": "happyfigure.edit.run_manifest.v1",
                            "status": "failed",
                            "stages": [],
                        },
                    }
                ),
                encoding="utf-8",
            )

            result = self.run_module_cli("status", "--run-dir", str(run_dir))

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertEqual(json.loads(result.stdout)["run_status"], "failed")


if __name__ == "__main__":
    unittest.main()
