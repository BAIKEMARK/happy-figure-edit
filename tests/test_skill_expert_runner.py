import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw
from pptx import Presentation


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts" / "run_expert_mvp.py"
DOWNLOAD_SAMPLE = Path("/Users/zdl/Downloads/attention__nano-banana-pro.png")
SAMPLE = DOWNLOAD_SAMPLE if DOWNLOAD_SAMPLE.is_file() else ROOT.parent / "fixtures" / "attention__nano-banana-pro.png"


def quality_summary_for(run_dir: Path) -> str:
    from happy_figure_edit import workflow

    return workflow.quality_summary_text_from_path(run_dir / "quality_report.json")


class SkillExpertRunnerTest(unittest.TestCase):
    def test_normalize_element_analysis_wraps_bare_element_list(self) -> None:
        from happy_figure_edit import workflow

        wrapped = workflow.normalize_element_analysis_shape(
            [
                {
                    "box_id": "T001",
                    "bbox": [0, 0, 10, 10],
                    "kind": "text",
                    "asset_strategy": "svg_self_draw",
                }
            ],
            100,
            80,
        )

        self.assertEqual(wrapped["schema"], "happyfigure.edit.element_analysis.v1")
        self.assertEqual(wrapped["canvas"], {"width": 100, "height": 80})
        self.assertEqual(wrapped["elements"][0]["box_id"], "T001")

    def test_normalize_element_analysis_fills_missing_canvas_on_object(self) -> None:
        from happy_figure_edit import workflow

        normalized = workflow.normalize_element_analysis_shape(
            {
                "schema": "happyfigure.edit.element_analysis.v1",
                "elements": [
                    {
                        "box_id": "T001",
                        "bbox": [0, 0, 10, 10],
                        "kind": "text",
                        "asset_strategy": "svg_self_draw",
                    }
                ],
            },
            100,
            80,
        )

        self.assertEqual(normalized["canvas"], {"width": 100, "height": 80})
        self.assertEqual(normalized["source"], "model_response_normalized")
        self.assertEqual(normalized["review"]["status"], "normalized")

    def test_normalize_svg_canvas_root_sets_evidence_dimensions(self) -> None:
        from happy_figure_edit import workflow

        svg = "<svg xmlns='http://www.w3.org/2000/svg' width='1366' height='768' viewBox='0 0 1366 768'></svg>"

        normalized = workflow.normalize_svg_canvas_root(svg, 1376, 768)

        self.assertIn('width="1376"', normalized)
        self.assertIn('height="768"', normalized)
        self.assertIn('viewBox="0 0 1376 768"', normalized)

    def test_normalize_svg_canvas_root_keeps_matching_svg_unchanged(self) -> None:
        from happy_figure_edit import workflow

        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1376" height="768" viewBox="0 0 1376 768"><rect width="1" height="1"/></svg>'

        self.assertEqual(workflow.normalize_svg_canvas_root(svg, 1376, 768), svg)

    def write_empty_sam3_icon_crops(self, out_dir: Path) -> None:
        sam3_dir = out_dir / "sam3"
        sam3_dir.mkdir()
        (sam3_dir / "sam_icon_crops.json").write_text(
            json.dumps(
                {
                    "schema": "happyfigure.edit.sam3_icon_crops.v1",
                    "elements": [],
                }
            ),
            encoding="utf-8",
        )

    def write_ocr_text_spans(self, out_dir: Path, spans: list[dict]) -> None:
        ocr_dir = out_dir / "ocr"
        ocr_dir.mkdir(exist_ok=True)
        (ocr_dir / "text_spans.json").write_text(
            json.dumps(
                {
                    "schema": "happyfigure.edit.ocr_text_spans.v1",
                    "source": "rapidocr_full_image",
                    "spans": spans,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def write_arrow_candidates(self, out_dir: Path, candidates: list[dict]) -> None:
        arrow_dir = out_dir / "arrows"
        arrow_dir.mkdir(exist_ok=True)
        (arrow_dir / "arrow_candidates.json").write_text(
            json.dumps(
                {
                    "schema": "happyfigure.edit.arrow_candidates.v1",
                    "candidates": candidates,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def ocr_span(
        self,
        text_id: str,
        text: str,
        bbox: list[int],
        *,
        role_hint: str = "primary_text_candidate",
        suppress: bool = False,
    ) -> dict:
        x, y, w, h = bbox
        return {
            "text_id": text_id,
            "text": text,
            "bbox": bbox,
            "polygon": [[x, y], [x + w, y], [x + w, y + h], [x, y + h]],
            "score": 0.93,
            "estimated_font_size_px": max(1, int(h * 0.8)),
            "estimated_color": "#111111",
            "estimated_weight": "regular",
            "role_hint": role_hint,
            "suppress_from_label_review": suppress,
        }

    def assert_openable_pptx_without_repair_prone_minimal_package(self, path: Path) -> None:
        presentation = Presentation(str(path))
        self.assertEqual(len(presentation.slides), 1)
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
        for required in [
            "ppt/theme/theme1.xml",
            "ppt/slideMasters/slideMaster1.xml",
            "ppt/slideLayouts/slideLayout1.xml",
        ]:
            self.assertIn(required, names)

    def assert_pptx_has_no_raster_media(self, path: Path) -> None:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            slide = archive.read("ppt/slides/slide1.xml").decode("utf-8")
        self.assertFalse(any(name.startswith("ppt/media/") for name in names), names)
        self.assertNotIn("<p:pic>", slide)

    def test_apply_response_uses_lightweight_crop_nobg_when_rmbg_is_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (80, 60), "white")
            draw = ImageDraw.Draw(canvas)
            draw.rectangle([20, 15, 39, 34], fill="black")
            canvas.save(image)
            out_dir = root / "run"

            subprocess.run(
                [sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)],
                check=True,
            )
            self.write_empty_sam3_icon_crops(out_dir)
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 80, "height": 60},
                            "strategy_summary": "Requires RMBG for foreground crop.",
                            "elements": [
                                {
                                    "box_id": "I001",
                                    "bbox": [20, 15, 20, 20],
                                    "kind": "icon",
                                    "asset_strategy": "crop_nobg",
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60" viewBox="0 0 80 60">'
                            '<rect x="0" y="0" width="80" height="60" fill="white"/>'
                            '<image href="assets/I001.png" x="20" y="15" width="20" height="20"/>'
                            "</svg>"
                        ),
                    }
                ),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["HFE_RMBG_MODEL_PATH"] = str(root / "missing-rmbg.onnx")
            env.pop("HFE_ENABLE_RMBG", None)
            result = subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "apply-response",
                    "--run-dir",
                    str(out_dir),
                    "--response",
                    str(response),
                ],
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            asset = out_dir / "assets" / "I001.png"
            self.assertTrue(asset.is_file())
            with Image.open(asset) as image_asset:
                self.assertEqual(image_asset.mode, "RGBA")
            generated = json.loads((out_dir / "generated_assets.json").read_text(encoding="utf-8"))
            self.assertEqual(
                generated["assets"]["I001"]["background_removal"]["method"],
                "border_connected_foreground_mask",
            )

    def test_apply_response_requires_rmbg_model_when_rmbg_is_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (80, 60), "white")
            draw = ImageDraw.Draw(canvas)
            draw.rectangle([20, 15, 39, 34], fill="black")
            canvas.save(image)
            out_dir = root / "run"

            subprocess.run(
                [sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)],
                check=True,
            )
            self.write_empty_sam3_icon_crops(out_dir)
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 80, "height": 60},
                            "strategy_summary": "Requires RMBG for foreground crop.",
                            "elements": [
                                {
                                    "box_id": "I001",
                                    "bbox": [20, 15, 20, 20],
                                    "kind": "icon",
                                    "asset_strategy": "crop_nobg",
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60" viewBox="0 0 80 60">'
                            '<rect x="0" y="0" width="80" height="60" fill="white"/>'
                            '<image href="assets/I001.png" x="20" y="15" width="20" height="20"/>'
                            "</svg>"
                        ),
                    }
                ),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["HFE_RMBG_MODEL_PATH"] = str(root / "missing-rmbg.onnx")
            env["HFE_ENABLE_RMBG"] = "1"
            result = subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "apply-response",
                    "--run-dir",
                    str(out_dir),
                    "--response",
                    str(response),
                ],
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("RMBG-2.0 ONNX model is required", result.stderr + result.stdout)
            self.assertIn("scripts/setup_rmbg.py", result.stderr + result.stdout)

    def test_rmbg_onnx_uses_modelscope_raw_alpha_without_minmax(self) -> None:
        import numpy as np

        from scripts.image_assets import RMBG2OnnxBackgroundRemover

        class FakeSession:
            def __init__(self) -> None:
                self.batch = None

            def run(self, output_names, inputs):
                del output_names
                self.batch = next(iter(inputs.values()))
                alpha = np.full((1, 1, 1024, 1024), 0.25, dtype=np.float32)
                alpha[:, :, :, 512:] = 0.75
                return [alpha]

        fake_session = FakeSession()
        remover = RMBG2OnnxBackgroundRemover.__new__(RMBG2OnnxBackgroundRemover)
        remover._np = np
        remover._session = fake_session
        remover._input_name = "input"
        remover._output_name = "output"

        result = remover.remove_background(Image.new("RGB", (1024, 1), "white"))

        self.assertIsNotNone(fake_session.batch)
        self.assertGreaterEqual(float(fake_session.batch.min()), 0.0)
        self.assertLessEqual(float(fake_session.batch.max()), 1.0)
        self.assertEqual(result.getpixel((128, 0))[3], 63)
        self.assertEqual(result.getpixel((896, 0))[3], 191)

    def test_prompt_templates_exist(self) -> None:
        prompts_dir = ROOT / "prompts"
        expected = {
            "reconstruct_draft.md": ["happyfigure.edit.expert_response.v1", "svg_self_draw", "SAM_ICON"],
            "visual_revision.md": ["complete replacement", "quality_report.json", "ARR_###"],
        }
        for filename, required_texts in expected.items():
            text = (prompts_dir / filename).read_text(encoding="utf-8")
            for required in required_texts:
                self.assertIn(required, text)

    def test_redrawn_arrow_golden_fixture_is_clean_valid_svg(self) -> None:
        from happy_figure_edit import workflow

        svg = (ROOT / "tests" / "fixtures" / "redrawn_clean_arrows.svg").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            workflow.validate_svg(svg, Path(tmp), 120, 80)

        self.assertNotIn("<image", svg)
        self.assertIn("<polyline", svg)
        self.assertIn("<polygon", svg)
        self.assertIn("stroke-dasharray", svg)

    def test_arrow_vectorization_requires_matching_analysis_and_svg_box_ids(self) -> None:
        from happy_figure_edit import workflow

        analysis = {
            "elements": [
                {
                    "box_id": "A001",
                    "kind": "arrow",
                    "asset_strategy": "svg_self_draw",
                    "source_candidate_ids": ["ARR_001"],
                }
            ]
        }
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80">'
            '<g data-arrow-candidate-id="ARR_001" data-box-id="WRONG"><line x1="0" y1="0" x2="10" y2="0"/></g>'
            "</svg>"
        )

        self.assertEqual(workflow.model_vectorized_arrow_candidate_ids(analysis, svg), set())

    def test_skill_workflow_keeps_runner_commands_constrained(self) -> None:
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        for required in [
            "Run commands from the directory containing this `SKILL.md`",
            "Do not `cd` into the work directory",
            "Do not inspect `src/`, `scripts/`, or the packaged `_vendor` converter source",
            "hfe segment-icons",
            "Run required SAM3 icon detection",
            "Missing `sam_icon_crops.json` is a hard",
            "hfe apply",
            "Re-run `hfe apply` after each expert response update",
        ]:
            self.assertIn(required, skill)
        self.assertNotIn("Optional SAM3", skill)

    def test_expert_runner_generates_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "run"

            subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "--image",
                    str(SAMPLE),
                    "--out-dir",
                    str(out_dir),
                ],
                check=True,
            )

            evidence = json.loads((out_dir / "evidence.json").read_text(encoding="utf-8"))
            self.assertEqual(evidence["schema"], "happyfigure.edit.skill_evidence.v1")
            self.assertEqual(evidence["image"]["width"], 2752)
            self.assertEqual(evidence["image"]["height"], 1536)
            self.assertNotIn("overlay", evidence["artifacts"])

            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            self.assertEqual(analysis["schema"], "happyfigure.edit.element_analysis.v1")
            self.assertEqual(analysis["source"], "skill_expert_mvp_baseline")
            self.assertEqual(analysis["elements"][0]["asset_strategy"], "crop")
            self.assertEqual(analysis["elements"][0]["bbox"], [0, 0, 2752, 1536])

            self.assertFalse((out_dir / "expert_prompt.md").exists())

            svg_path = out_dir / "output.svg"
            root = ET.parse(svg_path).getroot()
            self.assertEqual(root.attrib["viewBox"], "0 0 2752 1536")
            self.assertEqual(root.attrib["width"], "2752")
            self.assertEqual(root.attrib["height"], "1536")
            self.assertIn("attention__nano-banana-pro.png", svg_path.read_text(encoding="utf-8"))

            self.assertFalse((out_dir / "output.pptx").exists())
            self.assertFalse((out_dir / "output.trace.json").exists())

            status = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))["status"]
            self.assertEqual(status["status"], "ok")
            self.assertEqual(
                sorted(status["outputs"]),
                [
                    "element_analysis",
                    "element_overlay",
                    "evidence",
                    "quality_report",
                    "svg",
                ],
            )
            self.assertTrue((out_dir / "element_overlay.png").exists())
            self.assertFalse((out_dir / "report.html").exists())
            self.assertFalse((out_dir / "report_details.txt").exists())
            self.assertFalse((out_dir / "quality_summary.txt").exists())

    def test_apply_response_merges_sam3_icon_crops_into_element_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            image = Image.new("RGB", (120, 80), "white")
            draw = ImageDraw.Draw(image)
            draw.rectangle([30, 20, 49, 39], fill="black")
            image.save(image_path)
            out_dir = root / "run"

            subprocess.run(
                [sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)],
                check=True,
            )
            sam3_dir = out_dir / "sam3"
            sam3_dir.mkdir()
            (sam3_dir / "sam_icon_crops.json").write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.sam3_icon_crops.v1",
                        "elements": [
                            {
                                "box_id": "SAM_ICON_001",
                                "kind": "icon",
                                "bbox": [30, 20, 20, 20],
                                "asset_strategy": "crop_nobg",
                                "source": "sam3",
                                "sam3_region_id": "icon_001",
                                "score": 0.91,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (sam3_dir / "sam_icon_text_risks.json").write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.sam3_icon_text_risks.v1",
                        "source": "rapidocr_local_probe",
                        "elements": [
                            {
                                "box_id": "SAM_ICON_001",
                                "bbox": [30, 20, 20, 20],
                                "score": 0.91,
                                "needs_review": True,
                                "risks": ["text_crosses_icon_boundary"],
                                "text_regions": [
                                    {
                                        "text": "Label",
                                        "score": 0.96,
                                        "bbox": [28, 18, 55, 34],
                                        "placement": "crosses_icon_boundary",
                                    }
                                ],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 80},
                            "strategy_summary": "Text and SAM3 icon crop candidates.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "bbox": [5, 5, 40, 12],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80"><rect x="0" y="0" width="120" height="80" fill="white"/></svg>',
                        "notes": ["SAM3 icons should be merged before overlay generation."],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            sam_icon = next(element for element in analysis["elements"] if element["box_id"] == "SAM_ICON_001")
            self.assertEqual(sam_icon["asset_strategy"], "crop_nobg")
            self.assertEqual(sam_icon["locked_by"], "sam3")
            self.assertEqual(sam_icon["review_policy"], "preserve_bbox")
            self.assertEqual(sam_icon["ocr_text_risk"]["risks"], ["text_crosses_icon_boundary"])
            self.assertTrue((out_dir / "assets" / "SAM_ICON_001.png").is_file())
            svg_text = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertIn('href="assets/SAM_ICON_001.png"', svg_text)
            self.assertIn('data-box-id="SAM_ICON_001"', svg_text)
            self.assertTrue((out_dir / "element_overlay.png").is_file())
            copied_response = json.loads((out_dir / "expert_response.json").read_text(encoding="utf-8"))
            self.assertTrue(
                any(
                    element.get("box_id") == "SAM_ICON_001"
                    for element in copied_response["element_analysis"]["elements"]
                )
            )
            self.assertTrue((out_dir / "quality_report.json").exists())
            self.assertFalse((out_dir / "report.html").exists())
            self.assertFalse((out_dir / "report_details.txt").exists())
            self.assertFalse((out_dir / "quality_summary.txt").exists())
            with Image.open(out_dir / "element_overlay.png") as overlay:
                pixels = overlay.convert("RGBA")
                red_pixels = sum(
                    1
                    for px in range(25, 59)
                    for py in range(15, 43)
                    if pixels.getpixel((px, py))[0] > 200
                    and pixels.getpixel((px, py))[1] < 120
                    and pixels.getpixel((px, py))[2] < 120
                )
                self.assertGreater(red_pixels, 20)

    def test_apply_response_allows_ai_reviewed_sam3_bbox_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            image = Image.new("RGB", (120, 80), "white")
            draw = ImageDraw.Draw(image)
            draw.rectangle([30, 20, 49, 39], fill="black")
            image.save(image_path)
            out_dir = root / "run"

            subprocess.run(
                [sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)],
                check=True,
            )
            sam3_dir = out_dir / "sam3"
            sam3_dir.mkdir()
            (sam3_dir / "sam_icon_crops.json").write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.sam3_icon_crops.v1",
                        "elements": [
                            {
                                "box_id": "SAM_ICON_001",
                                "kind": "icon",
                                "bbox": [30, 20, 20, 20],
                                "asset_strategy": "crop_nobg",
                                "source": "sam3",
                                "sam3_region_id": "icon_001",
                                "score": 0.91,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 80},
                            "strategy_summary": "AI adjusted a visibly wrong SAM3 bbox.",
                            "elements": [
                                {
                                    "box_id": "SAM_ICON_001",
                                    "bbox": [28, 18, 24, 24],
                                    "kind": "icon",
                                    "asset_strategy": "crop_nobg",
                                    "reason": "AI/VLM corrected the SAM3 bbox because the unified overlay showed a clear miss.",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80"><rect x="0" y="0" width="120" height="80" fill="white"/></svg>',
                        "notes": ["AI/VLM may override a clearly bad SAM3 bbox by reusing the SAM_ICON id."],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            sam_icons = [element for element in analysis["elements"] if element.get("box_id") == "SAM_ICON_001"]
            self.assertEqual(len(sam_icons), 1)
            sam_icon = sam_icons[0]
            self.assertEqual(sam_icon["bbox"], [28, 18, 24, 24])
            self.assertEqual(sam_icon["original_sam3_bbox"], [30, 20, 20, 20])
            self.assertEqual(sam_icon["source"], "sam3_ai_review")
            self.assertEqual(sam_icon["locked_by"], "ai_review")
            self.assertEqual(sam_icon["review_policy"], "ai_reviewed_sam3_override")
            repair = json.loads((out_dir / "crop_repair_report.json").read_text(encoding="utf-8"))
            self.assertIn("SAM_ICON_001", {row["box_id"] for row in repair["skipped"]})

    def test_apply_response_requires_sam3_icon_crops_before_expert_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (120, 80), "white").save(image_path)
            out_dir = root / "run"

            subprocess.run(
                [sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)],
                check=True,
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 80},
                            "strategy_summary": "Simple response without required SAM3 evidence.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "bbox": [5, 5, 40, 12],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80"><rect x="0" y="0" width="120" height="80" fill="white"/></svg>',
                        "notes": ["SAM3 is required before apply-response."],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("sam3/sam_icon_crops.json", result.stderr + result.stdout)

    def test_apply_response_fails_for_unknown_ocr_text_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (120, 80), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_ocr_text_spans(out_dir, [self.ocr_span("TXT_001", "Encoder", [20, 18, 50, 16])])
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 80},
                            "strategy_summary": "References one OCR text candidate.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": ["TXT_999"],
                                    "bbox": [20, 18, 50, 16],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "text": "Encoder",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80"><rect x="0" y="0" width="120" height="80" fill="white"/><text x="20" y="32" font-size="13">Encoder</text></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("TXT_999", result.stderr + result.stdout)

    def test_apply_response_fails_for_unknown_arrow_candidate_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (120, 80), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_arrow_candidates(out_dir, [])
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 80},
                            "strategy_summary": "References an unknown arrow candidate.",
                            "elements": [
                                {
                                    "box_id": "A001",
                                    "source_candidate_ids": ["ARR_404"],
                                    "bbox": [20, 30, 70, 8],
                                    "kind": "arrow",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80"><rect x="0" y="0" width="120" height="80" fill="white"/></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ARR_404", result.stderr + result.stdout)

    def test_apply_response_inserts_svg_arrow_from_candidate_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (120, 80), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_arrow_candidates(
                out_dir,
                [
                    {
                        "arrow_id": "ARR_001",
                        "bbox": [12, 28, 90, 10],
                        "source_prompts": ["arrow"],
                        "score": 0.91,
                        "polyline": [[12, 32], [92, 32], [102, 32]],
                        "marker_start": False,
                        "marker_end": True,
                        "stroke": "#333333",
                        "stroke_width": 2.5,
                        "path_type": "polyline",
                        "vectorization_status": "ok",
                        "confidence": 0.86,
                    }
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 80},
                            "strategy_summary": "References a deterministic arrow candidate.",
                            "elements": [
                                {
                                    "box_id": "A001",
                                    "source_candidate_ids": ["ARR_001"],
                                    "bbox": [12, 28, 90, 10],
                                    "kind": "arrow",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "high",
                                    "reason": "Use arrow candidate geometry.",
                                    "evidence": ["ARR_001"],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80">'
                            '<defs><marker id="arrowhead" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">'
                            '<path d="M0 0 L8 4 L0 8 Z" fill="#333333"/></marker></defs>'
                            '<rect x="0" y="0" width="120" height="80" fill="white"/>'
                            '<g data-arrow-candidate-id="ARR_001" data-box-id="A001">'
                            '<polyline points="12,32 92,32 102,32" fill="none" stroke="#333333" '
                            'stroke-width="2.5" marker-end="url(#arrowhead)"/></g></svg>'
                        ),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            svg = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertIn('data-arrow-candidate-id="ARR_001"', svg)
            self.assertIn("<polyline", svg)
            self.assertIn("marker-end", svg)
            self.assertNotIn('href="assets/AUTO_ARR_001.png"', svg)
            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            self.assertEqual(quality["arrow_review"]["referenced_arrow_count"], 1)
            self.assertEqual(quality["arrow_review"]["model_vectorized_count"], 1)
            self.assertEqual(quality["arrow_review"]["fallback_mask_count"], 0)
            self.assertEqual(quality["arrow_review"]["unreferenced_high_confidence"], [])

    def test_apply_response_auto_merges_high_quality_arrow_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (140, 90), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_arrow_candidates(
                out_dir,
                [
                    {
                        "arrow_id": "ARR_001",
                        "bbox": [16, 36, 100, 12],
                        "source_prompts": ["arrow"],
                        "score": 0.88,
                        "polyline": [[16, 42], [92, 42], [116, 42]],
                        "marker_start": False,
                        "marker_end": True,
                        "stroke": "#333333",
                        "stroke_width": 2.5,
                        "path_type": "polyline",
                        "vectorization_status": "ok",
                        "confidence": 0.86,
                    }
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 140, "height": 90},
                            "strategy_summary": "Model omitted deterministic arrow candidates.",
                            "elements": [
                                {
                                    "box_id": "BG001",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 140, 90],
                                    "kind": "panel",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="90" viewBox="0 0 140 90"><rect x="0" y="0" width="140" height="90" fill="white"/></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            svg = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertIn('href="assets/AUTO_ARR_001.png"', svg)
            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            arrow_elements = [row for row in analysis["elements"] if row.get("source_candidate_ids") == ["ARR_001"]]
            self.assertEqual(len(arrow_elements), 1)
            self.assertEqual(arrow_elements[0]["locked_by"], "arrow_candidate")
            self.assertEqual(arrow_elements[0]["asset_strategy"], "crop_nobg")
            draw_plan = json.loads((out_dir / "arrows" / "arrow_draw_plan.json").read_text(encoding="utf-8"))
            self.assertEqual(draw_plan["candidates"][0]["status"], "fallback_mask")
            self.assertEqual(draw_plan["candidates"][0]["asset_strategy"], "crop_nobg")
            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            self.assertEqual(quality["arrow_review"]["referenced_arrow_count"], 1)

    def test_apply_response_auto_merges_detected_arrow_even_when_vector_confidence_is_low(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (140, 90), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_arrow_candidates(
                out_dir,
                [
                    {
                        "arrow_id": "ARR_001",
                        "bbox": [16, 36, 100, 12],
                        "source_prompts": ["arrow"],
                        "score": 0.41,
                        "polyline": [[16, 42], [116, 42]],
                        "marker_start": False,
                        "marker_end": False,
                        "stroke": "#333333",
                        "stroke_width": 2.5,
                        "path_type": "polyline",
                        "vectorization_status": "ok",
                        "confidence": 0.55,
                    }
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 140, "height": 90},
                            "strategy_summary": "Detected arrow candidates must be covered.",
                            "elements": [
                                {
                                    "box_id": "BG001",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 140, 90],
                                    "kind": "panel",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="90" viewBox="0 0 140 90"><rect x="0" y="0" width="140" height="90" fill="white"/></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            svg = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertIn('href="assets/AUTO_ARR_001.png"', svg)
            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            arrow_elements = [row for row in analysis["elements"] if row.get("source_candidate_ids") == ["ARR_001"]]
            self.assertEqual(len(arrow_elements), 1)
            self.assertEqual(arrow_elements[0]["asset_strategy"], "crop_nobg")

    def test_apply_response_auto_merges_overly_thick_arrow_candidate_with_clamped_svg_width(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (140, 90), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_arrow_candidates(
                out_dir,
                [
                    {
                        "arrow_id": "ARR_001",
                        "bbox": [16, 36, 100, 12],
                        "source_prompts": ["arrow"],
                        "score": 0.88,
                        "polyline": [[16, 42], [116, 42]],
                        "marker_start": False,
                        "marker_end": True,
                        "stroke": "#333333",
                        "stroke_width": 13.0,
                        "path_type": "polyline",
                        "vectorization_status": "ok",
                        "confidence": 0.86,
                    }
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 140, "height": 90},
                            "strategy_summary": "Detected thick arrow candidates must still be covered.",
                            "elements": [
                                {
                                    "box_id": "BG001",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 140, 90],
                                    "kind": "panel",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="90" viewBox="0 0 140 90"><rect x="0" y="0" width="140" height="90" fill="white"/></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            svg = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertIn('href="assets/AUTO_ARR_001.png"', svg)

    def test_apply_response_uses_masked_crop_asset_for_arrow_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            image = Image.new("RGB", (140, 90), "white")
            draw = ImageDraw.Draw(image)
            draw.rectangle((16, 36, 120, 50), fill="#dfeaf7")
            draw.line((16, 42, 116, 42), fill="#333333", width=3)
            draw.polygon([(116, 42), (106, 36), (106, 48)], fill="#333333")
            image.save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            mask_dir = out_dir / "arrows" / "masks"
            mask_dir.mkdir(parents=True, exist_ok=True)
            mask = Image.new("L", (140, 90), 0)
            mask_draw = ImageDraw.Draw(mask)
            mask_draw.rectangle((16, 36, 120, 50), fill=255)
            mask.save(mask_dir / "ARR_001.png")
            self.write_arrow_candidates(
                out_dir,
                [
                    {
                        "arrow_id": "ARR_001",
                        "bbox": [16, 36, 104, 14],
                        "source_prompts": ["arrow"],
                        "score": 0.82,
                        "polyline": [],
                        "marker_start": False,
                        "marker_end": False,
                        "stroke": "#333333",
                        "stroke_width": 2.0,
                        "path_type": "unknown",
                        "vectorization_status": "failed",
                        "failure_reason": "mask_too_small",
                        "confidence": 0.2,
                        "mask_path": "arrows/masks/ARR_001.png",
                    }
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 140, "height": 90},
                            "strategy_summary": "Failed arrow vectorization still needs coverage.",
                            "elements": [
                                {
                                    "box_id": "BG001",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 140, 90],
                                    "kind": "panel",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="90" viewBox="0 0 140 90"><rect x="0" y="0" width="140" height="90" fill="white"/></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            svg = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertIn('href="assets/AUTO_ARR_001.png"', svg)
            self.assertTrue((out_dir / "assets" / "AUTO_ARR_001.png").is_file())
            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            arrow_elements = [row for row in analysis["elements"] if row.get("source_candidate_ids") == ["ARR_001"]]
            self.assertEqual(len(arrow_elements), 1)
            self.assertEqual(arrow_elements[0]["asset_strategy"], "crop_nobg")
            self.assertEqual(arrow_elements[0]["bbox"], [16, 36, 104, 14])
            with Image.open(out_dir / "assets" / "AUTO_ARR_001.png") as asset:
                self.assertEqual(asset.mode, "RGBA")
                self.assertGreater(asset.getchannel("A").getbbox()[2], 90)
                self.assertEqual(asset.getpixel((2, 2))[3], 0)
            draw_plan = json.loads((out_dir / "arrows" / "arrow_draw_plan.json").read_text(encoding="utf-8"))
            self.assertEqual(draw_plan["candidates"][0]["asset_strategy"], "crop_nobg")
            generated = json.loads((out_dir / "generated_assets.json").read_text(encoding="utf-8"))
            self.assertNotIn("repair", generated["assets"]["AUTO_ARR_001"])

    def test_apply_response_auto_merges_moderately_thick_arrow_candidate_with_clamped_svg_width(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (160, 90), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_arrow_candidates(
                out_dir,
                [
                    {
                        "arrow_id": "ARR_001",
                        "bbox": [20, 38, 88, 20],
                        "source_prompts": ["arrow"],
                        "score": 0.82,
                        "polyline": [[20, 48], [108, 48]],
                        "marker_start": False,
                        "marker_end": True,
                        "stroke": "#333333",
                        "stroke_width": 8.5,
                        "path_type": "polyline",
                        "vectorization_status": "ok",
                        "confidence": 0.8,
                    }
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 160, "height": 90},
                            "strategy_summary": "Moderately thick arrow should still be used.",
                            "elements": [
                                {
                                    "box_id": "BG001",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 160, 90],
                                    "kind": "panel",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90" viewBox="0 0 160 90"><rect x="0" y="0" width="160" height="90" fill="white"/></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            svg = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertIn('href="assets/AUTO_ARR_001.png"', svg)

    def test_apply_response_requires_exact_candidate_mapping_instead_of_bbox_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (160, 90), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_arrow_candidates(
                out_dir,
                [
                    {
                        "arrow_id": "ARR_001",
                        "bbox": [20, 38, 88, 20],
                        "source_prompts": ["arrow"],
                        "score": 0.82,
                        "polyline": [[20, 48], [108, 48]],
                        "marker_start": False,
                        "marker_end": True,
                        "stroke": "#333333",
                        "stroke_width": 4.0,
                        "path_type": "polyline",
                        "vectorization_status": "ok",
                        "confidence": 0.8,
                    }
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 160, "height": 90},
                            "strategy_summary": "Model already drew an arrow in the same place.",
                            "elements": [
                                {
                                    "box_id": "A001",
                                    "source_candidate_ids": [],
                                    "bbox": [18, 36, 92, 24],
                                    "kind": "arrow",
                                    "asset_strategy": "svg_self_draw",
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90" viewBox="0 0 160 90">'
                            '<rect x="0" y="0" width="160" height="90" fill="white"/>'
                            '<line x1="20" y1="48" x2="108" y2="48" stroke="#333333" stroke-width="3"/>'
                            "</svg>"
                        ),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            svg = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertNotIn('data-arrow-candidate-id="ARR_001"', svg)
            self.assertIn('href="assets/AUTO_ARR_001.png"', svg)

    def test_apply_response_reports_ocr_text_mismatch_without_failing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (120, 80), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_ocr_text_spans(out_dir, [self.ocr_span("TXT_001", "Encoder", [20, 18, 50, 16])])
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 80},
                            "strategy_summary": "OCR candidate text is intentionally different.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": ["TXT_001"],
                                    "bbox": [20, 18, 50, 16],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "text": "Decoder",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80" viewBox="0 0 120 80"><rect x="0" y="0" width="120" height="80" fill="white"/><text x="20" y="32" font-size="13">Decoder</text></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            mismatches = quality["ocr_text_review"]["text_mismatches"]
            self.assertEqual(mismatches[0]["text_id"], "TXT_001")
            self.assertEqual(mismatches[0]["ocr_text"], "Encoder")
            self.assertEqual(mismatches[0]["element_text"], "Decoder")
            summary = quality_summary_for(out_dir)
            self.assertIn("ocr_text_review", summary)
            self.assertIn("text_mismatches", summary)

    def test_apply_response_suppresses_icon_internal_and_tiny_numeric_ocr_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (160, 100), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_ocr_text_spans(
                out_dir,
                [
                    self.ocr_span("TXT_001", "AI", [30, 20, 20, 12], role_hint="inside_icon_or_logo", suppress=True),
                    self.ocr_span("TXT_002", "12", [4, 4, 9, 8], role_hint="tiny_numeric_candidate", suppress=True),
                    self.ocr_span("TXT_003", "Title", [70, 20, 40, 14]),
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 160, "height": 100},
                            "strategy_summary": "Only external title is left for review.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": [],
                                    "bbox": [10, 70, 40, 14],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "text": "Other",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100" viewBox="0 0 160 100"><rect x="0" y="0" width="160" height="100" fill="white"/><text x="10" y="82" font-size="12">Other</text></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            unreferenced = quality["ocr_text_review"]["unreferenced_text_candidates"]
            self.assertEqual([row["text_id"] for row in unreferenced], ["TXT_003"])

    def test_apply_response_reports_icon_boundary_ocr_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (160, 100), "white").save(image_path)
            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image_path), "--out-dir", str(out_dir)], check=True)
            self.write_empty_sam3_icon_crops(out_dir)
            self.write_ocr_text_spans(
                out_dir,
                [
                    self.ocr_span(
                        "TXT_001",
                        "Label",
                        [30, 20, 45, 14],
                        role_hint="icon_boundary_text_conflict",
                    )
                ],
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 160, "height": 100},
                            "strategy_summary": "Boundary OCR conflict should be visible in quality summary.",
                            "elements": [
                                {
                                    "box_id": "I001",
                                    "source_candidate_ids": [],
                                    "bbox": [28, 18, 50, 20],
                                    "kind": "icon",
                                    "asset_strategy": "crop",
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100" viewBox="0 0 160 100"><rect x="0" y="0" width="160" height="100" fill="white"/><image href="assets/I001.png" x="28" y="18" width="50" height="20"/></svg>',
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            conflicts = quality["ocr_text_review"]["icon_boundary_conflicts"]
            self.assertEqual(conflicts[0]["text_id"], "TXT_001")
            self.assertEqual(conflicts[0]["text"], "Label")
            summary = quality_summary_for(out_dir)
            self.assertIn("icon_boundary_text_conflict", summary)

    def test_package_run_preserves_report_dependencies_without_duplicate_renamed_copies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "run"
            delivery_dir = root / "delivery"

            subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "--image",
                    str(SAMPLE),
                    "--out-dir",
                    str(out_dir),
                ],
                check=True,
            )
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 2752, "height": 1536},
                            "strategy_summary": "Simple editable package smoke response.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 2752, 160],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "medium",
                                    "reason": "Title is editable text.",
                                    "evidence": ["Visible title at top."],
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="2752" height="1536" viewBox="0 0 2752 1536"><rect x="0" y="0" width="2752" height="1536" fill="white"/><text x="1376" y="90" text-anchor="middle" font-size="56">Transformer Technical Route Map</text></svg>',
                        "notes": ["package smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )
            self.assertFalse((out_dir / "output.pptx").exists())
            self.assertFalse((out_dir / "output.trace.json").exists())
            subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "package-run",
                    "--run-dir",
                    str(out_dir),
                    "--out-dir",
                    str(delivery_dir),
                    "--basename",
                    "docs2kg_rebuild",
                ],
                check=True,
            )
            self.assertFalse((out_dir / "output.pptx").exists())
            self.assertFalse((out_dir / "output.trace.json").exists())
            self.assertFalse((out_dir / "element_overlay.png").exists())
            self.assertFalse((out_dir / "rendered.png").exists())
            self.assertFalse((out_dir / "diff.png").exists())

            for required in [
                "report.html",
                "output.pptx",
                "output.figma.svg",
                "report/input_asset.png",
                "report/element_overlay.png",
                "report/rendered.png",
                "report/diff.png",
                "report/report_details.txt",
            ]:
                self.assertTrue((delivery_dir / required).exists(), required)
            for work_only in [
                "expert_response.json",
                "element_analysis.json",
                "quality_report.json",
                "quality_summary.txt",
                "generated_assets.json",
                "asset_ai_review.json",
                "crop_repair_report.json",
                "output.trace.json",
                "output.svg",
                "run.json",
                "delivery_manifest.json",
                "assets",
                "figma",
            ]:
                self.assertFalse((delivery_dir / work_only).exists(), work_only)
            self.assertFalse((delivery_dir / "docs2kg_rebuild.svg").exists())
            self.assertFalse((delivery_dir / "docs2kg_rebuild.pptx").exists())
            self.assert_openable_pptx_without_repair_prone_minimal_package(delivery_dir / "output.pptx")
            self.assert_pptx_has_no_raster_media(delivery_dir / "output.pptx")

            html = (delivery_dir / "report.html").read_text(encoding="utf-8")
            refs = re.findall(r'(?:src|data|href)="([^"]+)"', html)
            for ref in refs:
                if ref.startswith(("http://", "https://", "data:", "file://", "#")):
                    continue
                self.assertTrue((delivery_dir / ref).exists(), ref)

            self.assertFalse((delivery_dir / "delivery_manifest.json").exists())
            self.assertFalse((delivery_dir / "run.json").exists())

    def test_package_run_removes_stale_work_only_delivery_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "run"
            delivery_dir = root / "delivery"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(SAMPLE), "--out-dir", str(out_dir)], check=True)
            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 2752, "height": 1536},
                            "strategy_summary": "Package stale cleanup smoke response.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 2752, 160],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "medium",
                                    "reason": "Title is editable text.",
                                    "evidence": ["Visible title at top."],
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="2752" height="1536" viewBox="0 0 2752 1536"><rect x="0" y="0" width="2752" height="1536" fill="white"/><text x="1376" y="90" text-anchor="middle" font-size="56">Transformer Technical Route Map</text></svg>',
                        "notes": ["package stale cleanup smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )
            delivery_dir.mkdir()
            for stale in [
                "expert_response.json",
                "element_analysis.json",
                "quality_report.json",
                "output.trace.json",
                "output.svg",
                "run.json",
                "delivery_manifest.json",
            ]:
                (delivery_dir / stale).write_text("stale\n", encoding="utf-8")
            (delivery_dir / "assets").mkdir()
            (delivery_dir / "assets" / "stale.png").write_text("stale\n", encoding="utf-8")
            (delivery_dir / "figma").mkdir()
            (delivery_dir / "figma" / "output.figma.svg").write_text("stale\n", encoding="utf-8")

            subprocess.run(
                [sys.executable, str(RUNNER), "package-run", "--run-dir", str(out_dir), "--out-dir", str(delivery_dir)],
                check=True,
            )

            for stale in [
                "expert_response.json",
                "element_analysis.json",
                "quality_report.json",
                "output.trace.json",
                "output.svg",
                "run.json",
                "delivery_manifest.json",
                "assets",
                "figma",
            ]:
                self.assertFalse((delivery_dir / stale).exists(), stale)

    def write_asset_review_decisions_for_current_candidates(self, out_dir: Path) -> None:
        quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
        rows = [row for row in quality.get("asset_integrity_review", [])[:10] if isinstance(row, dict)]
        decisions = out_dir / "asset_ai_decisions.json"
        decisions.write_text(
            json.dumps(
                {
                    "source": "unit_test_vlm",
                    "decisions": [
                        {
                            "box_id": row["box_id"],
                            "verdict": "acceptable_crop",
                            "action_required": False,
                            "proposed_fix": "none",
                            "result": "accepted_no_change",
                            "reason": "Unit test accepted this top-10 crop after edge review.",
                        }
                        for row in rows
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        subprocess.run(
            [
                sys.executable,
                str(RUNNER),
                "asset-ai-review",
                "--run-dir",
                str(out_dir),
                "--decisions",
                str(decisions),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

    def test_package_run_writes_figma_delivery_payload_without_mutating_canonical_svg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (120, 100), "white")
            for x in range(30, 50):
                for y in range(20, 40):
                    canvas.putpixel((x, y), (220, 30, 40))
            canvas.save(image)

            out_dir = root / "run"
            delivery_dir = root / "delivery"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            canonical_svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100" viewBox="0 0 120 100">'
                '<rect x="0" y="0" width="120" height="100" fill="white"/>'
                '<image href="assets/IMG001.png" x="30" y="20" width="20" height="20"/>'
                '<text x="60" y="70" text-anchor="middle" font-size="12">Editable label</text>'
                "</svg>"
            )
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 100},
                            "strategy_summary": "Figma package smoke response.",
                            "elements": [
                                {
                                    "box_id": "IMG001",
                                    "source_candidate_ids": [],
                                    "bbox": [30, 20, 20, 20],
                                    "kind": "image",
                                    "asset_strategy": "crop",
                                    "confidence": "high",
                                    "reason": "Dense raster patch.",
                                    "evidence": ["Red square."],
                                },
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": [],
                                    "bbox": [20, 58, 80, 18],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "high",
                                    "reason": "Editable label.",
                                    "evidence": ["Bottom label."],
                                },
                            ],
                        },
                        "svg": canonical_svg,
                        "notes": ["figma package smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )
            self.write_asset_review_decisions_for_current_candidates(out_dir)

            subprocess.run(
                [sys.executable, str(RUNNER), "package-run", "--run-dir", str(out_dir), "--out-dir", str(delivery_dir)],
                check=True,
            )

            self.assertEqual((out_dir / "output.svg").read_text(encoding="utf-8").strip(), canonical_svg)
            self.assertFalse((delivery_dir / "output.svg").exists())
            self.assertFalse((delivery_dir / "assets").exists())
            self.assertFalse((delivery_dir / "run.json").exists())
            self.assertFalse((delivery_dir / "delivery_manifest.json").exists())
            self.assertFalse((out_dir / "output.pptx").exists())
            self.assertFalse((out_dir / "output.trace.json").exists())
            self.assertFalse((out_dir / "figma").exists())

            figma_svg_path = delivery_dir / "output.figma.svg"
            self.assertTrue(figma_svg_path.exists())
            figma_svg = figma_svg_path.read_text(encoding="utf-8").strip()
            self.assertIn("data:image/png;base64,", figma_svg)
            self.assertNotIn('href="assets/IMG001.png"', figma_svg)

    def test_apply_response_materializes_crop_assets_before_svg_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (120, 100), "white")
            for x in range(20, 40):
                for y in range(15, 35):
                    canvas.putpixel((x, y), (220, 20, 30))
            for x in range(50, 70):
                for y in range(10, 30):
                    canvas.putpixel((x, y), (20, 80, 220))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 100},
                            "strategy_summary": "One crop and one foreground crop.",
                            "elements": [
                                {
                                    "box_id": "IMG001",
                                    "source_candidate_ids": [],
                                    "bbox": [50, 10, 20, 20],
                                    "kind": "image",
                                    "asset_strategy": "crop",
                                    "confidence": "high",
                                    "reason": "Dense raster patch.",
                                    "evidence": ["Blue patch."],
                                },
                                {
                                    "box_id": "I001",
                                    "source_candidate_ids": [],
                                    "bbox": [20, 15, 20, 20],
                                    "kind": "icon",
                                    "asset_strategy": "crop_nobg",
                                    "crop_policy": {"padding": 2, "remove_background": True},
                                    "confidence": "high",
                                    "reason": "Foreground object should sit on SVG background.",
                                    "evidence": ["Red object on white background."],
                                },
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100" viewBox="0 0 120 100">'
                            '<rect x="0" y="0" width="120" height="100" fill="white"/>'
                            '<image href="assets/IMG001.png" x="50" y="10" width="20" height="20"/>'
                            '<image href="assets/I001.png" x="18" y="13" width="24" height="24"/>'
                            "</svg>"
                        ),
                        "notes": ["crop asset smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            crop = out_dir / "assets" / "IMG001.png"
            crop_nobg = out_dir / "assets" / "I001.png"
            self.assertTrue(crop.exists())
            self.assertTrue(crop_nobg.exists())
            with Image.open(crop) as crop_image:
                self.assertEqual(crop_image.size, (20, 20))
            with Image.open(crop_nobg) as nobg:
                self.assertEqual(nobg.mode, "RGBA")
                self.assertEqual(nobg.size, (24, 24))

            generated = json.loads((out_dir / "generated_assets.json").read_text(encoding="utf-8"))
            self.assertEqual(generated["assets"]["IMG001"]["path"], "assets/IMG001.png")
            self.assertEqual(generated["assets"]["I001"]["path"], "assets/I001.png")
            status = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))["status"]
            self.assertIn("generated_assets", status["outputs"])

    def test_apply_response_uses_copied_input_asset_after_original_is_removed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (120, 100), "white")
            for x in range(25, 45):
                for y in range(20, 40):
                    canvas.putpixel((x, y), (30, 120, 210))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)
            image.unlink()

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 100},
                            "strategy_summary": "Crop must be materialized from the copied run asset.",
                            "elements": [
                                {
                                    "box_id": "IMG001",
                                    "source_candidate_ids": [],
                                    "bbox": [25, 20, 20, 20],
                                    "kind": "image",
                                    "asset_strategy": "crop",
                                    "confidence": "high",
                                    "reason": "Dense raster patch.",
                                    "evidence": ["Blue square."],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100" viewBox="0 0 120 100">'
                            '<rect x="0" y="0" width="120" height="100" fill="white"/>'
                            '<image href="assets/IMG001.png" x="25" y="20" width="20" height="20"/>'
                            "</svg>"
                        ),
                        "notes": ["source asset fallback smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            self.assertTrue((out_dir / "assets" / "IMG001.png").exists())
            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            self.assertEqual(quality["pixel_diff"]["status"], "ok")

    def test_quality_report_flags_unassigned_high_diff_regions_for_missing_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (120, 100), "white")
            for x in range(18, 62):
                for y in range(20, 31):
                    canvas.putpixel((x, y), (0, 0, 0))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 100},
                            "strategy_summary": "A text-like source region was accidentally omitted.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": [],
                                    "bbox": [80, 70, 20, 14],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "medium",
                                    "reason": "Placeholder editable text.",
                                    "evidence": ["Small bottom label."],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100" viewBox="0 0 120 100">'
                            '<rect x="0" y="0" width="120" height="100" fill="white"/>'
                            "</svg>"
                        ),
                        "notes": ["missing content smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            self.assertTrue(quality["diff_regions"])
            unassigned = quality["unassigned_diff_regions"]
            self.assertTrue(unassigned)
            self.assertIn("missing_text_or_unmodeled_element", unassigned[0]["suggestion"])
            self.assertFalse((out_dir / "report.html").exists())
            self.assertFalse((out_dir / "report_details.txt").exists())
            self.assertFalse((out_dir / "quality_summary.txt").exists())
            self.assertNotIn("review_tiles", quality)

    def test_quality_report_flags_high_diff_inside_broad_zone_as_declared_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (140, 100), "white")
            for x in range(45, 95):
                for y in range(36, 54):
                    canvas.putpixel((x, y), (0, 0, 0))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 140, "height": 100},
                            "strategy_summary": "Only a broad zone was declared, hiding missing internal content.",
                            "elements": [
                                {
                                    "box_id": "Z001",
                                    "source_candidate_ids": [],
                                    "bbox": [20, 20, 100, 60],
                                    "kind": "zone",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "medium",
                                    "reason": "Broad zone container.",
                                    "evidence": ["Large panel."],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="100" viewBox="0 0 140 100">'
                            '<rect x="0" y="0" width="140" height="100" fill="white"/>'
                            '<rect x="20" y="20" width="100" height="60" fill="white" stroke="black"/>'
                            "</svg>"
                        ),
                        "notes": ["broad zone review smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            declared = quality["declared_region_review"]
            self.assertTrue(declared)
            self.assertEqual(declared[0]["coverage_status"], "weakly_covered")
            self.assertIn("declared_region_review", declared[0]["suggestion"])
            self.assertNotIn("review_tiles", quality)
            summary = quality_summary_for(out_dir)
            self.assertIn("declared_region_review", summary)
            self.assertNotIn("review_tiles", summary)
            self.assertFalse((out_dir / "report.html").exists())

    def test_apply_response_removes_legacy_region_review_tiles_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (120, 100), "white").save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)
            legacy = out_dir / "review_tiles"
            legacy.mkdir()
            (legacy / "review_01.png").write_bytes(b"legacy")

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 100},
                            "strategy_summary": "Legacy review tile cleanup smoke response.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": [],
                                    "bbox": [10, 10, 40, 20],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "medium",
                                    "reason": "Minimal text element.",
                                    "evidence": ["Synthetic cleanup test."],
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100" viewBox="0 0 120 100"><rect x="0" y="0" width="120" height="100" fill="white"/></svg>',
                        "notes": ["cleanup smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            self.assertFalse(legacy.exists())

    def test_quality_report_does_not_let_large_text_component_hide_high_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (180, 120), "white")
            for x in range(50, 130):
                for y in range(45, 65):
                    canvas.putpixel((x, y), (0, 0, 0))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 180, "height": 120},
                            "strategy_summary": "All labels were incorrectly grouped into one large text bbox.",
                            "elements": [
                                {
                                    "box_id": "TALL",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 180, 120],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "medium",
                                    "reason": "Over-broad text declaration.",
                                    "evidence": ["Text-like content across the image."],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="180" height="120" viewBox="0 0 180 120">'
                            '<rect x="0" y="0" width="180" height="120" fill="white"/>'
                            "</svg>"
                        ),
                        "notes": ["large text coverage smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            declared = quality["declared_region_review"]
            self.assertTrue(declared)
            self.assertEqual(declared[0]["coverage_status"], "weakly_covered")
            self.assertIn("declared_region_review", declared[0]["suggestion"])
            warnings = quality["granularity_warnings"]
            self.assertTrue(any(row["box_id"] == "TALL" for row in warnings))
            summary = quality_summary_for(out_dir)
            self.assertIn("granularity_warnings", summary)

    def test_quality_report_flags_suspicious_crop_nobg_boundary_integrity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (120, 100), "white")
            for x in range(39, 64):
                for y in range(43, 58):
                    canvas.putpixel((x, y), (210, 40, 40))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 100},
                            "strategy_summary": "The foreground icon crop is too narrow.",
                            "elements": [
                                {
                                    "box_id": "I001",
                                    "source_candidate_ids": [],
                                    "bbox": [43, 43, 15, 15],
                                    "kind": "icon",
                                    "asset_strategy": "crop_nobg",
                                    "confidence": "medium",
                                    "reason": "Foreground icon is clipped by the bbox.",
                                    "evidence": ["Red square foreground continues outside the crop."],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100" viewBox="0 0 120 100">'
                            '<rect x="0" y="0" width="120" height="100" fill="white"/>'
                            '<image href="assets/I001.png" x="43" y="43" width="15" height="15"/>'
                            "</svg>"
                        ),
                        "notes": ["asset integrity smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            asset_review = quality["asset_integrity_review"]
            self.assertTrue(asset_review)
            self.assertEqual(asset_review[0]["box_id"], "I001")
            self.assertIn("crop_nobg boundary issue", asset_review[0]["suggestion"])
            self.assertIn("Background/alpha edge differences alone are not actionable", asset_review[0]["suggestion"])
            self.assertTrue((out_dir / asset_review[0]["review_tile"]).exists())
            summary = quality_summary_for(out_dir)
            self.assertIn("asset_integrity_review", summary)

    def test_apply_response_rejects_simplified_icon_line_art(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (120, 100), "white").save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 100},
                            "strategy_summary": "Small icons are simplified as editable geometry.",
                            "elements": [
                                {
                                    "box_id": "I001",
                                    "source_candidate_ids": [],
                                    "bbox": [20, 20, 30, 30],
                                    "kind": "icon",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "medium",
                                    "reason": "Kept small icons as simplified editable geometry.",
                                    "evidence": ["Complex source icon."],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100" viewBox="0 0 120 100">'
                            '<rect x="0" y="0" width="120" height="100" fill="white"/>'
                            '<circle cx="35" cy="35" r="12" fill="none" stroke="black"/>'
                            "</svg>"
                        ),
                        "notes": ["Kept small icons as simplified editable geometry."],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            result = subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("crop_nobg", result.stderr + result.stdout)

    def test_apply_response_repairs_diff_detected_crop_nobg_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (140, 100), "white")
            for x in range(20, 62):
                for y in range(30, 65):
                    if ((x - 42) / 22) ** 2 + ((y - 47) / 17) ** 2 <= 1:
                        canvas.putpixel((x, y), (210, 40, 45))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 140, "height": 100},
                            "strategy_summary": "Foreground crop is accidentally clipped on the left.",
                            "elements": [
                                {
                                    "box_id": "OBJ001",
                                    "source_candidate_ids": [],
                                    "bbox": [32, 30, 30, 35],
                                    "kind": "glyph",
                                    "asset_strategy": "crop_nobg",
                                    "confidence": "medium",
                                    "reason": "Complex foreground object.",
                                    "evidence": ["Red oval object."],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="100" viewBox="0 0 140 100">'
                            '<rect x="0" y="0" width="140" height="100" fill="white"/>'
                            '<image href="assets/OBJ001.png" x="32" y="30" width="30" height="35"/>'
                            "</svg>"
                        ),
                        "notes": ["truncated crop smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            repair = json.loads((out_dir / "crop_repair_report.json").read_text(encoding="utf-8"))
            applied = {row["box_id"]: row for row in repair["applied"]}
            self.assertIn("OBJ001", applied)
            self.assertLess(applied["OBJ001"]["bbox"][0], 32)

            svg_text = (out_dir / "output.svg").read_text(encoding="utf-8")
            repaired_x = applied["OBJ001"]["bbox"][0]
            self.assertIn(f'x="{repaired_x}"', svg_text)
            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            self.assertEqual(analysis["elements"][0]["bbox"][0], repaired_x)
            generated = json.loads((out_dir / "generated_assets.json").read_text(encoding="utf-8"))
            self.assertEqual(generated["assets"]["OBJ001"]["bbox"][0], repaired_x)
            self.assertTrue((out_dir / "assets" / "OBJ001.png").exists())

    def test_apply_response_does_not_auto_repair_locked_sam3_icon_bbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (140, 100), "white")
            for x in range(20, 62):
                for y in range(30, 65):
                    if ((x - 42) / 22) ** 2 + ((y - 47) / 17) ** 2 <= 1:
                        canvas.putpixel((x, y), (210, 40, 45))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)
            sam3_dir = out_dir / "sam3"
            sam3_dir.mkdir()
            (sam3_dir / "sam_icon_crops.json").write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.sam3_icon_crops.v1",
                        "elements": [
                            {
                                "box_id": "SAM_ICON_001",
                                "kind": "icon",
                                "bbox": [32, 30, 30, 35],
                                "asset_strategy": "crop_nobg",
                                "source": "sam3",
                                "sam3_region_id": "icon_001",
                                "score": 0.92,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 140, "height": 100},
                            "strategy_summary": "SAM3 icon remains source of truth.",
                            "elements": [],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="100" viewBox="0 0 140 100">'
                            '<rect x="0" y="0" width="140" height="100" fill="white"/>'
                            '<image href="assets/SAM_ICON_001.png" x="32" y="30" width="30" height="35"/>'
                            "</svg>"
                        ),
                        "notes": ["SAM3 bbox should not be auto repaired."],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            repair = json.loads((out_dir / "crop_repair_report.json").read_text(encoding="utf-8"))
            self.assertNotIn("SAM_ICON_001", {row["box_id"] for row in repair["applied"]})
            self.assertIn("SAM_ICON_001", {row["box_id"] for row in repair["skipped"]})
            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            sam_icon = next(element for element in analysis["elements"] if element["box_id"] == "SAM_ICON_001")
            self.assertEqual(sam_icon["bbox"], [32, 30, 30, 35])

    def test_apply_response_repairs_structural_crop_nobg_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            canvas = Image.new("RGB", (120, 100), "white")
            for x in range(20, 83):
                for y in (20, 82):
                    canvas.putpixel((x, y), (0, 0, 0))
            for y in range(20, 83):
                for x in (20, 82):
                    canvas.putpixel((x, y), (0, 0, 0))
            for x in range(32, 55):
                for y in range(36, 39):
                    canvas.putpixel((x, y), (130, 130, 130))
            for x in range(32, 68):
                for y in range(50, 53):
                    canvas.putpixel((x, y), (130, 130, 130))
            canvas.save(image)

            out_dir = root / "run"
            subprocess.run([sys.executable, str(RUNNER), "--image", str(image), "--out-dir", str(out_dir)], check=True)

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 120, "height": 100},
                            "strategy_summary": "Document icon bbox is clipped on right and bottom.",
                            "elements": [
                                {
                                    "box_id": "DOC001",
                                    "source_candidate_ids": [],
                                    "bbox": [20, 20, 55, 55],
                                    "kind": "icon",
                                    "asset_strategy": "crop_nobg",
                                    "confidence": "medium",
                                    "reason": "Document icon foreground.",
                                    "evidence": ["Document icon."],
                                }
                            ],
                        },
                        "svg": (
                            '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="100" viewBox="0 0 120 100">'
                            '<rect x="0" y="0" width="120" height="100" fill="white"/>'
                            '<image href="assets/DOC001.png" x="20" y="20" width="55" height="55"/>'
                            "</svg>"
                        ),
                        "notes": ["structural crop repair smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [sys.executable, str(RUNNER), "apply-response", "--run-dir", str(out_dir), "--response", str(response)],
                check=True,
            )

            repair = json.loads((out_dir / "crop_repair_report.json").read_text(encoding="utf-8"))
            applied = {row["box_id"]: row for row in repair["applied"]}
            self.assertIn("DOC001", applied)
            self.assertEqual(applied["DOC001"]["repair_type"], "clipped_foreground")
            self.assertGreater(applied["DOC001"]["bbox"][2], 55)
            self.assertGreater(applied["DOC001"]["bbox"][3], 55)
            self.assertEqual(applied["DOC001"]["structural"]["repair_type"], "clipped_foreground")

    def test_expert_response_bundle_replaces_fallback_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "run"

            subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "--image",
                    str(SAMPLE),
                    "--out-dir",
                    str(out_dir),
                ],
                check=True,
            )

            response = out_dir / "expert_response.json"
            response.write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.expert_response.v1",
                        "element_analysis": {
                            "schema": "happyfigure.edit.element_analysis.v1",
                            "source": "skill_expert_model",
                            "canvas": {"width": 2752, "height": 1536},
                            "strategy_summary": "Simple editable smoke response.",
                            "elements": [
                                {
                                    "box_id": "T001",
                                    "source_candidate_ids": [],
                                    "bbox": [0, 0, 2752, 160],
                                    "kind": "text",
                                    "asset_strategy": "svg_self_draw",
                                    "confidence": "medium",
                                    "reason": "Title is editable text.",
                                    "evidence": ["Visible title at top."],
                                }
                            ],
                        },
                        "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="2752" height="1536" viewBox="0 0 2752 1536"><rect x="0" y="0" width="2752" height="1536" fill="white"/><text x="1376" y="90" text-anchor="middle" font-size="56">Transformer Technical Route Map</text></svg>',
                        "notes": ["smoke"],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            self.write_empty_sam3_icon_crops(out_dir)
            subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "apply-response",
                    "--run-dir",
                    str(out_dir),
                    "--response",
                    str(response),
                ],
                check=True,
            )

            analysis = json.loads((out_dir / "element_analysis.json").read_text(encoding="utf-8"))
            self.assertEqual(analysis["source"], "skill_expert_model")
            self.assertEqual(analysis["elements"][0]["box_id"], "T001")

            svg_text = (out_dir / "output.svg").read_text(encoding="utf-8")
            self.assertIn("Transformer Technical Route Map", svg_text)
            self.assertNotIn("attention__nano-banana-pro.png", svg_text)

            status = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))["status"]
            self.assertEqual(status["mode"], "expert_applied")
            self.assertEqual(status["expert_response"], "expert_response.json")
            self.assertIn("quality_report", status["outputs"])
            self.assertNotIn("pptx", status["outputs"])
            self.assertNotIn("pptx_trace", status["outputs"])
            self.assertFalse((out_dir / "output.pptx").exists())
            self.assertFalse((out_dir / "output.trace.json").exists())
            self.assertFalse((out_dir / "report.html").exists())
            quality = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
            self.assertEqual(quality["schema"], "happyfigure.edit.quality_report.v1")
            self.assertEqual(quality["component_count"], 1)
            self.assertEqual(quality["pixel_diff"]["status"], "ok")
            self.assertTrue((out_dir / quality["pixel_diff"]["rendered_png"]).exists())
            self.assertTrue((out_dir / quality["pixel_diff"]["diff_png"]).exists())

            delivery_dir = Path(tmp) / "delivery"
            self.write_asset_review_decisions_for_current_candidates(out_dir)
            subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "package-run",
                    "--run-dir",
                    str(out_dir),
                    "--out-dir",
                    str(delivery_dir),
                ],
                check=True,
            )
            with zipfile.ZipFile(delivery_dir / "output.pptx") as archive:
                names = archive.namelist()
                slide = archive.read("ppt/slides/slide1.xml").decode("utf-8")
            self.assertFalse(any(name.startswith("ppt/media/") for name in names), names)
            self.assertGreaterEqual(slide.count("<p:sp>"), 1)
            self.assertIn("Transformer Technical Route Map", slide)
            self.assertIn('prst="rect"', slide)
            self.assert_openable_pptx_without_repair_prone_minimal_package(delivery_dir / "output.pptx")

    def test_normalize_svg_for_figma_strips_ns0_prefix(self) -> None:
        probe = (
            "import sys\n"
            "sys.path.insert(0, r'" + str(RUNNER.parent) + "')\n"
            "import runpy\n"
            "ns = runpy.run_path(r'" + str(RUNNER) + "', run_name='rem_probe')\n"
            "normalize = ns['normalize_svg_for_figma']\n"
            "prefixed = ('<ns0:svg xmlns:ns0=\"http://www.w3.org/2000/svg\" width=\"10\" height=\"10\" viewBox=\"0 0 10 10\">'\n"
            "            '<ns0:rect x=\"0\" y=\"0\" width=\"10\" height=\"10\" fill=\"#fff\" />'\n"
            "            '<ns0:text x=\"5\" y=\"5\">Hi</ns0:text>'\n"
            "            '</ns0:svg>')\n"
            "normalized = normalize(prefixed)\n"
            "assert 'ns0:' not in normalized, normalized\n"
            "assert normalized.startswith('<svg xmlns=\"http://www.w3.org/2000/svg\"'), normalized\n"
            "assert '<rect ' in normalized and '<text ' in normalized and '</svg>' in normalized, normalized\n"
            "clean = '<svg xmlns=\"http://www.w3.org/2000/svg\"><rect/></svg>'\n"
            "assert normalize(clean) == clean\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout.strip(), "ok")

    def test_asset_ai_review_splits_top10_candidates_into_action_and_accepted(self) -> None:
        probe = (
            "import sys\n"
            "sys.path.insert(0, r'" + str(RUNNER.parent) + "')\n"
            "import runpy\n"
            "ns = runpy.run_path(r'" + str(RUNNER) + "', run_name='asset_ai_probe')\n"
            "split = ns['apply_asset_ai_review_rows']\n"
            "rows = [\n"
            "    {'box_id': f'I{i:03d}', 'review_tile': f'asset_review_tiles/asset_{i:02d}_I{i:03d}.png'}\n"
            "    for i in range(1, 14)\n"
            "]\n"
            "review = {\n"
            "    'schema': 'happyfigure.edit.asset_ai_review.v1',\n"
            "    'decisions': [\n"
            "        {'box_id': 'I003', 'verdict': 'over_includes_text', 'action_required': True, 'proposed_fix': 'shrink bottom by 8px', 'result': 'pending'},\n"
            "        {'box_id': 'I006', 'verdict': 'actual_clipped', 'action_required': True, 'proposed_fix': 'expand bottom by 6px', 'result': 'pending'},\n"
            "        {'box_id': 'I008', 'verdict': 'over_includes_text', 'action_required': True, 'proposed_fix': 'shrink bottom by 6px', 'result': 'pending'},\n"
            "        {'box_id': 'I010', 'verdict': 'acceptable_neighbor_diff', 'action_required': False, 'proposed_fix': 'none', 'result': 'accepted'},\n"
            "        {'box_id': 'I011', 'verdict': 'ignored_outside_top10', 'action_required': True, 'proposed_fix': 'would be ignored', 'result': 'ignored'},\n"
            "    ],\n"
            "}\n"
            "result = split(rows, review, limit=10)\n"
            "assert [row['box_id'] for row in result['asset_action_required']] == ['I003', 'I006', 'I008'], result\n"
            "accepted = [row['box_id'] for row in result['asset_accepted']]\n"
            "assert 'I010' in accepted, accepted\n"
            "assert 'I011' not in [row['box_id'] for row in result['asset_action_required']], result\n"
            "assert 'I011' not in accepted, accepted\n"
            "assert result['asset_ai_review_summary']['reviewed_candidate_count'] == 10, result\n"
            "assert result['asset_ai_review_summary']['ignored_candidate_count'] == 3, result\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout.strip(), "ok")

    def test_asset_ai_review_command_writes_top10_review_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            tile_dir = run_dir / "asset_review_tiles"
            tile_dir.mkdir(parents=True)
            rows = []
            for index in range(1, 14):
                tile = tile_dir / f"asset_{index:02d}_I{index:03d}.png"
                Image.new("RGB", (12, 12), "white").save(tile)
                rows.append(
                    {
                        "box_id": f"I{index:03d}",
                        "bbox": [index, index, 8, 8],
                        "risk_level": "medium",
                        "risk_sides": ["bottom"],
                        "suggestion": "test candidate",
                        "review_tile": f"asset_review_tiles/{tile.name}",
                    }
                )
            (run_dir / "quality_report.json").write_text(
                json.dumps({"asset_integrity_review": rows}, ensure_ascii=False),
                encoding="utf-8",
            )
            decisions = run_dir / "asset_ai_decisions.json"
            decisions.write_text(
                json.dumps(
                    {
                        "source": "codex_gpt_vlm",
                        "decisions": [
                            {
                                "box_id": f"I{index:03d}",
                                "verdict": "actual_clipped" if index == 6 else "acceptable_neighbor_diff",
                                "action_required": index == 6,
                                "proposed_fix": "expand bottom by 6px" if index == 6 else "none",
                                "result": "pending" if index == 6 else "accepted_no_change",
                                "reason": "visual top-10 review",
                            }
                            for index in range(1, 11)
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "asset-ai-review",
                    "--run-dir",
                    str(run_dir),
                    "--decisions",
                    str(decisions),
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            payload = json.loads((run_dir / "asset_ai_review.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], "happyfigure.edit.asset_ai_review.v1")
            self.assertEqual(payload["candidate_limit"], 10)
            self.assertEqual(payload["reviewed_candidate_count"], 10)
            self.assertEqual(payload["ignored_candidate_count"], 3)
            self.assertEqual(len(payload["decisions"]), 10)
            self.assertEqual(payload["decisions"][5]["box_id"], "I006")
            self.assertEqual(payload["decisions"][5]["review_tile"], "asset_review_tiles/asset_06_I006.png")
            self.assertNotIn("I013", {decision["box_id"] for decision in payload["decisions"]})

    def test_asset_ai_review_prepare_writes_top10_batch_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            tile_dir = run_dir / "asset_review_tiles"
            tile_dir.mkdir(parents=True)
            rows = []
            for index in range(1, 13):
                tile = tile_dir / f"asset_{index:02d}_I{index:03d}.png"
                Image.new("RGB", (48, 36), "white").save(tile)
                rows.append(
                    {
                        "box_id": f"I{index:03d}",
                        "bbox": [index, index, 8, 8],
                        "risk_level": "medium",
                        "risk_sides": ["bottom"],
                        "suggestion": "test candidate",
                        "review_tile": f"asset_review_tiles/{tile.name}",
                    }
                )
            (run_dir / "quality_report.json").write_text(
                json.dumps({"asset_integrity_review": rows}, ensure_ascii=False),
                encoding="utf-8",
            )

            result = subprocess.run(
                [
                    sys.executable,
                    str(RUNNER),
                    "asset-ai-review",
                    "--run-dir",
                    str(run_dir),
                    "--prepare",
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            status = json.loads(result.stdout)
            self.assertEqual(status["prepared_candidate_count"], 10)
            self.assertEqual(status["ignored_candidate_count"], 2)
            request = json.loads((run_dir / "asset_ai_review_request.json").read_text(encoding="utf-8"))
            self.assertEqual(request["candidate_limit"], 10)
            self.assertEqual(len(request["candidates"]), 10)
            self.assertEqual(request["candidates"][0]["contact_sheet_label"], "01")
            self.assertEqual(request["candidates"][9]["box_id"], "I010")
            self.assertNotIn("I011", {candidate["box_id"] for candidate in request["candidates"]})
            request_text = json.dumps(request, ensure_ascii=False)
            for required in [
                "edge-by-edge",
                "left, right, top, bottom",
                "document glyph",
                "pictogram",
                "thumbnail",
                "actual_clipped",
                "reason must name the inspected edges",
                "proposed_fix must give a concrete side or direction",
            ]:
                self.assertIn(required, request_text)
            contact = run_dir / "asset_review_top10_contact.png"
            self.assertTrue(contact.exists())
            with Image.open(contact) as image:
                self.assertGreater(image.width, 100)
                self.assertGreater(image.height, 80)

    def test_asset_ai_contact_sheet_label_excludes_bbox_metadata(self) -> None:
        probe = (
            "import sys\n"
            "sys.path.insert(0, r'" + str(RUNNER.parent) + "')\n"
            "import runpy\n"
            "ns = runpy.run_path(r'" + str(RUNNER) + "', run_name='contact_label_probe')\n"
            "label = ns['contact_sheet_label_text']({'contact_sheet_label': '03', 'box_id': 'I006', 'bbox': [1, 2, 3, 4], 'risk_sides': ['bottom']})\n"
            "assert label == '03 I006', label\n"
            "assert 'bbox' not in label and 'bottom' not in label, label\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout.strip(), "ok")

    def test_asset_ai_contact_sheet_uses_visual_only_tile_crop(self) -> None:
        probe = (
            "import sys\n"
            "sys.path.insert(0, r'" + str(RUNNER.parent) + "')\n"
            "import runpy\n"
            "ns = runpy.run_path(r'" + str(RUNNER) + "', run_name='contact_crop_probe')\n"
            "assert ns['contact_sheet_visual_crop_box'](300, 220) == (0, 54, 300, 176)\n"
            "assert ns['contact_sheet_visual_crop_box'](300, 90) == (0, 0, 300, 90)\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout.strip(), "ok")

    def test_asset_integrity_ignores_alpha_edge_without_outside_crop_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            asset_dir = run_dir / "assets"
            asset_dir.mkdir()
            asset = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
            ImageDraw.Draw(asset).rectangle([0, 4, 19, 15], fill=(20, 20, 20, 255))
            asset.save(asset_dir / "I001.png")
            raw_diff = Image.new("RGB", (40, 40), "black")
            probe = (
                "import sys\n"
                "from pathlib import Path\n"
                "from PIL import Image\n"
                "sys.path.insert(0, r'" + str(RUNNER.parent) + "')\n"
                "import runpy\n"
                "ns = runpy.run_path(r'" + str(RUNNER) + "', run_name='asset_threshold_probe')\n"
                "row = ns['asset_integrity_row'](\n"
                "    Path(r'" + str(run_dir) + "'),\n"
                "    Image.open(r'" + str(run_dir / "diff.png") + "'),\n"
                "    {'box_id': 'I001', 'kind': 'icon', 'asset_strategy': 'crop_nobg', 'bbox': [10, 10, 20, 20]},\n"
                ")\n"
                "assert row is None, row\n"
                "print('ok')\n"
            )
            raw_diff.save(run_dir / "diff.png")
            result = subprocess.run(
                [sys.executable, "-c", probe],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.stdout.strip(), "ok")

    def test_asset_integrity_prioritizes_declared_text_inside_asset_bbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            asset_dir = run_dir / "assets"
            asset_dir.mkdir()
            Image.new("RGBA", (30, 30), (0, 0, 0, 0)).save(asset_dir / "I001.png")
            Image.new("RGB", (80, 80), "black").save(run_dir / "diff.png")
            probe = (
                "import sys\n"
                "from pathlib import Path\n"
                "from PIL import Image\n"
                "sys.path.insert(0, r'" + str(RUNNER.parent) + "')\n"
                "import runpy\n"
                "ns = runpy.run_path(r'" + str(RUNNER) + "', run_name='asset_text_probe')\n"
                "points = [{'x': 35.0, 'y': 42.0, 'text': 'Sections'}, {'x': 35.0, 'y': 70.0, 'text': 'Below'}]\n"
                "row = ns['asset_integrity_row'](\n"
                "    Path(r'" + str(run_dir) + "'),\n"
                "    Image.open(r'" + str(run_dir / "diff.png") + "'),\n"
                "    {'box_id': 'I001', 'kind': 'icon', 'asset_strategy': 'crop_nobg', 'bbox': [20, 20, 30, 30]},\n"
                "    text_baselines=points,\n"
                ")\n"
                "assert row is not None, row\n"
                "assert row['priority'] == 4, row\n"
                "assert row['internal_risks'][0]['type'] == 'declared_text_inside_asset_bbox', row\n"
                "assert row['internal_risks'][0]['labels'] == ['Sections'], row\n"
                "print('ok')\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", probe],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.stdout.strip(), "ok")

    def test_svg_text_baseline_points_reads_tspan_positions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svg = Path(tmp) / "output.svg"
            svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg">'
                '<text x="100" y="200"><tspan x="100" dy="0">One</tspan><tspan x="100" dy="30">Two</tspan></text>'
                "</svg>",
                encoding="utf-8",
            )
            probe = (
                "import sys\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, r'" + str(RUNNER.parent) + "')\n"
                "import runpy\n"
                "ns = runpy.run_path(r'" + str(RUNNER) + "', run_name='svg_text_probe')\n"
                "points = ns['svg_text_baseline_points'](Path(r'" + str(svg) + "'))\n"
                "assert points == [{'x': 100.0, 'y': 200.0, 'text': 'One'}, {'x': 100.0, 'y': 230.0, 'text': 'Two'}], points\n"
                "print('ok')\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", probe],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.stdout.strip(), "ok")

    def test_skill_document_preserves_sam3_and_makes_asset_review_optional(self) -> None:
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        for required in [
            "model/requests/*.json` is the authoritative model request package",
            "candidates.json",
            "Text inside icon/logo bboxes",
            "raster `crop` / `crop_nobg` assets",
            "Asset Review only as debugging for non-SAM3 crop assets",
            "hfe asset-review",
            "--prepare",
            "asset_review_top10_contact.png",
            "asset_ai_review.json",
            "The contact sheet should show only the candidate number, `box_id`, and visual comparison panels",
            "`actual_clipped`: the visible asset is cut off",
            "`over_includes_text`: a label or other readable text is inside the asset",
            "`over_includes_neighbor`: a nearby line, arrow, border, icon, or panel fragment is inside the asset",
            "`acceptable_crop`: the asset is visually complete",
            "Use raster `crop` or `crop_nobg` assets for icons",
        ]:
            self.assertIn(required, skill)
        for forbidden in [
            "First review gate: Asset Review top 10",
            "review-ai-review",
            "review_ai_review.json",
            "review_action_required",
            "Region Review Tiles",
            "top five `review_tiles/`",
        ]:
            self.assertNotIn(forbidden, skill)

    def test_readme_is_human_entrypoint_and_skill_is_ai_workflow_contract(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("三分钟开始", readme)
        self.assertIn("docs/showcase/docs2kg-reconstructed.png", readme)
        self.assertIn("docs/showcase/attention-reconstructed.png", readme)
        self.assertIn("[`SKILL.md`](SKILL.md)", readme)
        self.assertIn("Run required SAM3 icon detection", skill)
        self.assertIn("candidates.json", skill)
        self.assertIn("hfe asset-review", skill)
        self.assertNotIn("## 手动 CLI 流程", readme)
        self.assertNotIn("清理已合并的中间 JSON", readme)
        self.assertNotIn("可选:如果当前 `.venv` 已安装 SAM3", readme)
        self.assertNotIn("Asset Review 通过后", readme)
        self.assertNotIn("查看 `rendered.png`、`diff.png`、`quality_report.json`，反复修正", readme)

    def test_prompts_forbid_svg_redraw_of_recognized_small_icons(self) -> None:
        combined = "\n".join(
            [
                (ROOT / "SKILL.md").read_text(encoding="utf-8"),
                (ROOT / "prompts" / "reconstruct_draft.md").read_text(encoding="utf-8"),
            ]
        )
        for required in [
            "Small icons, logos, pictograms, document symbols, UI glyphs, avatars, badges",
            "Use SVG only for broad structure",
            "Do not redraw recognized SAM3 icon candidates as SVG",
            "SAM3",
            "add it as `crop` or `crop_nobg`",
            "do not convert missed icons to `svg_self_draw`",
        ]:
            self.assertIn(required, combined)

    def test_asset_review_tiles_report_uses_plain_language_ai_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            quality_path = Path(tmp) / "quality_report.json"
            quality_path.write_text(
                json.dumps(
                    {
                        "asset_integrity_review": [
                            {
                                "box_id": "I301",
                                "bbox": [1944, 1170, 196, 238],
                                "risk_level": "high",
                                "risk_sides": ["bottom"],
                                "suggestion": "machine candidate text",
                                "review_tile": "asset_review_tiles/asset_02_I301.png",
                                "ai_review": {
                                    "verdict": "over_includes_text",
                                    "action_required": True,
                                    "proposed_fix": "Shrink bottom above the label.",
                                    "result": "pending_expert_response_update",
                                    "reason": "The asset visibly includes the Entity Editing label.",
                                },
                            },
                            {
                                "box_id": "I102",
                                "bbox": [749, 527, 118, 126],
                                "risk_level": "high",
                                "risk_sides": ["bottom"],
                                "suggestion": "machine candidate text",
                                "review_tile": "asset_review_tiles/asset_01_I102.png",
                                "ai_review": {
                                    "verdict": "acceptable_neighbor_diff",
                                    "action_required": False,
                                    "proposed_fix": "none",
                                    "result": "accepted_no_change",
                                    "reason": "The label is outside the visible asset.",
                                },
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            probe = (
                "import sys\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, r'" + str(RUNNER.parent) + "')\n"
                "import runpy\n"
                "ns = runpy.run_path(r'" + str(RUNNER) + "', run_name='plain_report_probe')\n"
                "html = ns['asset_review_tiles_html_text'](Path(r'" + str(quality_path) + "'))\n"
                "assert 'I301 · 需要修改' in html, html\n"
                "assert '判定：文字被包含进 asset' in html, html\n"
                "assert '原因：The asset visibly includes the Entity Editing label.' in html, html\n"
                "assert 'I102 · 已接受' in html, html\n"
                "assert '判定：相邻差异可接受' in html, html\n"
                "print('ok')\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", probe],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.stdout.strip(), "ok")

if __name__ == "__main__":
    unittest.main()
