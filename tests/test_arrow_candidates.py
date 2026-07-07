from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


class ArrowCandidateVectorizationTest(unittest.TestCase):
    def test_straight_arrow_mask_vectorizes_to_marker_end_polyline(self) -> None:
        from happy_figure_edit.segmentation import arrows

        mask = Image.new("L", (120, 60), 0)
        draw = ImageDraw.Draw(mask)
        draw.line([(12, 30), (96, 30)], fill=255, width=5)
        draw.polygon([(96, 20), (112, 30), (96, 40)], fill=255)
        image = Image.new("RGB", (120, 60), "white")
        ImageDraw.Draw(image).line([(12, 30), (96, 30)], fill=(40, 40, 40), width=5)

        candidate = arrows.vectorize_arrow_mask(np.array(mask) > 0, image=image, arrow_id="ARR_001")

        self.assertEqual(candidate["vectorization_status"], "ok")
        self.assertGreaterEqual(len(candidate["polyline"]), 2)
        self.assertTrue(candidate["marker_end"])
        self.assertFalse(candidate["marker_start"])
        self.assertEqual(candidate["path_type"], "polyline")

    def test_bent_arrow_mask_keeps_multiple_polyline_points(self) -> None:
        from happy_figure_edit.segmentation import arrows

        mask = Image.new("L", (120, 90), 0)
        draw = ImageDraw.Draw(mask)
        draw.line([(15, 70), (15, 25), (92, 25)], fill=255, width=5)
        draw.polygon([(92, 15), (110, 25), (92, 35)], fill=255)

        candidate = arrows.vectorize_arrow_mask(np.array(mask) > 0, arrow_id="ARR_001")

        self.assertEqual(candidate["vectorization_status"], "ok")
        self.assertGreaterEqual(len(candidate["polyline"]), 3)
        self.assertTrue(candidate["marker_end"])

    def test_small_noise_component_is_removed_before_vectorization(self) -> None:
        from happy_figure_edit.segmentation import arrows

        mask = np.zeros((60, 120), dtype=bool)
        mask[29:32, 10:100] = True
        mask[2:4, 2:4] = True

        cleaned = arrows.clean_arrow_mask(mask, min_component_area=20)

        self.assertFalse(cleaned[2:4, 2:4].any())
        self.assertTrue(cleaned[29:32, 10:100].any())

    def test_clean_arrow_mask_repairs_collinear_vertical_gaps(self) -> None:
        from happy_figure_edit.segmentation import arrows

        mask = np.zeros((120, 80), dtype=bool)
        mask[10:42, 38:42] = True
        mask[56:95, 38:42] = True
        mask[95:101, 38:48] = True

        cleaned = arrows.clean_arrow_mask(mask, min_component_area=8)

        self.assertTrue(cleaned[42:56, 38:42].all())
        self.assertFalse(cleaned[:, :37].any())
        self.assertFalse(cleaned[:, 49:].any())

    def test_unvectorizable_mask_keeps_failed_candidate_record(self) -> None:
        from happy_figure_edit.segmentation import arrows

        mask = np.zeros((40, 40), dtype=bool)
        mask[10:13, 10:13] = True

        candidate = arrows.vectorize_arrow_mask(mask, arrow_id="ARR_001")

        self.assertEqual(candidate["vectorization_status"], "failed")
        self.assertEqual(candidate["polyline"], [])
        self.assertLess(candidate["confidence"], 0.5)


class ArrowCandidateArtifactTest(unittest.TestCase):
    def test_writes_arrow_candidates_and_overlay_from_existing_regions(self) -> None:
        from happy_figure_edit.segmentation import arrows

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "work"
            run_dir.mkdir()
            image_path = root / "input.png"
            Image.new("RGB", (120, 60), "white").save(image_path)
            mask_path = run_dir / "arrows" / "masks" / "ARR_001.png"
            mask_path.parent.mkdir(parents=True)
            mask = Image.new("L", (120, 60), 0)
            draw = ImageDraw.Draw(mask)
            draw.line([(12, 30), (96, 30)], fill=255, width=5)
            draw.polygon([(96, 20), (112, 30), (96, 40)], fill=255)
            mask.save(mask_path)

            arrow_path, overlay_path, payload = arrows.build_arrow_candidates_from_regions(
                image_path,
                run_dir,
                [
                    {
                        "id": "arrow_001",
                        "prompt_id": "arrow",
                        "prompt": "arrow",
                        "score": 0.9,
                        "bbox": [8, 18, 115, 43],
                        "mask_path": "arrows/masks/ARR_001.png",
                    }
                ],
                write_overlay=True,
            )

            self.assertTrue(arrow_path.is_file())
            self.assertTrue(overlay_path and overlay_path.is_file())
            self.assertTrue((run_dir / "arrows" / "clean_mask_overlay.png").is_file())
            self.assertEqual(payload["schema"], "happyfigure.edit.arrow_candidates.v1")
            self.assertEqual(payload["candidates"][0]["arrow_id"], "ARR_001")
            self.assertEqual(payload["candidates"][0]["vectorization_status"], "ok")
            self.assertTrue((run_dir / payload["candidates"][0]["clean_mask_path"]).is_file())

    def test_arrow_overlay_label_includes_score(self) -> None:
        from happy_figure_edit.segmentation import arrows

        label = arrows.arrow_overlay_label({"arrow_id": "ARR_001", "score": 0.8765})

        self.assertEqual(label, "ARR_001 0.88")

    def test_default_arrow_prompt_threshold_is_040(self) -> None:
        from happy_figure_edit.segmentation import arrows

        prompts = arrows.arrow_prompt_specs("arrow,line,connector")

        self.assertEqual([prompt["text"] for prompt in prompts], ["arrow", "line", "connector"])
        self.assertEqual({prompt["confidence_threshold"] for prompt in prompts}, {0.40})


if __name__ == "__main__":
    unittest.main()
