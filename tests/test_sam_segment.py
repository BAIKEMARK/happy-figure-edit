from __future__ import annotations

import argparse
import json
import runpy
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sam_segment.py"
OCR_HELPER = ROOT / "scripts" / "ocr_icon_text.py"


def load_sam_segment() -> dict:
    return runpy.run_path(str(SCRIPT), run_name="sam_segment_test")


def load_ocr_helper() -> dict:
    return runpy.run_path(str(OCR_HELPER), run_name="ocr_icon_text_test")


class FakeOCROutput:
    def __init__(self, boxes, txts, scores):
        self.boxes = boxes
        self.txts = txts
        self.scores = scores


class FakeOCREngine:
    def __init__(self, output):
        self.output = output

    def __call__(self, _image, **_kwargs):
        return self.output


class SequenceFakeOCREngine:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.index = 0

    def __call__(self, _image, **_kwargs):
        output = self.outputs[self.index]
        self.index += 1
        return output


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

    def test_write_icon_text_risk_artifact_outputs_ocr_probe_json(self) -> None:
        from PIL import Image

        module = load_sam_segment()
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            image = Image.new("RGB", (100, 60), "white")
            icon_payload = {
                "schema": "happyfigure.edit.sam3_icon_crops.v1",
                "elements": [
                    {
                        "box_id": "SAM_ICON_001",
                        "kind": "icon",
                        "bbox": [20, 10, 20, 20],
                        "asset_strategy": "crop_nobg",
                        "source": "sam3",
                        "sam3_region_id": "icon_001",
                        "score": 0.91,
                    }
                ],
            }
            ocr_output = FakeOCROutput(
                boxes=[[[48, 12], [78, 12], [78, 24], [48, 24]]],
                txts=["Label"],
                scores=[0.96],
            )

            path = module["write_icon_text_risk_artifact"](
                out_dir,
                image,
                icon_payload,
                ocr_engine=FakeOCREngine(ocr_output),
                margin=16,
            )

            self.assertEqual(path, out_dir / "sam_icon_text_risks.json")
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], "happyfigure.edit.sam3_icon_text_risks.v1")
            self.assertFalse(payload["elements"][0]["needs_review"])
            self.assertEqual(payload["elements"][0]["risks"], [])


class IconTextRiskTests(unittest.TestCase):
    def test_ocr_text_outside_icon_bbox_is_recorded_without_review_risk(self) -> None:
        from PIL import Image

        module = load_ocr_helper()
        image = Image.new("RGB", (100, 60), "white")
        icon_payload = {
            "schema": "happyfigure.edit.sam3_icon_crops.v1",
            "elements": [
                {
                    "box_id": "SAM_ICON_001",
                    "kind": "icon",
                    "bbox": [20, 10, 20, 20],
                    "asset_strategy": "crop_nobg",
                    "source": "sam3",
                    "sam3_region_id": "icon_001",
                    "score": 0.91,
                }
            ],
        }
        ocr_output = FakeOCROutput(
            boxes=[[[48, 12], [78, 12], [78, 24], [48, 24]]],
            txts=["Label"],
            scores=[0.96],
        )

        result = module["build_icon_text_risks"](
            image,
            icon_payload,
            ocr_engine=FakeOCREngine(ocr_output),
            margin=16,
        )

        self.assertEqual(result["schema"], "happyfigure.edit.sam3_icon_text_risks.v1")
        element = result["elements"][0]
        self.assertEqual(element["box_id"], "SAM_ICON_001")
        self.assertFalse(element["needs_review"])
        self.assertEqual(element["risks"], [])
        self.assertEqual(element["text_regions"][0]["placement"], "outside_nearby")

    def test_ocr_text_crossing_icon_bbox_marks_boundary_risk(self) -> None:
        from PIL import Image

        module = load_ocr_helper()
        image = Image.new("RGB", (100, 60), "white")
        icon_payload = {
            "schema": "happyfigure.edit.sam3_icon_crops.v1",
            "elements": [
                {
                    "box_id": "SAM_ICON_001",
                    "kind": "icon",
                    "bbox": [20, 10, 20, 20],
                    "asset_strategy": "crop_nobg",
                    "source": "sam3",
                    "sam3_region_id": "icon_001",
                    "score": 0.91,
                }
            ],
        }
        ocr_output = FakeOCROutput(
            boxes=[[[24, 12], [50, 12], [50, 24], [24, 24]]],
            txts=["Label"],
            scores=[0.96],
        )

        result = module["build_icon_text_risks"](
            image,
            icon_payload,
            ocr_engine=FakeOCREngine(ocr_output),
            margin=16,
        )

        element = result["elements"][0]
        self.assertTrue(element["needs_review"])
        self.assertEqual(element["risks"], ["text_crosses_icon_boundary"])
        self.assertEqual(element["text_regions"][0]["placement"], "crosses_icon_boundary")

    def test_ocr_text_barely_touching_icon_edge_is_not_boundary_risk(self) -> None:
        from PIL import Image

        module = load_ocr_helper()
        image = Image.new("RGB", (1000, 800), "white")
        icon_payload = {
            "schema": "happyfigure.edit.sam3_icon_crops.v1",
            "elements": [
                {
                    "box_id": "SAM_ICON_017",
                    "kind": "icon",
                    "bbox": [859, 571, 74, 72],
                    "asset_strategy": "crop_nobg",
                    "source": "sam3",
                    "sam3_region_id": "icon_017",
                    "score": 0.88,
                }
            ],
        }
        ocr_output = FakeOCROutput(
            boxes=[[[26, 92], [83, 92], [83, 117], [26, 117]]],
            txts=["Expert"],
            scores=[1.0],
        )

        result = module["build_icon_text_risks"](
            image,
            icon_payload,
            ocr_engine=FakeOCREngine(ocr_output),
            margin=24,
        )

        element = result["elements"][0]
        self.assertFalse(element["needs_review"])
        self.assertEqual(element["risks"], [])
        self.assertEqual(element["text_regions"][0]["placement"], "outside_nearby")

    def test_ocr_single_character_glyph_like_text_is_not_boundary_risk(self) -> None:
        from PIL import Image

        module = load_ocr_helper()
        image = Image.new("RGB", (1376, 768), "white")
        icon_payload = {
            "schema": "happyfigure.edit.sam3_icon_crops.v1",
            "elements": [
                {
                    "box_id": "SAM_ICON_022",
                    "kind": "icon",
                    "bbox": [1306, 185, 21, 24],
                    "asset_strategy": "crop_nobg",
                    "source": "sam3",
                    "sam3_region_id": "icon_022",
                    "score": 0.64,
                },
                {
                    "box_id": "SAM_ICON_031",
                    "kind": "icon",
                    "bbox": [1235, 292, 87, 43],
                    "asset_strategy": "crop_nobg",
                    "source": "sam3",
                    "sam3_region_id": "icon_031",
                    "score": 0.46,
                },
            ],
        }
        ocr_engine = SequenceFakeOCREngine(
            [
                FakeOCROutput(
                    boxes=[[[21, 23], [47, 23], [47, 51], [21, 51]]],
                    txts=["Q"],
                    scores=[0.99322],
                ),
                FakeOCROutput(
                    boxes=[[[60, 34], [114, 34], [114, 73], [60, 73]]],
                    txts=["0"],
                    scores=[0.50284],
                ),
            ]
        )

        result = module["build_icon_text_risks"](
            image,
            icon_payload,
            ocr_engine=ocr_engine,
            margin=24,
        )

        for element in result["elements"]:
            self.assertFalse(element["needs_review"])
            self.assertEqual(element["risks"], [])
            self.assertEqual(element["text_regions"][0]["placement"], "glyph_like_single_character")

    def test_ocr_text_inside_icon_bbox_is_not_external_label_risk(self) -> None:
        from PIL import Image

        module = load_ocr_helper()
        image = Image.new("RGB", (100, 60), "white")
        icon_payload = {
            "schema": "happyfigure.edit.sam3_icon_crops.v1",
            "elements": [
                {
                    "box_id": "SAM_ICON_001",
                    "kind": "icon",
                    "bbox": [20, 10, 40, 24],
                    "asset_strategy": "crop_nobg",
                    "source": "sam3",
                    "sam3_region_id": "icon_001",
                    "score": 0.88,
                }
            ],
        }
        ocr_output = FakeOCROutput(
            boxes=[[[28, 14], [48, 14], [48, 25], [28, 25]]],
            txts=["AI"],
            scores=[0.93],
        )

        result = module["build_icon_text_risks"](
            image,
            icon_payload,
            ocr_engine=FakeOCREngine(ocr_output),
            margin=16,
        )

        element = result["elements"][0]
        self.assertFalse(element["needs_review"])
        self.assertEqual(element["risks"], [])
        self.assertEqual(element["text_regions"][0]["placement"], "inside_icon")


if __name__ == "__main__":
    unittest.main()
