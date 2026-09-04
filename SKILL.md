---
name: happy-figure-edit
description: Convert existing bitmap figures into editable SVG and PPTX. Use when Codex needs to rebuild, vectorize, editabilize, or redraw scientific figures, workflow diagrams, architecture diagrams, AI-generated diagrams, screenshots, or slide-like graphics while preserving dense raster regions such as logos, icons, photos, heatmaps, screenshots, and plots.
---

# Happy Figure Edit

Convert one input image into a faithful editable `output.svg`, then export `output.pptx` only after the SVG passes review.

The `hfe` CLI prepares evidence, summarizes SAM/OCR candidates, validates `expert_response.json`, materializes cropped assets, renders visual diffs, records workflow artifacts, and packages SVG/PPTX delivery files. In Skill usage, Codex acts as the host model for the fixed model stages; outside Skill usage, `hfe run --agent-mode api` can call configured model APIs.

## Setup

Run commands from the directory containing this `SKILL.md`.

```bash
python3 tools/bootstrap_uv.py --with-sam3
.venv/bin/hfe doctor
```

If `uv` is unavailable, use:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/hfe setup --with-sam3
.venv/bin/hfe doctor
```

Use `.venv/bin/python -m happy_figure_edit.cli ...` if the editable `hfe` console script is not on PATH. `resvg` only powers `rendered.png`, `diff.png`, and pixel-diff metrics; SVG/PPTX generation still works without it. Use `.venv/bin/hfe setup --with-rmbg` and `HFE_ENABLE_RMBG=1` only when higher-quality RMBG icon background removal is needed. If `hfe doctor` reports missing SAM3 runtime paths, stop and install or link the runtime before reconstruction.

## Hard Failure Policy

If any required command fails because a required model, runtime file, executable, or configured asset is missing, stop the workflow and report the missing dependency exactly. Do not create placeholder files, empty fallback outputs, or hand-written substitutes to satisfy a later step. Continue only after the dependency is installed, linked, or the user explicitly provides a valid path and asks you to rerun.

When reporting, include:

- the command that failed,
- the missing file path(s) or executable name from the error,
- the step that is blocked,
- the next concrete fix, such as linking the existing model directory or installing the required runtime.

## Main Workflow

Keep normal outputs under the skill directory:

- Project directory: `outputs/<image-stem>`
- Work directory: `outputs/<image-stem>/work`
- Delivery directory: `outputs/<image-stem>/delivery`

Do not `cd` into the work directory while running CLI commands. If a temporary helper script is useful for writing `expert_response.json`, put it under the work directory, run it from the skill root, and do not package it as a deliverable.

Preferred host workflow:

```bash
hfe run \
  --image <absolute-image-path> \
  --agent-mode host
```

If `hfe run` reports `awaiting_model_response`, read `model/requests/reconstruct_draft.json` or `model/requests/visual_revision.json`, use the referenced prompt and artifacts to write the expected JSON response, then resume:

```bash
hfe run \
  --project-dir outputs/<image-stem> \
  --resume \
  --agent-mode host
```

If a workflow stage fails, `hfe run` preserves the failed stage and a truncated error summary in `work/run.json` before re-raising the original error. `work/artifacts_index.json` records delivery files with paths relative to `work`, so the project directory can be moved or copied without rewriting the index.

The manual sequence below remains the debugging path and is also the contract that `hfe run` orchestrates.

1. Prepare the run:

   ```bash
   hfe prepare --image <absolute-image-path> --run-dir outputs/<image-stem>/work
   ```

2. Open the original image with `view_image` and read `evidence.json` for exact canvas size. In host mode, `model/requests/*.json` is the authoritative model request package; do not rely on a separate reference document path.

3. Run required SAM3 icon detection:

   ```bash
   hfe segment-icons --run-dir outputs/<image-stem>/work --prompts icon
   ```

   This produces SAM icon candidates that are folded into `candidates.json` by `hfe summarize-candidates`. Missing SAM3 detection is a hard workflow error. If `hfe segment-icons` fails because SAM3 model files or runtime assets are missing, stop and report the missing paths; do not hand-write empty candidate JSON or continue to `hfe apply`.
   Missing `sam_icon_crops.json` is a hard compatibility signal for an incomplete SAM3 icon stage; rerun `hfe segment-icons` and `hfe summarize-candidates` instead of fabricating icon candidates.

4. Run full-image OCR text candidate detection:

   ```bash
   hfe detect-text --run-dir outputs/<image-stem>/work
   ```

   This produces OCR text spans that are folded into `candidates.json` by `hfe summarize-candidates`. Treat OCR as an evidence layer for `expert_response.json`; do not automatically convert every OCR result into SVG text. Text inside icon/logo bboxes and tiny numeric OCR candidates are suppressed from normal label review by default.

5. Run arrow/line/connector candidate detection:

   ```bash
   hfe detect-arrows --run-dir outputs/<image-stem>/work
   ```

   This produces arrow candidates and mask artifacts. Default SAM3 prompt threshold is `0.40`. `hfe summarize-candidates` folds candidate metadata into `candidates.json`, keeps required clean masks, and writes `arrows/arrow_contact_sheet.png`. The reconstruction model should vectorize every detected arrow and every visible missed arrow; masks are fallback only when a detected ARR mapping is incomplete.

6. Summarize deterministic candidates:

   ```bash
   hfe summarize-candidates --run-dir outputs/<image-stem>/work
   ```

   This writes `candidates.json` and `candidate_reference.png` for the fixed model stages. `candidate_summary` is not written as a separate file; it is dynamically generated from `candidates.json` inside `model/requests/*.json`. `candidate_reference.png` is the primary visual candidate reference for VLM use; short labels `I###` / `A###` map to the embedded `candidate_summary.reference_label`. Ordinary OCR text stays in JSON to avoid covering the figure; `T###` is only drawn for text-risk conflicts.

7. Write `outputs/<image-stem>/work/expert_response.json` or `outputs/<image-stem>/work/model/responses/reconstruct_draft.json`.

   - Keep text, simple shapes, arrows, tables, axes, formulas, and panels editable when they can be faithfully redrawn.
   - Use raster `crop` or `crop_nobg` assets for icons, logos, pictograms, screenshots, dense plots, miniature diagrams, and other high-entropy local units.
   - SVG image hrefs must use `assets/<box_id>.png`; `hfe apply` creates those files from element bboxes.
   - Small icons, logos, pictograms, document symbols, UI glyphs, avatars, badges, miniature diagrams, and complex local graphics should normally be raster `crop` / `crop_nobg` assets.
   - Use SVG only for broad structure: text, panels, arrows, connectors, borders, table lines, and simple primitive geometry.
   - Do not redraw recognized SAM3 icon candidates as SVG. If SAM3 missed an icon, add it as `crop` or `crop_nobg`; do not convert missed icons to `svg_self_draw`.
   - Use `source_candidate_ids: ["TXT_###"]` when a text element is based on OCR evidence from `candidates.json`.
   - For every detected arrow, use `kind: "arrow"`, `asset_strategy: "svg_self_draw"`, and `source_candidate_ids: ["ARR_###"]`; put the same ARR id and box id on one logical SVG element/group using `data-arrow-candidate-id` and `data-box-id`.
   - For arrows visible in the original but absent from candidates, use stable `AI_ARROW_###` box ids with `source_candidate_ids: []`.
   - `hfe apply` keeps complete model SVG mappings and uses the clean-mask `crop_nobg` asset only when either the analysis reference or SVG data attribute is missing.
   - Follow `prompts/reconstruct_draft.md`: output JSON only, use schema `happyfigure.edit.expert_response.v1`, and do not redraw SAM icons as SVG.

8. Apply and review:

   ```bash
   hfe apply \
     --run-dir outputs/<image-stem>/work \
     --response outputs/<image-stem>/work/expert_response.json
   ```

   Review the original image, regenerated `element_overlay.png`, `rendered.png`, `diff.png`, and `quality_report.json`. Use `hfe status --run-dir outputs/<image-stem>/work` for the dynamic quality summary. Inspect `granularity_warnings`, `declared_region_review`, and `unassigned_diff_regions` before relying on global pixel-diff scores. Re-run `hfe apply` after each expert response update.
   If model revision is needed, follow `prompts/visual_revision.md` and write a complete replacement `expert_response.json`, not a patch.

9. Optional non-SAM3 crop review:

   ```bash
   hfe asset-review --run-dir outputs/<image-stem>/work --prepare
   hfe asset-review \
     --run-dir outputs/<image-stem>/work \
     --decisions outputs/<image-stem>/work/asset_ai_decisions.json
   ```

   Use Asset Review only as debugging for non-SAM3 crop assets. Do not use it as a required gate for SAM3 icons. `--prepare` writes `asset_review_top10_contact.png` and `asset_ai_review_request.json`; the reviewed decisions are written to `asset_ai_review.json`. The contact sheet should show only the candidate number, `box_id`, and visual comparison panels. Use these verdicts only for crop-integrity debugging:
   - `actual_clipped`: the visible asset is cut off
   - `over_includes_text`: a label or other readable text is inside the asset
   - `over_includes_neighbor`: a nearby line, arrow, border, icon, or panel fragment is inside the asset
   - `acceptable_crop`: the asset is visually complete

10. Package only after SVG review is acceptable:

   ```bash
   hfe package --run-dir outputs/<image-stem>/work --out-dir outputs/<image-stem>/delivery
   ```

   This writes final `output.pptx`, keeps canonical `output.svg` in work unchanged, writes `output.figma.svg`, and keeps report dependencies under `delivery/report/`.

## Mainline Boundaries

Use `hfe` commands for normal reconstruction and delivery. The legacy `scripts/*.py` entrypoints are compatibility wrappers only.

Do not inspect `src/`, `scripts/`, or the packaged `_vendor` converter source during normal reconstruction. Read implementation files only when a command fails or the user asks to debug the tool itself.

Do not describe fallback outputs from `hfe prepare` as final high-quality editable reconstructions.
