from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from happy_figure_edit.segmentation import ocr_text


class FakeOcrOutput:
    def __init__(self, boxes, txts, scores) -> None:
        self.boxes = boxes
        self.txts = txts
        self.scores = scores


class FakeOcrEngine:
    def __init__(self, output: FakeOcrOutput) -> None:
        self.output = output
        self.calls: list[float] = []

    def __call__(self, image_array, *, text_score: float):
        self.calls.append(text_score)
        return self.output


def quad(x: int, y: int, w: int, h: int) -> list[list[int]]:
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


class OcrTextTest(unittest.TestCase):
    def test_detect_text_writes_spans_and_filters_low_scores(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (180, 100), "white").save(image_path)
            run_dir = root / "run"
            engine = FakeOcrEngine(
                FakeOcrOutput(
                    boxes=[quad(20, 12, 80, 24), quad(10, 70, 30, 10)],
                    txts=["Transformer", "noise"],
                    scores=[0.94, 0.2],
                )
            )

            text_path, overlay_path, payload = ocr_text.detect_text_spans(
                image_path,
                run_dir,
                text_score=0.5,
                ocr_engine=engine,
            )

            self.assertEqual(engine.calls, [0.5])
            self.assertTrue(text_path.is_file())
            self.assertTrue(overlay_path.is_file())
            self.assertEqual(payload["schema"], "happyfigure.edit.ocr_text_spans.v1")
            self.assertEqual(len(payload["spans"]), 1)
            span = payload["spans"][0]
            self.assertEqual(span["text_id"], "TXT_001")
            self.assertEqual(span["text"], "Transformer")
            self.assertEqual(span["bbox"], [20, 12, 80, 24])
            self.assertEqual(span["polygon"], quad(20, 12, 80, 24))
            self.assertEqual(span["score"], 0.94)
            self.assertGreater(span["estimated_font_size_px"], 0)
            self.assertRegex(span["estimated_color"], r"^#[0-9a-fA-F]{6}$")
            self.assertEqual(span["estimated_weight"], "regular")
            self.assertEqual(span["role_hint"], "primary_text_candidate")
            self.assertFalse(span["suppress_from_label_review"])

    def test_detect_text_reuses_icon_bbox_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (160, 100), "white").save(image_path)
            run_dir = root / "run"
            sam3_dir = run_dir / "sam3"
            sam3_dir.mkdir(parents=True)
            (sam3_dir / "sam_icon_crops.json").write_text(
                json.dumps(
                    {
                        "schema": "happyfigure.edit.sam3_icon_crops.v1",
                        "elements": [
                            {"box_id": "SAM_ICON_001", "bbox": [40, 30, 50, 30], "kind": "icon"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            engine = FakeOcrEngine(FakeOcrOutput([quad(48, 36, 24, 12)], ["AI"], [0.9]))

            _, _, payload = ocr_text.detect_text_spans(image_path, run_dir, ocr_engine=engine)

            span = payload["spans"][0]
            self.assertEqual(span["role_hint"], "inside_icon_or_logo")
            self.assertTrue(span["suppress_from_label_review"])
            self.assertEqual(span["icon_classification"]["placement"], "inside_icon")
            self.assertEqual(span["icon_classification"]["box_id"], "SAM_ICON_001")

    def test_detect_text_marks_tiny_numeric_candidate_as_suppressed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (160, 100), "white").save(image_path)
            engine = FakeOcrEngine(FakeOcrOutput([quad(4, 4, 10, 8)], ["12"], [0.99]))

            _, _, payload = ocr_text.detect_text_spans(image_path, root / "run", ocr_engine=engine)

            span = payload["spans"][0]
            self.assertEqual(span["role_hint"], "tiny_numeric_candidate")
            self.assertTrue(span["suppress_from_label_review"])

    def test_detect_text_can_skip_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "input.png"
            Image.new("RGB", (120, 80), "white").save(image_path)
            engine = FakeOcrEngine(FakeOcrOutput([quad(20, 20, 30, 12)], ["Label"], [0.9]))

            text_path, overlay_path, _ = ocr_text.detect_text_spans(
                image_path,
                root / "run",
                ocr_engine=engine,
                write_overlay=False,
            )

            self.assertTrue(text_path.is_file())
            self.assertIsNone(overlay_path)
            self.assertFalse((root / "run" / "ocr" / "text_overlay.png").exists())


if __name__ == "__main__":
    unittest.main()
