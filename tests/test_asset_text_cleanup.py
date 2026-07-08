from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from happy_figure_edit import assets


class AssetTextCleanupTest(unittest.TestCase):
    def test_materialize_assets_makes_boundary_text_conflict_transparent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input.png"
            image = Image.new("RGB", (90, 50), (230, 210, 230))
            draw = ImageDraw.Draw(image)
            draw.rectangle([20, 20, 44, 29], fill=(0, 0, 0))
            draw.line([58, 15, 58, 34], fill=(0, 0, 0), width=2)
            image.save(source)
            run_dir = root / "run"
            run_dir.mkdir()
            self.write_evidence(run_dir, source)
            self.write_ocr_spans(
                run_dir,
                [
                    {
                        "text_id": "TXT_001",
                        "text": "Label",
                        "bbox": [20, 20, 25, 10],
                        "role_hint": "icon_boundary_text_conflict",
                        "icon_classification": {
                            "box_id": "SAM_ICON_001",
                            "placement": "crosses_icon_boundary",
                        },
                    }
                ],
            )

            assets.materialize_element_assets(
                run_dir,
                {
                    "elements": [
                        {
                            "box_id": "SAM_ICON_001",
                            "bbox": [20, 10, 50, 30],
                            "kind": "icon",
                            "asset_strategy": "crop_nobg",
                        }
                    ]
                },
            )

            with Image.open(run_dir / "assets" / "SAM_ICON_001.png") as output:
                rgba = output.convert("RGBA")
                self.assertEqual(rgba.getpixel((5, 15))[3], 0)
                self.assertEqual(rgba.getpixel((38, 15))[:3], (0, 0, 0))
                self.assertEqual(rgba.getpixel((38, 15))[3], 255)
            report = json.loads((run_dir / "text_cleanup_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["schema"], "happyfigure.edit.text_cleanup_report.v1")
            self.assertEqual(report["applied"][0]["box_id"], "SAM_ICON_001")
            self.assertEqual(report["applied"][0]["text_id"], "TXT_001")
            self.assertEqual(report["applied"][0]["method"], "transparent_bbox")
            self.assertEqual(report["applied"][0]["length_shrink_ratio"], 0.08)
            self.assertEqual(report["applied"][0]["height_shrink_ratio"], 0.1)

    def test_materialize_assets_does_not_clean_inside_icon_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input.png"
            image = Image.new("RGB", (90, 50), (230, 210, 230))
            ImageDraw.Draw(image).rectangle([20, 20, 44, 29], fill=(0, 0, 0))
            image.save(source)
            run_dir = root / "run"
            run_dir.mkdir()
            self.write_evidence(run_dir, source)
            self.write_ocr_spans(
                run_dir,
                [
                    {
                        "text_id": "TXT_001",
                        "text": "Logo",
                        "bbox": [20, 20, 25, 10],
                        "role_hint": "inside_icon_or_logo",
                        "icon_classification": {
                            "box_id": "SAM_ICON_001",
                            "placement": "inside_icon",
                        },
                    }
                ],
            )

            assets.materialize_element_assets(
                run_dir,
                {
                    "elements": [
                        {
                            "box_id": "SAM_ICON_001",
                            "bbox": [20, 10, 50, 30],
                            "kind": "icon",
                            "asset_strategy": "crop_nobg",
                        }
                    ]
                },
            )

            with Image.open(run_dir / "assets" / "SAM_ICON_001.png") as output:
                rgba = output.convert("RGBA")
                self.assertEqual(rgba.getpixel((5, 15))[:3], (0, 0, 0))
            self.assertFalse((run_dir / "text_cleanup_report.json").exists())

    def write_evidence(self, run_dir: Path, source: Path) -> None:
        (run_dir / "evidence.json").write_text(
            json.dumps({"image": {"source": str(source)}}),
            encoding="utf-8",
        )

    def write_ocr_spans(self, run_dir: Path, spans: list[dict]) -> None:
        ocr_dir = run_dir / "ocr"
        ocr_dir.mkdir()
        (ocr_dir / "text_spans.json").write_text(
            json.dumps(
                {
                    "schema": "happyfigure.edit.ocr_text_spans.v1",
                    "spans": spans,
                }
            ),
            encoding="utf-8",
        )


if __name__ == "__main__":
    unittest.main()
