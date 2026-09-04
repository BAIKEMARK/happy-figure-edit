from __future__ import annotations

import json
import io
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


class RunRuntimeCliTest(unittest.TestCase):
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

    def test_hfe_run_help_exposes_workflow_options(self) -> None:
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


class RunRuntimeBehaviorTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_path = list(sys.path)
        if str(SRC) not in sys.path:
            sys.path.insert(0, str(SRC))

    def tearDown(self) -> None:
        sys.path[:] = self._old_path

    def test_host_mode_writes_request_and_awaits_response(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"
            out_dir = root / "delivery"

            hooks = HostFixtureHooks()
            result = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=image,
                    run_dir=run_dir,
                    out_dir=out_dir,
                    agent_mode="host",
                    agent_config=None,
                    resume=False,
                    until=None,
                ),
                hooks=hooks,
            )

            self.assertEqual(result["status"], "awaiting_model_response")
            request_path = run_dir / "model" / "requests" / "reconstruct_draft.json"
            self.assertTrue(request_path.is_file())
            request = json.loads(request_path.read_text(encoding="utf-8"))
            self.assertEqual(request["stage"], "reconstruct_draft")
            self.assertEqual(request["response_schema"], "happyfigure.edit.expert_response.v1")
            self.assertTrue((run_dir / "candidates.json").is_file())
            self.assertFalse((run_dir / "candidate_summary.json").exists())
            self.assertTrue((run_dir / "candidate_reference.png").is_file())
            self.assertIsInstance(request.get("candidate_reference_visual_input"), dict)
            self.assertEqual(request.get("extra_visual_inputs"), {})
            self.assertFalse((run_dir / "expert_response.json").exists())
            run_record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            manifest = run_record["manifest"]
            self.assertEqual(manifest["status"], "awaiting_model_response")
            self.assertIn("reconstruct_draft", [stage["name"] for stage in manifest["stages"]])

    def test_agent_request_embeds_sam_and_ocr_candidate_payloads(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"

            result = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=image,
                    run_dir=run_dir,
                    out_dir=root / "delivery",
                    agent_mode="host",
                    agent_config=None,
                    resume=False,
                    until=None,
                ),
                hooks=CandidateFixtureHooks(),
            )

            self.assertEqual(result["status"], "awaiting_model_response")
            request = json.loads((run_dir / "model" / "requests" / "reconstruct_draft.json").read_text(encoding="utf-8"))
            embedded = request["embedded_artifacts"]
            self.assertEqual(embedded["candidates"]["sam_icons"][0]["box_id"], "SAM_ICON_001")
            self.assertEqual(embedded["candidates"]["ocr_text_spans"][0]["text_id"], "TXT_001")
            self.assertEqual(embedded["candidates"]["arrow_candidates"][0]["arrow_id"], "ARR_001")
            summary = embedded["candidate_summary"]
            self.assertEqual(summary["source"], "candidates.json")
            self.assertEqual(summary["sam_icons"][0]["reference_label"], "I001")
            self.assertEqual(summary["ocr_text_spans"][0]["reference_label"], "T001")
            self.assertEqual(summary["arrow_candidates"][0]["reference_label"], "A001")
            self.assertEqual(request["artifacts"]["candidate_reference"], "candidate_reference.png")
            self.assertIsInstance(request.get("candidate_reference_visual_input"), dict)
            self.assertEqual(request["artifacts"]["arrow_contact_sheet"], "arrows/arrow_contact_sheet.png")
            self.assertIsInstance(request["extra_visual_inputs"].get("arrow_contact_sheet"), dict)
            self.assertEqual(len(run_runtime.model_image_paths(request)), 3)
            request_text = json.dumps(request, ensure_ascii=False)
            self.assertIn("SAM_ICON_001", request_text)
            self.assertIn("TXT_001", request_text)
            self.assertIn("ARR_001", request_text)

    def test_agent_request_declares_sam_icons_are_auto_merged_by_apply(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"

            result = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=image,
                    run_dir=run_dir,
                    out_dir=root / "delivery",
                    agent_mode="host",
                    agent_config=None,
                    resume=False,
                    until=None,
                ),
                hooks=CandidateFixtureHooks(),
            )

            self.assertEqual(result["status"], "awaiting_model_response")
            request = json.loads((run_dir / "model" / "requests" / "reconstruct_draft.json").read_text(encoding="utf-8"))
            contract = request["runtime_contract"]
            self.assertTrue(contract["sam_icon_crops_auto_merged_by_apply"])
            self.assertTrue(contract["arrow_candidates_require_model_svg_or_mask_fallback"])
            self.assertIn("Do not enumerate unchanged SAM_ICON", contract["model_output_scope"])
            self.assertIn("Reconstruct every visible arrow as model-authored SVG geometry", contract["model_output_scope"])
            self.assertIn("hfe apply inserts raster image references", contract["svg_asset_handling"])

    def test_arrow_contact_sheet_uses_masked_source_crop_and_candidate_label(self) -> None:
        from happy_figure_edit import candidate_reference

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            source = Image.new("RGB", (100, 60), "white")
            for x in range(20, 80):
                source.putpixel((x, 30), (30, 90, 160))
            source.save(image)
            run_dir = root / "run"
            mask_dir = run_dir / "arrows" / "clean_masks"
            mask_dir.mkdir(parents=True)
            mask = Image.new("L", (100, 60), 0)
            for x in range(20, 80):
                mask.putpixel((x, 30), 255)
            mask.save(mask_dir / "ARR_001.png")
            write_json(
                run_dir / "candidates.json",
                {
                    "schema": "happyfigure.edit.candidates.v1",
                    "arrow_candidates": [
                        {
                            "arrow_id": "ARR_001",
                            "reference_label": "A001",
                            "bbox": [18, 24, 64, 14],
                            "clean_mask_path": "arrows/clean_masks/ARR_001.png",
                        }
                    ],
                },
            )

            path = candidate_reference.write_arrow_contact_sheet(image, run_dir)

            self.assertIsNotNone(path)
            self.assertTrue(path and path.is_file())
            with Image.open(path) as sheet:
                self.assertEqual(sheet.size, candidate_reference.ARROW_CONTACT_TILE_SIZE)
                self.assertNotEqual(sheet.convert("RGB").getbbox(), None)

    def test_arrow_contact_sheet_is_absent_without_candidates(self) -> None:
        from happy_figure_edit import candidate_reference

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"
            run_dir.mkdir()
            write_json(run_dir / "candidates.json", {"schema": "happyfigure.edit.candidates.v1", "arrow_candidates": []})

            self.assertIsNone(candidate_reference.write_arrow_contact_sheet(image, run_dir))

    def test_visual_revision_request_attaches_declared_visual_inputs(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"
            (run_dir / "arrows").mkdir(parents=True)
            write_json(
                run_dir / "evidence.json",
                {
                    "schema": "happyfigure.edit.skill_evidence.v1",
                    "image": {"source": str(image), "width": 80, "height": 60},
                    "artifacts": {},
                },
            )
            write_json(run_dir / "candidates.json", {"schema": "happyfigure.edit.candidates.v1", "arrow_candidates": []})
            for rel_path in [
                "candidate_reference.png",
                "arrows/arrow_contact_sheet.png",
                "rendered.png",
                "diff.png",
            ]:
                path = run_dir / rel_path
                path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (80, 60), "white").save(path)
            write_json(run_dir / "expert_response.json", minimal_expert_response(80, 60))
            write_json(run_dir / "quality_report.json", {"schema": "happyfigure.edit.quality_report.v1"})
            options = run_runtime.RunOptions(
                image=image,
                run_dir=run_dir,
                out_dir=root / "delivery",
                agent_mode="host",
                agent_config=None,
                resume=True,
                until=None,
            )

            request_path = run_runtime.write_agent_request("visual_revision", options, run_dir)
            request = json.loads(request_path.read_text(encoding="utf-8"))

            self.assertEqual(len(run_runtime.model_image_paths(request)), 5)
            self.assertEqual(set(request["extra_visual_inputs"]), {"arrow_contact_sheet", "rendered", "diff"})

    def test_agent_request_uses_original_visual_input_when_image_is_small(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"

            result = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=image,
                    run_dir=run_dir,
                    out_dir=root / "delivery",
                    agent_mode="host",
                    agent_config=None,
                    resume=False,
                    until=None,
                ),
                hooks=HostFixtureHooks(),
            )

            self.assertEqual(result["status"], "awaiting_model_response")
            request = json.loads((run_dir / "model" / "requests" / "reconstruct_draft.json").read_text(encoding="utf-8"))
            visual = request["visual_input"]
            self.assertEqual(visual["kind"], "original")
            self.assertEqual(visual["original_size"], [80, 60])
            self.assertEqual(visual["preview_size"], [80, 60])
            self.assertEqual(visual["scale_x"], 1.0)
            self.assertEqual(visual["scale_y"], 1.0)
            self.assertFalse((run_dir / "model" / "images").exists())

    def test_model_visual_input_optimizes_same_size_before_resizing(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run"
            run_dir.mkdir()
            image = root / "flat.png"
            Image.new("RGB", (120, 80), "white").save(image, compress_level=0)
            original_bytes = image.stat().st_size

            visual = run_runtime.build_model_visual_input(
                run_dir,
                "reconstruct_draft",
                image,
                max_bytes=original_bytes - 1,
                max_pixels=120 * 80 + 1,
                max_long_edge=100,
                min_long_edge=60,
            )

            self.assertEqual(visual["kind"], "optimized_original_size")
            self.assertEqual(visual["original_size"], [120, 80])
            self.assertEqual(visual["preview_size"], [120, 80])
            preview = run_dir / visual["image"]
            self.assertTrue(preview.is_file())
            self.assertLess(preview.stat().st_size, original_bytes)

    def test_model_visual_input_compresses_large_inline_png_to_jpeg_preview(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run"
            run_dir.mkdir()
            image = root / "large.png"
            Image.new("RGB", (700, 420), "white").save(image, compress_level=0)

            visual = run_runtime.build_model_visual_input(
                run_dir,
                "reconstruct_draft",
                image,
                max_bytes=5_000_000,
                max_pixels=700 * 420 + 1,
                max_long_edge=1200,
                min_long_edge=600,
                inline_original_max_bytes=100_000,
            )

            self.assertEqual(visual["kind"], "optimized_original_size")
            self.assertEqual(visual["preview_size"], [700, 420])
            self.assertTrue(str(visual["image"]).endswith(".jpg"))
            preview = run_dir / visual["image"]
            self.assertTrue(preview.is_file())
            self.assertLess(preview.stat().st_size, image.stat().st_size)

    def test_model_visual_input_downsamples_when_pixel_count_is_too_high(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run"
            run_dir.mkdir()
            image = root / "large.png"
            Image.new("RGB", (200, 100), "white").save(image)

            visual = run_runtime.build_model_visual_input(
                run_dir,
                "reconstruct_draft",
                image,
                max_bytes=10_000_000,
                max_pixels=10_000,
                max_long_edge=120,
                min_long_edge=80,
            )

            self.assertEqual(visual["kind"], "downsampled_preview")
            self.assertEqual(visual["original_size"], [200, 100])
            self.assertEqual(visual["preview_size"], [120, 60])
            self.assertEqual(visual["scale_x"], 0.6)
            self.assertEqual(visual["scale_y"], 0.6)
            preview = run_dir / visual["image"]
            with Image.open(preview) as rendered:
                self.assertEqual(rendered.size, (120, 60))

    def test_default_project_paths_use_image_name_work_and_delivery(self) -> None:
        from happy_figure_edit import run_runtime

        image = Path("/tmp/example.figure.png")
        run_dir, out_dir = run_runtime.resolve_project_paths(
            image=image,
            output_root=Path("outputs"),
            project_dir=None,
        )

        self.assertEqual(run_dir, Path("outputs") / "example.figure" / "work")
        self.assertEqual(out_dir, Path("outputs") / "example.figure" / "delivery")

    def test_project_dir_resume_without_image_uses_work_and_delivery_children(self) -> None:
        from happy_figure_edit import run_runtime

        run_dir, out_dir = run_runtime.resolve_project_paths(
            image=None,
            output_root=Path("outputs"),
            project_dir=Path("outputs/example"),
        )

        self.assertEqual(run_dir, Path("outputs/example/work"))
        self.assertEqual(out_dir, Path("outputs/example/delivery"))

    def test_host_resume_runs_apply_package_and_records_artifacts(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"
            out_dir = root / "delivery"

            hooks = HostFixtureHooks()
            first = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=image,
                    run_dir=run_dir,
                    out_dir=out_dir,
                    agent_mode="host",
                    agent_config=None,
                    resume=False,
                    until=None,
                ),
                hooks=hooks,
            )
            self.assertEqual(first["status"], "awaiting_model_response")
            response_dir = run_dir / "model" / "responses"
            response_dir.mkdir(parents=True)
            write_json(response_dir / "reconstruct_draft.json", minimal_expert_response(80, 60))

            result = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=None,
                    run_dir=run_dir,
                    out_dir=out_dir,
                    agent_mode="host",
                    agent_config=None,
                    resume=True,
                    until=None,
                ),
                hooks=hooks,
            )

            self.assertEqual(result["status"], "complete")
            self.assertTrue((run_dir / "expert_response.json").is_file())
            self.assertTrue((run_dir / "output.svg").is_file())
            self.assertTrue((out_dir / "output.pptx").is_file())
            self.assertEqual(hooks.calls, ["prepare", "segment-icons", "detect-text", "detect-arrows", "apply", "package"])
            self.assertFalse((run_dir / "model" / "api_calls.jsonl").exists())
            index = json.loads((run_dir / "artifacts_index.json").read_text(encoding="utf-8"))
            refs = {artifact["path"] for artifact in index["artifacts"]}
            self.assertIn("candidates.json", refs)
            self.assertNotIn("candidate_summary.json", refs)
            self.assertIn("expert_response.json", refs)
            self.assertIn("output.svg", refs)

    def test_workflow_persists_failed_stage_before_reraising(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"
            hooks = FailingHooks(fail_stage="detect-text")

            with self.assertRaisesRegex(RuntimeError, "fixture detect-text failure"):
                run_runtime.run_workflow(
                    run_runtime.RunOptions(
                        image=image,
                        run_dir=run_dir,
                        out_dir=root / "delivery",
                        agent_mode="host",
                        agent_config=None,
                        resume=False,
                        until=None,
                    ),
                    hooks=hooks,
                )

            record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            manifest = record["manifest"]
            self.assertEqual(manifest["status"], "failed")
            failed = manifest["stages"][-1]
            self.assertEqual(failed["name"], "detect-text")
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["details"]["error_type"], "RuntimeError")
            self.assertEqual(failed["details"]["error"], "fixture detect-text failure")
            self.assertEqual(manifest["result"]["stage"], "detect-text")
            self.assertTrue((run_dir / "artifacts_index.json").is_file())

    def test_artifacts_index_uses_portable_delivery_paths(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "work"
            out_dir = root / "delivery"
            out_dir.mkdir(parents=True)
            (out_dir / "nested").mkdir()
            (out_dir / "nested" / "output.pptx").write_bytes(b"pptx")

            index_path = run_runtime.write_artifacts_index(run_dir, out_dir)
            payload = json.loads(index_path.read_text(encoding="utf-8"))
            delivery = [item for item in payload["artifacts"] if item["kind"] == "delivery"]

            self.assertEqual(delivery[0]["path"], "../delivery/nested/output.pptx")
            self.assertFalse(Path(delivery[0]["path"]).is_absolute())
            self.assertNotIn(str(root), delivery[0]["path"])

    def test_until_summarize_candidates_stops_before_model_call(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"

            result = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=image,
                    run_dir=run_dir,
                    out_dir=None,
                    agent_mode="api",
                    agent_config=None,
                    resume=False,
                    until="summarize-candidates",
                ),
                hooks=HostFixtureHooks(),
            )

            self.assertEqual(result["status"], "stopped")
            self.assertEqual(result["until"], "summarize-candidates")
            self.assertTrue((run_dir / "candidates.json").is_file())
            self.assertFalse((run_dir / "candidate_summary.json").exists())
            self.assertFalse((run_dir / "sam3" / "sam_icon_crops.json").exists())
            self.assertFalse((run_dir / "sam3" / "sam_icon_text_risks.json").exists())
            self.assertFalse((run_dir / "ocr" / "text_spans.json").exists())
            self.assertFalse((run_dir / "arrows" / "arrow_candidates.json").exists())
            candidates = json.loads((run_dir / "candidates.json").read_text(encoding="utf-8"))
            self.assertIn("arrow_candidates", candidates)
            self.assertFalse((run_dir / "model" / "requests").exists())

    def test_host_visual_revision_awaits_response_before_package(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"
            out_dir = root / "delivery"
            hooks = RevisionNeededHooks()
            hooks.prepare(image, run_dir)
            hooks.segment_icons(run_dir)
            hooks.detect_text(run_dir)
            hooks.detect_arrows(run_dir)
            write_json(run_dir / "expert_response.json", minimal_expert_response(80, 60))
            hooks.calls.clear()

            result = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=None,
                    run_dir=run_dir,
                    out_dir=out_dir,
                    agent_mode="host",
                    agent_config=None,
                    resume=True,
                    until=None,
                ),
                hooks=hooks,
            )

            self.assertEqual(result["status"], "awaiting_model_response")
            self.assertEqual(result["stage"], "visual_revision")
            self.assertTrue((run_dir / "model" / "requests" / "visual_revision.json").is_file())
            self.assertFalse((out_dir / "output.pptx").exists())
            self.assertEqual(hooks.calls, ["apply"])

    def test_visual_revision_limit_blocks_package_when_quality_still_fails(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "input.png"
            Image.new("RGB", (80, 60), "white").save(image)
            run_dir = root / "run"
            out_dir = root / "delivery"
            hooks = RevisionNeededHooks()
            hooks.prepare(image, run_dir)
            hooks.segment_icons(run_dir)
            hooks.detect_text(run_dir)
            hooks.detect_arrows(run_dir)
            write_json(run_dir / "expert_response.json", minimal_expert_response(80, 60))
            response_dir = run_dir / "model" / "responses"
            response_dir.mkdir(parents=True)
            write_json(response_dir / "visual_revision.json", minimal_expert_response(80, 60))
            config = root / "agent.yaml"
            config.write_text(
                "\n".join(
                    [
                        "provider: openai",
                        "stages:",
                        "  visual_revision:",
                        "    prompt: prompts/visual_revision.md",
                        "    response_schema: happyfigure.edit.expert_response.v1",
                        "    max_rounds: 2",
                    ]
                ),
                encoding="utf-8",
            )
            hooks.calls.clear()

            result = run_runtime.run_workflow(
                run_runtime.RunOptions(
                    image=None,
                    run_dir=run_dir,
                    out_dir=out_dir,
                    agent_mode="host",
                    agent_config=config,
                    resume=True,
                    until=None,
                ),
                hooks=hooks,
            )

            self.assertEqual(result["status"], "revision_limit_reached")
            self.assertEqual(result["revision_count"], 2)
            self.assertFalse((out_dir / "output.pptx").exists())
            self.assertEqual(hooks.calls, ["apply", "apply", "apply"])

    def test_prompt_templates_and_openai_config_are_workflow_first(self) -> None:
        reconstruct = (ROOT / "prompts" / "reconstruct_draft.md").read_text(encoding="utf-8")
        revision = (ROOT / "prompts" / "visual_revision.md").read_text(encoding="utf-8")
        config = (ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")

        for needle in [
            "JSON only",
            "happyfigure.edit.expert_response.v1",
            "svg_self_draw",
            "crop_nobg",
            "SAM",
            "OCR",
            "foreignObject",
            "visual_input",
            "original image coordinate system",
        ]:
            self.assertIn(needle, reconstruct)
        self.assertIn("Do not enumerate unchanged SAM_ICON", reconstruct)
        self.assertIn("ARR_", reconstruct)
        self.assertIn("arrow candidates", reconstruct)
        self.assertIn("mask-backed `crop_nobg` is fallback only", reconstruct)
        self.assertIn("arrow_contact_sheet.png", reconstruct)
        self.assertIn("ARR_", revision)
        self.assertIn("hfe apply automatically merges", reconstruct)
        self.assertIn("complete replacement", revision)
        self.assertNotIn("references/expert_response_contract.md", reconstruct)
        self.assertIn('"schema": "happyfigure.edit.element_analysis.v1"', reconstruct)
        self.assertIn('"canvas": {"width": "<evidence image width>", "height": "<evidence image height>"}', reconstruct)
        self.assertIn('"review": {"status": "none", "notable_adjustments": []}', reconstruct)
        self.assertIn("max_rounds: 2", config)
        self.assertIn("HFE_RECONSTRUCT_MODEL", config)
        self.assertIn("HFE_REVISION_MODEL", config)

    def test_api_model_stage_rejects_invalid_expert_response_before_writing(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run"
            run_dir.mkdir()
            response_path = run_dir / "expert_response.json"
            config = root / "agent.yaml"
            config.write_text(
                "\n".join(
                    [
                        "provider: openai",
                        "stages:",
                        "  reconstruct_draft:",
                        "    prompt: prompts/reconstruct_draft.md",
                        "    response_schema: happyfigure.edit.expert_response.v1",
                    ]
                ),
                encoding="utf-8",
            )
            invalid_response = {
                "schema": "happyfigure.edit.expert_response.v1",
                "element_analysis": {"elements": []},
                "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60" viewBox="0 0 80 60"></svg>',
            }

            original_call = run_runtime.call_model_provider

            def fake_call(config_payload: dict, stage: str, request_path: Path, call_run_dir: Path) -> dict:
                del config_payload, stage, request_path, call_run_dir
                return invalid_response

            try:
                run_runtime.call_model_provider = fake_call  # type: ignore[assignment]
                with self.assertRaisesRegex(RuntimeError, "element_analysis.schema"):
                    run_runtime.run_model_stage(
                        "reconstruct_draft",
                        run_runtime.RunOptions(
                            image=None,
                            run_dir=run_dir,
                            out_dir=None,
                            agent_mode="api",
                            agent_config=config,
                            resume=True,
                            until=None,
                        ),
                        run_dir,
                        response_path,
                    )
            finally:
                run_runtime.call_model_provider = original_call  # type: ignore[assignment]

            self.assertFalse(response_path.exists())
            self.assertTrue((run_dir / "model" / "responses" / "reconstruct_draft.invalid.json").is_file())

    def test_openai_config_missing_model_env_fails_before_network(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                },
            )

            with self.assertRaisesRegex(RuntimeError, "model"):
                run_runtime.call_openai({"model": "${HFE_RECONSTRUCT_MODEL}"}, request)

    def test_dotenv_loads_api_url_key_model_and_reasoning_without_overriding_shell(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dotenv = root / ".env"
            dotenv.write_text(
                "\n".join(
                    [
                        "OPENAI_API_KEY=sk-dotenv",
                        "OPENAI_BASE_URL=https://anyrouter.top",
                        "HFE_RECONSTRUCT_MODEL=gpt-5.5",
                        "HFE_REVISION_MODEL=gpt-5.5",
                        "HFE_MODEL_REASONING_EFFORT=high",
                    ]
                ),
                encoding="utf-8",
            )
            old_api_key = os.environ.get("OPENAI_API_KEY")
            old_base_url = os.environ.get("OPENAI_BASE_URL")
            old_model = os.environ.get("HFE_RECONSTRUCT_MODEL")
            old_effort = os.environ.get("HFE_MODEL_REASONING_EFFORT")
            try:
                os.environ["OPENAI_API_KEY"] = "sk-shell"
                for key in ["OPENAI_BASE_URL", "HFE_RECONSTRUCT_MODEL", "HFE_MODEL_REASONING_EFFORT"]:
                    os.environ.pop(key, None)

                loaded = run_runtime.load_dotenv(dotenv)

                self.assertEqual(loaded["OPENAI_API_KEY"], "sk-dotenv")
                self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-shell")
                self.assertEqual(os.environ["OPENAI_BASE_URL"], "https://anyrouter.top")
                self.assertEqual(os.environ["HFE_RECONSTRUCT_MODEL"], "gpt-5.5")
                self.assertEqual(os.environ["HFE_MODEL_REASONING_EFFORT"], "high")
            finally:
                restore_env("OPENAI_API_KEY", old_api_key)
                restore_env("OPENAI_BASE_URL", old_base_url)
                restore_env("HFE_RECONSTRUCT_MODEL", old_model)
                restore_env("HFE_MODEL_REASONING_EFFORT", old_effort)

    def test_openai_request_uses_configurable_base_url_and_reasoning_effort(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            preview = root / "preview.png"
            Image.new("RGB", (20, 10), "black").save(preview)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                    "run_dir": str(root),
                    "visual_input": {
                        "kind": "optimized_original_size",
                        "image": "preview.png",
                        "original_size": [20, 10],
                        "preview_size": [20, 10],
                        "scale_x": 1.0,
                        "scale_y": 1.0,
                        "coordinate_system_required": "original_image_pixels",
                    },
                },
            )

            captured: dict[str, object] = {}

            def fake_http(url: str, body: dict, headers: dict) -> dict:
                captured["url"] = url
                captured["body"] = body
                captured["headers"] = headers
                return {"output_text": json.dumps(minimal_expert_response(80, 60))}

            response = run_runtime.call_openai(
                {
                    "model": "gpt-5.5",
                    "api_base_url": "https://anyrouter.top",
                    "model_reasoning_effort": "high",
                },
                request,
                http_post_json=fake_http,
                api_key="sk-test",
            )

            self.assertEqual(response["schema"], "happyfigure.edit.expert_response.v1")
            self.assertEqual(captured["url"], "https://anyrouter.top/v1/responses")
            body = captured["body"]
            self.assertIsInstance(body, dict)
            self.assertEqual(body["model"], "gpt-5.5")
            self.assertEqual(body["reasoning"], {"effort": "high"})
            self.assertEqual(body["text"]["format"]["type"], "json_schema")
            self.assertTrue(body["text"]["format"]["strict"])
            self.assertEqual(body["text"]["format"]["schema"]["required"], ["schema", "element_analysis", "svg", "notes"])
            message_content = body["input"][0]["content"]
            self.assertEqual(message_content[1]["type"], "input_image")
            self.assertIn("data:image/png;base64,", message_content[1]["image_url"])
            self.assertEqual(message_content[0]["text"].count("Return JSON only."), 1)
            self.assertNotIn('"prompt": "Return JSON only."', message_content[0]["text"])
            headers = captured["headers"]
            self.assertIsInstance(headers, dict)
            self.assertEqual(headers["Authorization"], "Bearer sk-test")

    def test_openai_request_exposes_provider_token_usage(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {"schema": "happyfigure.edit.agent_request.v1", "stage": "reconstruct_draft", "prompt": "JSON", "artifacts": {}},
            )

            def fake_http(url: str, body: dict, headers: dict) -> dict:
                del url, body, headers
                return {
                    "output_text": json.dumps(minimal_expert_response(80, 60)),
                    "usage": {
                        "input_tokens": 1200,
                        "output_tokens": 400,
                        "total_tokens": 1600,
                        "output_tokens_details": {"reasoning_tokens": 125},
                    },
                }

            usage: dict[str, int] = {}
            run_runtime.call_openai(
                {"model": "gpt-5.5", "strict_response_schema": False},
                request,
                http_post_json=fake_http,
                api_key="sk-test",
                usage_out=usage,
            )

            self.assertEqual(
                usage,
                {"input_tokens": 1200, "output_tokens": 400, "reasoning_tokens": 125, "total_tokens": 1600},
            )

    def test_openai_request_falls_back_without_strict_schema_for_incompatible_streams(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                },
            )
            bodies: list[dict] = []

            def strict_incompatible_http(url: str, body: dict, headers: dict) -> dict:
                del url, headers
                bodies.append(body)
                if "text" in body:
                    raise RuntimeError("OpenAI Responses API stream did not contain a response payload.")
                return {"output_text": json.dumps(minimal_expert_response(80, 60))}

            response = run_runtime.call_openai(
                {
                    "model": "gpt-5.5",
                    "api_base_url": "https://anyrouter.top",
                    "max_retries": 0,
                },
                request,
                http_post_json=strict_incompatible_http,
                api_key="sk-test",
            )

            self.assertEqual(response["schema"], "happyfigure.edit.expert_response.v1")
            self.assertEqual(len(bodies), 2)
            self.assertIn("text", bodies[0])
            self.assertNotIn("text", bodies[1])

    def test_openai_request_does_not_retry_provider_side_model_errors(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                },
            )
            attempts: list[int] = []

            def flaky_http(url: str, body: dict, headers: dict) -> dict:
                del url, body, headers
                attempts.append(1)
                raise RuntimeError("OpenAI Responses API failed: HTTP 500: model capacity reached")

            with self.assertRaisesRegex(RuntimeError, "model capacity"):
                run_runtime.call_openai(
                    {
                        "model": "gpt-5.5",
                        "api_base_url": "https://anyrouter.top",
                        "max_retries": 2,
                        "retry_backoff_seconds": 0,
                        "strict_response_schema": False,
                    },
                    request,
                    http_post_json=flaky_http,
                    api_key="sk-test",
                )

            self.assertEqual(len(attempts), 1)

    def test_openai_request_does_not_retry_empty_sse_stream_errors(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                },
            )
            attempts: list[int] = []

            def flaky_http(url: str, body: dict, headers: dict) -> dict:
                del url, body, headers
                attempts.append(1)
                raise RuntimeError("OpenAI Responses API stream did not contain a response payload.")

            with self.assertRaisesRegex(RuntimeError, "stream did not contain"):
                run_runtime.call_openai(
                    {
                        "model": "gpt-5.5",
                        "api_base_url": "https://anyrouter.top",
                        "max_retries": 2,
                        "retry_backoff_seconds": 0,
                        "strict_response_schema": False,
                    },
                    request,
                    http_post_json=flaky_http,
                    api_key="sk-test",
                )

            self.assertEqual(len(attempts), 1)

    def test_openai_request_does_not_retry_provider_error_payloads(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                },
            )
            attempts: list[int] = []

            def flaky_http(url: str, body: dict, headers: dict) -> dict:
                del url, body, headers
                attempts.append(1)
                return {"error": {"type": "upstream_error", "message": "524: A timeout occurred"}}

            with self.assertRaisesRegex(RuntimeError, "upstream_error.*524"):
                run_runtime.call_openai(
                    {
                        "model": "gpt-5.5",
                        "api_base_url": "https://anyrouter.top",
                        "max_retries": 2,
                        "retry_backoff_seconds": 0,
                        "strict_response_schema": False,
                    },
                    request,
                    http_post_json=flaky_http,
                    api_key="sk-test",
                )

            self.assertEqual(len(attempts), 1)

    def test_openai_request_retries_network_setup_errors_only(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                },
            )
            attempts: list[int] = []

            def flaky_http(url: str, body: dict, headers: dict) -> dict:
                del url, body, headers
                attempts.append(1)
                if len(attempts) < 2:
                    raise urllib.error.URLError("temporary failure in name resolution")
                return {"output_text": json.dumps(minimal_expert_response(80, 60))}

            response = run_runtime.call_openai(
                {
                    "model": "gpt-5.5",
                    "api_base_url": "https://anyrouter.top",
                    "max_retries": 1,
                    "retry_backoff_seconds": 0,
                    "strict_response_schema": False,
                },
                request,
                http_post_json=flaky_http,
                api_key="sk-test",
            )

            self.assertEqual(response["schema"], "happyfigure.edit.expert_response.v1")
            self.assertEqual(len(attempts), 2)

    def test_openai_provider_error_payload_reports_root_cause(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                },
            )

            def provider_error(url: str, body: dict, headers: dict) -> dict:
                del url, body, headers
                return {"error": {"type": "upstream_error", "message": "524: A timeout occurred"}}

            with self.assertRaisesRegex(RuntimeError, "upstream_error.*524"):
                run_runtime.call_openai(
                    {
                        "model": "gpt-5.5",
                        "api_base_url": "https://anyrouter.top",
                        "max_retries": 0,
                    },
                    request,
                    http_post_json=provider_error,
                    api_key="sk-test",
                )

    def test_openai_request_does_not_retry_non_transient_errors(self) -> None:
        from happy_figure_edit import run_runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "schema": "happyfigure.edit.agent_request.v1",
                    "stage": "reconstruct_draft",
                    "prompt": "Return JSON only.",
                    "artifacts": {},
                },
            )
            attempts: list[int] = []

            def bad_request_http(url: str, body: dict, headers: dict) -> dict:
                del url, body, headers
                attempts.append(1)
                raise RuntimeError("OpenAI Responses API failed: HTTP 400: bad request")

            with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
                run_runtime.call_openai(
                    {
                        "model": "gpt-5.5",
                        "api_base_url": "https://anyrouter.top",
                        "max_retries": 2,
                        "retry_backoff_seconds": 0,
                    },
                    request,
                    http_post_json=bad_request_http,
                    api_key="sk-test",
                )

            self.assertEqual(len(attempts), 1)

    def test_parse_responses_sse_returns_completed_response(self) -> None:
        from happy_figure_edit import run_runtime

        completed = {
            "type": "response.completed",
            "response": {
                "output": [
                    {
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps(minimal_expert_response(80, 60)),
                            }
                        ]
                    }
                ]
            },
        }
        stream = "event: response.completed\n" f"data: {json.dumps(completed)}\n\n"

        payload = run_runtime.parse_responses_sse(stream)

        self.assertEqual(
            json.loads(run_runtime.extract_response_text(payload))["schema"],
            "happyfigure.edit.expert_response.v1",
        )

    def test_parse_responses_sse_uses_output_text_delta_when_completed_output_is_empty(self) -> None:
        from happy_figure_edit import run_runtime

        response = json.dumps(minimal_expert_response(80, 60))
        completed = {"type": "response.completed", "response": {"output": []}}
        stream = (
            "event: response.output_text.delta\n"
            f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': response})}\n\n"
            "event: response.completed\n"
            f"data: {json.dumps(completed)}\n\n"
        )

        payload = run_runtime.parse_responses_sse(stream)

        self.assertEqual(json.loads(payload["output_text"])["schema"], "happyfigure.edit.expert_response.v1")

    def test_read_responses_sse_returns_at_completed_without_waiting_for_eof(self) -> None:
        from happy_figure_edit import run_runtime

        response_text = json.dumps(minimal_expert_response(80, 60))
        completed = {"type": "response.completed", "response": {"status": "completed", "output": []}}
        stream = NonClosingSseStream(
            [
                b"event: response.output_text.delta\n",
                f"data: {json.dumps({'type': 'response.output_text.delta', 'delta': response_text})}\n".encode(),
                b"\n",
                b"event: response.completed\n",
                f"data: {json.dumps(completed)}\n".encode(),
                b"\n",
            ]
        )

        payload = run_runtime.read_responses_sse(stream)

        self.assertEqual(json.loads(payload["output_text"])["schema"], "happyfigure.edit.expert_response.v1")
        self.assertEqual(stream.read_count, 5)

    def test_read_responses_sse_error_includes_raw_stream_sample(self) -> None:
        from happy_figure_edit import run_runtime

        stream = io.BytesIO(b"event: ping\ndata: [DONE]\n\n")

        with self.assertRaisesRegex(RuntimeError, "raw stream sample.*event: ping.*data: \\[DONE\\]"):
            run_runtime.read_responses_sse(stream)


class HostFixtureHooks:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def prepare(self, image: Path, run_dir: Path) -> None:
        self.calls.append("prepare")
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "assets").mkdir(exist_ok=True)
        copied = run_dir / "assets" / image.name
        copied.write_bytes(image.read_bytes())
        with Image.open(image) as im:
            width, height = im.size
        write_json(
            run_dir / "evidence.json",
            {
                "schema": "happyfigure.edit.evidence.v1",
                "image": {"source": str(image), "width": width, "height": height},
                "artifacts": {"input_asset": f"assets/{image.name}"},
            },
        )

    def segment_icons(self, run_dir: Path) -> None:
        self.calls.append("segment-icons")
        sam_dir = run_dir / "sam3"
        sam_dir.mkdir(exist_ok=True)
        write_json(
            sam_dir / "sam_icon_crops.json",
            {"schema": "happyfigure.edit.sam3_icon_crops.v1", "elements": []},
        )

    def detect_text(self, run_dir: Path) -> None:
        self.calls.append("detect-text")
        ocr_dir = run_dir / "ocr"
        ocr_dir.mkdir(exist_ok=True)
        write_json(
            ocr_dir / "text_spans.json",
            {"schema": "happyfigure.edit.ocr_text_spans.v1", "spans": []},
        )

    def detect_arrows(self, run_dir: Path) -> None:
        self.calls.append("detect-arrows")
        arrow_dir = run_dir / "arrows"
        arrow_dir.mkdir(exist_ok=True)
        write_json(
            arrow_dir / "arrow_candidates.json",
            {"schema": "happyfigure.edit.arrow_candidates.v1", "candidates": []},
        )

    def apply(self, run_dir: Path, response: Path) -> None:
        self.calls.append("apply")
        payload = json.loads(response.read_text(encoding="utf-8"))
        (run_dir / "output.svg").write_text(payload["svg"] + "\n", encoding="utf-8")
        write_json(run_dir / "quality_report.json", {"schema": "host_fixture", "needs_revision": False})

    def package(self, run_dir: Path, out_dir: Path) -> None:
        self.calls.append("package")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "output.pptx").write_bytes(b"host fixture pptx")


class FailingHooks(HostFixtureHooks):
    def __init__(self, *, fail_stage: str) -> None:
        super().__init__()
        self.fail_stage = fail_stage

    def detect_text(self, run_dir: Path) -> None:
        if self.fail_stage == "detect-text":
            self.calls.append("detect-text")
            raise RuntimeError("fixture detect-text failure")
        super().detect_text(run_dir)


class RevisionNeededHooks(HostFixtureHooks):
    def apply(self, run_dir: Path, response: Path) -> None:
        self.calls.append("apply")
        payload = json.loads(response.read_text(encoding="utf-8"))
        (run_dir / "output.svg").write_text(payload["svg"] + "\n", encoding="utf-8")
        write_json(run_dir / "quality_report.json", {"schema": "host_fixture", "needs_revision": True})


class CandidateFixtureHooks(HostFixtureHooks):
    def segment_icons(self, run_dir: Path) -> None:
        self.calls.append("segment-icons")
        sam_dir = run_dir / "sam3"
        sam_dir.mkdir(exist_ok=True)
        write_json(
            sam_dir / "sam_icon_crops.json",
            {
                "schema": "happyfigure.edit.sam3_icon_crops.v1",
                "elements": [
                    {
                        "box_id": "SAM_ICON_001",
                        "kind": "icon",
                        "bbox": [10, 12, 18, 16],
                        "asset_strategy": "crop_nobg",
                        "source": "sam3",
                        "sam3_region_id": "icon_001",
                        "score": 0.91,
                    }
                ],
            },
        )

    def detect_text(self, run_dir: Path) -> None:
        self.calls.append("detect-text")
        ocr_dir = run_dir / "ocr"
        ocr_dir.mkdir(exist_ok=True)
        write_json(
            ocr_dir / "text_spans.json",
            {
                "schema": "happyfigure.edit.ocr_text_spans.v1",
                "spans": [
                    {
                        "text_id": "TXT_001",
                        "text": "Encoder",
                        "bbox": [32, 10, 42, 12],
                        "polygon": [[32, 10], [74, 10], [74, 22], [32, 22]],
                        "score": 0.95,
                        "role_hint": "primary_text_candidate",
                        "suppress_from_label_review": False,
                    }
                ],
            },
        )

    def detect_arrows(self, run_dir: Path) -> None:
        self.calls.append("detect-arrows")
        arrow_dir = run_dir / "arrows"
        arrow_dir.mkdir(exist_ok=True)
        write_json(
            arrow_dir / "arrow_candidates.json",
            {
                "schema": "happyfigure.edit.arrow_candidates.v1",
                "candidates": [
                    {
                        "arrow_id": "ARR_001",
                        "bbox": [8, 18, 107, 25],
                        "source_prompts": ["arrow"],
                        "score": 0.9,
                        "polyline": [[12, 30], [96, 30], [112, 30]],
                        "marker_start": False,
                        "marker_end": True,
                        "stroke": "#333333",
                        "stroke_width": 3.0,
                        "path_type": "polyline",
                        "vectorization_status": "ok",
                        "confidence": 0.85,
                    }
                ],
            },
        )


def minimal_expert_response(width: int, height: int) -> dict:
    return {
        "schema": "happyfigure.edit.expert_response.v1",
        "element_analysis": {
            "schema": "happyfigure.edit.element_analysis.v1",
            "source": "host_response_fixture",
            "canvas": {"width": width, "height": height},
            "strategy_summary": "Minimal host response fixture.",
            "elements": [
                {
                    "box_id": "BG001",
                    "source_candidate_ids": [],
                    "bbox": [0, 0, width, height],
                    "kind": "panel",
                    "asset_strategy": "svg_self_draw",
                    "confidence": "high",
                    "reason": "White background panel.",
                    "evidence": ["Synthetic host response fixture."],
                }
            ],
            "review": {"status": "none", "notable_adjustments": []},
        },
        "svg": f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}"><rect x="0" y="0" width="{width}" height="{height}" fill="white"/></svg>',
        "notes": ["host fixture"],
    }


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def restore_env(key: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = value


class NonClosingSseStream:
    def __init__(self, lines: list[bytes]) -> None:
        self.lines = lines
        self.read_count = 0

    def readline(self) -> bytes:
        self.read_count += 1
        if not self.lines:
            raise AssertionError("stream reader waited for EOF after response.completed")
        return self.lines.pop(0)
