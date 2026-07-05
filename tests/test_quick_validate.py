from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class QuickValidateTest(unittest.TestCase):
    def test_quick_validate_accepts_current_skill_project(self) -> None:
        result = subprocess.run(
            [sys.executable, str(ROOT / "quick_validate.py"), str(ROOT)],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("quick_validate ok", result.stdout)

    def test_quick_validate_fails_without_skill_document(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, str(ROOT / "quick_validate.py"), tmp],
                cwd=ROOT,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SKILL.md", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
