from __future__ import annotations

import argparse
import json
import runpy
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sam_segment.py"


def load_sam_segment() -> dict:
    return runpy.run_path(str(SCRIPT), run_name="sam_segment_test")


class SamSegmentConfigTests(unittest.TestCase):
    def test_select_platform_value_prefers_exact_key(self) -> None:
        module = load_sam_segment()

        value = {"darwin": "/mac/runtime", "linux": "/linux/runtime", "default": "/default/runtime"}

        self.assertEqual(module["select_platform_value"](value, "darwin"), "/mac/runtime")
        self.assertEqual(module["select_platform_value"](value, "linux"), "/linux/runtime")
        self.assertEqual(module["select_platform_value"](value, "windows"), "/default/runtime")

    def test_parse_prompts_accepts_cli_and_config_shapes(self) -> None:
        module = load_sam_segment()

        cli_prompts = module["parse_prompts"]("icon,content box")
        self.assertEqual(
            cli_prompts,
            [
                {"id": "icon", "text": "icon", "confidence_threshold": 0.30},
                {"id": "content_box", "text": "content box", "confidence_threshold": 0.30},
            ],
        )

        config_prompts = module["parse_prompts"](
            None,
            ["icon", {"id": "small_logo", "text": "small logo", "confidence_threshold": 0.42}],
        )
        self.assertEqual(config_prompts[0]["id"], "icon")
        self.assertEqual(config_prompts[1]["id"], "small_logo")
        self.assertEqual(config_prompts[1]["confidence_threshold"], 0.42)

    def test_resolve_run_config_uses_platform_specific_config_and_cli_overrides(self) -> None:
        module = load_sam_segment()
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "sam3.json"
            config_path.write_text(
                json.dumps(
                    {
                        "sam3_runtime_root": {
                            "darwin": "/mac/runtime",
                            "linux": "/linux/runtime",
                            "windows": "C:/runtime",
                        },
                        "python": {"darwin": "/mac/python"},
                        "device": {"darwin": "cpu", "linux": "auto", "windows": "auto"},
                        "prompts": [{"id": "icon", "text": "icon", "confidence_threshold": 0.31}],
                        "max_masks": 12,
                        "merge_threshold": 0.25,
                    }
                ),
                encoding="utf-8",
            )
            args = argparse.Namespace(
                config=str(config_path),
                sam3_runtime_root="/override/runtime",
                python=None,
                device="cpu",
                prompts="icon",
                max_masks=5,
                merge_threshold=0.0,
            )

            resolved = module["resolve_run_config"](args)

        self.assertEqual(resolved.runtime_root, Path("/override/runtime"))
        self.assertEqual(resolved.device, "cpu")
        self.assertEqual(resolved.max_masks, 5)
        self.assertEqual(resolved.merge_threshold, 0.0)
        self.assertEqual(resolved.prompts, [{"id": "icon", "text": "icon", "confidence_threshold": 0.30}])

    def test_sam3_paths_validate_reports_missing_runtime_files(self) -> None:
        module = load_sam_segment()
        with tempfile.TemporaryDirectory() as tmp:
            paths = module["Sam3Paths"](Path(tmp))
            with self.assertRaises(FileNotFoundError) as ctx:
                paths.validate()

        self.assertIn("models/sam3/sam3.pt", str(ctx.exception))
        self.assertIn("models/sam3/bpe_simple_vocab_16e6.txt.gz", str(ctx.exception))


class SamSegmentGeometryTests(unittest.TestCase):
    def test_overlap_ratio_uses_smaller_box_area(self) -> None:
        module = load_sam_segment()

        self.assertEqual(module["_overlap_ratio"]([0, 0, 10, 10], [20, 20, 30, 30]), 0.0)
        self.assertAlmostEqual(module["_overlap_ratio"]([0, 0, 10, 10], [5, 0, 15, 10]), 0.5)

    def test_merge_overlapping_merges_similar_overlapping_regions(self) -> None:
        module = load_sam_segment()
        regions = [
            {"id": "icon_001", "prompt_id": "icon", "prompt": "icon", "score": 0.9, "bbox": [0, 0, 10, 10], "area_ratio": 0.01},
            {"id": "icon_002", "prompt_id": "icon", "prompt": "icon", "score": 0.8, "bbox": [4, 0, 14, 10], "area_ratio": 0.01},
            {"id": "icon_003", "prompt_id": "icon", "prompt": "icon", "score": 0.7, "bbox": [40, 40, 50, 50], "area_ratio": 0.01},
        ]

        merged = module["_merge_overlapping"](regions, 0.5, image_area=1000)

        self.assertEqual(len(merged), 2)
        merged_boxes = sorted(region["bbox"] for region in merged)
        self.assertIn([0, 0, 14, 10], merged_boxes)
        self.assertIn([40, 40, 50, 50], merged_boxes)
        merged_region = next(region for region in merged if region["bbox"] == [0, 0, 14, 10])
        self.assertEqual(merged_region["id"], "icon_001")
        self.assertAlmostEqual(merged_region["area_ratio"], 0.14)

    def test_build_icon_crop_elements_outputs_crop_nobg_expert_candidates(self) -> None:
        module = load_sam_segment()
        result = module["build_icon_crop_elements"](
            [
                {"id": "icon_001", "prompt_id": "icon", "score": 0.75, "bbox": [10, 20, 40, 55]},
                {"id": "picture_001", "prompt_id": "picture", "score": 0.95, "bbox": [0, 0, 5, 5]},
            ]
        )

        self.assertEqual(result["schema"], "happyfigure.edit.sam3_icon_crops.v1")
        self.assertEqual(
            result["elements"],
            [
                {
                    "box_id": "SAM_ICON_001",
                    "kind": "icon",
                    "bbox": [10, 20, 30, 35],
                    "asset_strategy": "crop_nobg",
                    "source": "sam3",
                    "sam3_region_id": "icon_001",
                    "score": 0.75,
                    "notes": "SAM3 icon detection; keep as cropped image asset, not SVG line art.",
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
