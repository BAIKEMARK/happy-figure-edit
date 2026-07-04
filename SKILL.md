---
name: happy-figure-edit
description: Convert existing bitmap figures into editable SVG and PPTX. Use when Codex needs to rebuild, vectorize, editabilize, or redraw scientific figures, workflow diagrams, architecture diagrams, AI-generated diagrams, screenshots, or slide-like graphics while preserving dense raster regions such as logos, icons, photos, heatmaps, screenshots, and plots.
---

# Happy Figure Edit

Convert one input image into a faithful, editable `output.svg`, then export `output.pptx` only after the SVG passes review.

You are the reconstruction expert. The runner prepares evidence, validates your JSON, materializes cropped assets, renders diffs, and converts SVG to PPTX. It does not replace your visual judgment.

## Setup Check

Run commands from the directory containing this `SKILL.md`. If `.venv/bin/python` is missing, install once:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
brew install resvg
```

Use `.venv/bin/python` for all scripts. `resvg` is used only for `rendered.png`, `diff.png`, and the pixel-diff section of `quality_report.json`; SVG/PPTX generation still works if it is missing. RapidOCR runs locally as a small text-boundary probe around SAM3 icon boxes; it is not a full-image OCR or icon detector.
By default, `crop_nobg` uses a fast local border-connected foreground mask. ModelScope RMBG-2.0 ONNX is optional for higher-quality icon background removal. Install it with `.venv/bin/python scripts/setup_rmbg.py`, then set `HFE_ENABLE_RMBG=1` for runs that should use RMBG. When `HFE_ENABLE_RMBG=1`, missing model, missing runtime dependency, or failed RMBG inference is a hard `apply-response` error. Set `HFE_RMBG_MODEL_PATH` only when using an existing local ModelScope RMBG-2.0 ONNX file.

## Main Workflow

All normal outputs must stay under the skill directory:

- Work directory: `outputs/<image-stem>_work`
- Delivery directory: `outputs/<image-stem>`

Do not write reconstruction outputs to `/tmp`, `~/Documents`, or the caller's
current working directory unless the user explicitly asks for that path.

Execution discipline:

- Keep the shell working directory at the directory containing this `SKILL.md` for every runner command.
- Do not `cd` into `outputs/<image-stem>_work` and then repair relative paths by trial and error.
- Use only `.venv/bin/python scripts/run_expert_mvp.py ...` and `.venv/bin/python scripts/sam_segment.py ...` from the skill root for normal commands.
- Do not inspect `scripts/`, `_vendor/`, or converter source during a normal reconstruction. Read source code only when a runner command fails or the user asks to debug the skill itself.
- If a temporary helper script is useful for writing `expert_response.json`, put it under `outputs/<image-stem>_work/`, but execute it from the skill root, for example `.venv/bin/python outputs/<image-stem>_work/build_expert_response.py`. Do not package helper scripts as deliverables.

1. Prepare a run directory:

   ```bash
   .venv/bin/python scripts/run_expert_mvp.py \
     --image <absolute-image-path> \
     --out-dir outputs/<image-stem>_work
   ```

   This writes `evidence.json`, a conservative baseline `element_analysis.json`, fallback `output.svg`, `report.html`, `quality_report.json`, and `quality_summary.txt`. It also writes a baseline `element_overlay.png`, but that overlay usually contains only the full-canvas fallback box and is not useful for visual decomposition. It does not generate PPTX during preparation.

2. Read the required inputs before writing anything:

   - Open the original image with `view_image` at high detail.
   - Read `outputs/<image-stem>_work/evidence.json` for exact canvas width and height.
   - Read `prompts/expert_structure.md` for element decomposition and asset strategy rules.
   - Read `prompts/expert_svg.md` for SVG constraints.
   - Do not open the initial baseline `element_overlay.png` when it only shows the conservative full-canvas fallback. Use the original image for decomposition.
   - Do not read runner or converter implementation files unless the normal workflow errors.

3. Run required SAM3 icon detection:

   ```bash
   .venv/bin/python scripts/sam_segment.py \
     --image <absolute-image-path> \
     --out-dir outputs/<image-stem>_work/sam3 \
     --prompts icon
   ```

   This must write `outputs/<image-stem>_work/sam3/sam_icon_crops.json` before
   `apply-response`. It also writes `sam_icon_text_risks.json`, a local RapidOCR
   probe that records nearby text and only flags text crossing SAM3 icon boxes; it must not
   mutate SAM3 bboxes or replace visual review. If SAM3 finds no icon candidates,
   `sam_icon_crops.json` should still exist with an empty `elements` list.
   Missing `sam_icon_crops.json` is a hard workflow error, not an optional
   shortcut. Use `--skip-ocr-label-check` only for debugging OCR setup.

4. Decompose the figure with agent/VLM visual review:

   - Identify titles, labels, section containers, panels, tables, axes, nodes, arrows, legends, callouts, icons, logos, screenshots, photos, heatmaps, and dense plots.
   - Follow `prompts/expert_structure.md` as the single source of truth for `svg_self_draw` vs raster asset decisions.
   - Split complex visual glyphs, miniature diagrams, screenshots, dense plots, and other high-entropy local units into their own `crop` or `crop_nobg` elements.
   - Required SAM3 `sam_icon_crops.json` is the first-pass icon detector: during `apply-response`, detected icon candidates under `outputs/<image-stem>_work/sam3/sam_icon_crops.json` are merged into `element_analysis.elements` as locked `crop_nobg` image assets and appear in the regenerated `element_overlay.png`. Treat `sam_overlay.png` as a debug artifact, not a normal review gate. Treat `sam_icon_text_risks.json` as a small OCR hint: nearby text outside the bbox is recorded but not a review trigger; text that clearly enters the bbox is marked with `text_crosses_icon_boundary`; slight edge contact is not enough; single-character OCR is treated as glyph-like icon noise unless it is part of continuous text; text fully inside an icon/logo remains part of the cropped asset by default. VLM/agent should only supplement missed icons or resolve a small number of OCR/SAM3 ambiguity flags; supplemental icons must also use `crop` or `crop_nobg`, not `svg_self_draw`. The expert model still decides final boundaries and handles labels/text separately.
   - Estimate each element bbox as integer pixels `[x, y, w, h]` in the original canvas coordinate system.
   - Keep text, simple shapes, arrows, tables, axes, formulas, and panels editable whenever they can be faithfully redrawn.

5. Write `outputs/<image-stem>_work/expert_response.json` using the schema below. The SVG must reference cropped rasters as `assets/<box_id>.png`; `apply-response` creates those files from the element bbox.

6. Apply and review SVG:

   ```bash
   .venv/bin/python scripts/run_expert_mvp.py apply-response \
     --run-dir outputs/<image-stem>_work \
     --response outputs/<image-stem>_work/expert_response.json
   ```

   During `apply-response`, the runner first requires and reads
   `sam3/sam_icon_crops.json`, then materializes assets, validates `output.svg`,
   renders it to `rendered.png`, computes `diff.png`, writes optional Asset
   Review tiles, and performs one deterministic `crop_nobg` boundary repair pass
   only for non-SAM3 crop assets. Locked SAM3 icon bboxes are preserved. It does
   not generate PPTX. Iterate on SVG quality first; PPTX export happens only in
   `package-run` after the final SVG review is acceptable.
   `crop_nobg` uses fast local background removal unless `HFE_ENABLE_RMBG=1` is
   set. With `HFE_ENABLE_RMBG=1`, the local ModelScope RMBG-2.0 ONNX model is
   required; missing model, missing runtime dependency, or failed RMBG inference
   is a hard `apply-response` error.

7. Review the unified overlay and optional diagnostics:

   - Normal AI/VLM review starts from the original image and regenerated `outputs/<image-stem>_work/element_overlay.png`. SAM3 icon boxes are already merged there; do not run a separate SAM overlay review gate. OCR boundary risks are highlighted directly on `element_overlay.png` with `OCR_RISK`; single-character glyph-like OCR remains in JSON only.
   - Read `outputs/<image-stem>_work/sam3/sam_icon_text_risks.json` only as a hint list. Text outside an icon bbox is recorded as `outside_nearby` but does not trigger review by itself; `glyph_like_single_character` means OCR likely read an icon stroke as one character; `text_crosses_icon_boundary` means a multi-character text box clearly overlaps into the bbox, not merely touches the edge. No OCR observation changes a bbox by itself.
   - Use VLM only for a small number of ambiguous cases: missed icons, several SAM3 fragments that look like one logo, visibly bad SAM3 bboxes, or OCR text-risk rows where it is unclear whether text belongs inside the logo/icon or is an external label.
   - If a SAM3 bbox is clearly wrong in the unified overlay, the agent/VLM may override it by writing an element with the same `SAM_ICON_###` `box_id` and a corrected `bbox` in `expert_response.json`. `apply-response` treats that as `source="sam3_ai_review"`, records `original_sam3_bbox`, and keeps the corrected bbox locked from automatic crop repair.
   - Asset Review is optional debugging for non-SAM3 crops drawn by the expert/VLM. Do not use `asset-ai-review` as a required gate for SAM3 icons, and do not use its algorithmic ranking to reject or resize locked SAM3 bboxes.
   - If you choose to inspect non-SAM3 crops with Asset Review, treat the runner output as a shortlist of crops to inspect, not as final proof that every listed crop is wrong.
   - Prepare one batched AI/VLM review packet instead of reviewing assets one by one:

     ```bash
     .venv/bin/python scripts/run_expert_mvp.py asset-ai-review \
       --run-dir outputs/<image-stem>_work \
       --prepare
     ```

     This writes `asset_review_top10_contact.png` and `asset_ai_review_request.json`. The contact sheet should show only the candidate number, `box_id`, and visual comparison panels; keep bbox, risk sides, and algorithmic suggestions in the request JSON so they do not distract visual judgment. Give the contact sheet to AI/VLM as one batch and request exactly one structured decision per listed candidate.
   - Open the original image and `outputs/<image-stem>_work/asset_review_top10_contact.png` before acting on Asset Review output. Check every non-SAM3 candidate edge by edge: left, right, top, bottom. If any visible part of an icon, document glyph, pictogram, thumbnail, UI detail, person, magnifier, or network node is cut by the crop edge, mark it `actual_clipped`.
   - Inspect only the first 10 `asset_integrity_review` rows and their contact-sheet labels. Ignore lower-ranked asset candidates in that pass so a fixed batch does not reveal an endless next batch.
   - For every top-10 asset candidate, the AI/VLM decision must state `box_id`, `verdict`, `action_required`, `proposed_fix`, `result`, and `reason`. Use these verdicts and fixes:
     - `actual_clipped`: the visible asset is cut off. Expand the bbox on the clipped side and re-run `apply-response`.
     - `over_includes_text`: a label or other readable text is inside the asset. Shrink the bbox to exclude the text, or split the label into editable SVG text outside the asset.
     - `over_includes_neighbor`: a nearby line, arrow, border, icon, or panel fragment is inside the asset. Shrink the bbox or split that neighboring element into its own SVG/crop element.
     - `wrong_strategy`: the element should be `crop` instead of `crop_nobg`, or should be split into an editable SVG container plus a foreground crop.
     - `acceptable_crop`: the asset is visually complete and does not contain unrelated visible content. Do not change the bbox.
   - Write those AI/VLM decisions to a local JSON file, then run:

     ```bash
     .venv/bin/python scripts/run_expert_mvp.py asset-ai-review \
       --run-dir outputs/<image-stem>_work \
       --decisions outputs/<image-stem>_work/asset_ai_decisions.json
     ```

     This validates exactly the top 10 candidates, writes `asset_ai_review.json`, and refreshes `quality_summary.txt`, `quality_report.json`, and `report.html` with each candidate's judgment, modification plan, and result.
   - Act only on `asset_action_required` when you deliberately ran Asset Review. Do not treat raw `asset_integrity_review` candidates, missing `asset_ai_review.json`, or missing Asset Review output as decisions.
   - For recognized small icons, logos, pictograms, document symbols, UI glyphs, avatars, badges, thumbnails, and complex small diagrams, prefer screenshot assets. Do not convert recognized icons into editable SVG to avoid crop/crop_nobg boundary problems.
   - If an icon crop is incomplete or contains a label, fix the bbox or switch between `crop` and `crop_nobg`; keep the icon screenshot complete, tight, and as label-free as possible, then split labels into editable SVG text.
   - Open the original image, regenerated `outputs/<image-stem>_work/element_overlay.png`, `outputs/<image-stem>_work/rendered.png`, and `outputs/<image-stem>_work/diff.png`.
   - Read `outputs/<image-stem>_work/quality_summary.txt` for overall visual confirmation. Use `quality_report.json` only when the summary is not enough.
   - Then inspect `granularity_warnings`, `declared_region_review`, and `unassigned_diff_regions` before global pixel diff scores. Large `text`/`group`/`panel` bboxes can hide missing icons, missing card backgrounds, and wrong connectors.
   - Iterate first on incomplete crops, over-large crops that include neighboring text, missing card backgrounds, wrong graph shapes/links, missing characters, and unmodeled elements. Treat tiny text/icon offsets as acceptable only when readability or meaning does not change.
   - Read `outputs/<image-stem>_work/crop_repair_report.json`; accept applied repairs for non-SAM3 crops unless AI/VLM review shows overreach before changing bbox or strategy. SAM3 entries listed as skipped were preserved intentionally.
   - Re-run `apply-response` from the skill root after each `expert_response.json` update. Do not run commands from inside the work directory.
   - Offline eval can be used while developing this skill, but normal runs must not require known answers or user-provided labels. Never present a replay of user feedback as autonomous AI/VLM validation.

8. Package the run for delivery instead of copying selected files ad hoc:

   ```bash
   .venv/bin/python scripts/run_expert_mvp.py package-run \
     --run-dir outputs/<image-stem>_work \
     --out-dir outputs/<image-stem>
   ```

   This generates the final `output.pptx` from the reviewed `output.svg`, then
   preserves the canonical filenames used by `report.html`: `output.svg`,
   `output.pptx`, `element_overlay.png`, `rendered.png`, `diff.png`,
   `quality_summary.txt`, `quality_report.json`, optional `asset_ai_review.json`,
   `crop_repair_report.json`, `run_status.json`, `asset_review_tiles/`, and
   `assets/`. It also derives a Figma
   delivery under `figma/`: `figma/output.figma.svg` embeds `assets/*` as
   base64 data URIs so it can be dragged into Figma, and
   `figma/figma_payload.json` bundles the canonical SVG, element analysis, and
   base64 assets for a future importer plugin. The canonical `output.svg`
   keeps its relative `assets/<box_id>.png` hrefs and is not modified. Do not
   create renamed copies of `output.svg` or `output.pptx` unless the user
   explicitly asks for duplicate filenames.

## Asset Strategy Rules

Use `prompts/expert_structure.md` as the canonical asset strategy guide. Keep these workflow-level guardrails in mind:

1. Choose exactly one strategy per element: `svg_self_draw`, `crop`, or `crop_nobg`.
2. Prefer editable SVG only when the element can be faithfully redrawn with simple primitives.
3. Use raster assets for complex visual glyphs, miniature embedded diagrams, screenshot-like thumbnails, dense plots, and any local unit where visual fidelity matters more than editability.
4. Small icons, logos, pictograms, document symbols, UI glyphs, avatars, badges, thumbnails, and complex small diagrams default to screenshot assets; SVG is for large structures such as borders, panels, arrows, connector lines, dividers, table lines, label text, and very simple circles, rectangles, or base polygons.
5. SAM3-recognized icons are locked cropped assets by default. Do not use asset-review ranking, automatic crop repair, or VLM restatement to reject or resize them. Change a SAM3 bbox only when the unified overlay shows a clear visual error; use the same `SAM_ICON_###` id so `apply-response` records an AI/VLM-reviewed override.
6. Do not convert recognized icons into editable SVG to avoid `crop_nobg` expanding into labels. If a non-SAM3 crop is wrong, fix the bbox or switch between `crop` and `crop_nobg`; keep labels as separate editable SVG text.
7. Do not use one giant `text`, `group`, `connector`, or panel bbox to cover many internal labels/icons; split by semantic element so review artifacts can expose missing pieces.
8. Do not make one crop larger than 75% of the canvas; keep decomposing the figure.

## expert_response.json Contract

The response must validate against `happyfigure.edit.expert_response.v1`:

```json
{
  "schema": "happyfigure.edit.expert_response.v1",
  "element_analysis": {
    "schema": "happyfigure.edit.element_analysis.v1",
    "source": "skill_expert_agent",
    "canvas": {"width": 1376, "height": 768},
    "strategy_summary": "Short decomposition summary.",
    "elements": [
      {
        "box_id": "T001",
        "source_candidate_ids": ["T001"],
        "bbox": [10, 20, 120, 32],
        "kind": "text",
        "asset_strategy": "svg_self_draw",
        "confidence": "high",
        "reason": "Readable title redrawn as editable SVG text.",
        "evidence": ["Visible title at top left."]
      }
    ],
    "review": {"status": "none", "notable_adjustments": []}
  },
  "svg": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"1376\" height=\"768\" viewBox=\"0 0 1376 768\">...</svg>",
  "notes": ["Short implementation notes."]
}
```

Validation constraints:

- `canvas.width` and `canvas.height` must match `evidence.json`.
- Every `bbox` must be four integers inside the canvas.
- Every element must use one of `svg_self_draw`, `crop`, or `crop_nobg`.
- SVG root `width`, `height`, and `viewBox` must match the canvas.
- SVG must not contain `file://`, `data:`, `base64`, external URLs, `<style>`, `<filter>`, `<mask>`, `<clipPath>`, `<foreignObject>`, `<textPath>`, `<symbol>`, or `<use>`.
- Raster `<image>` href values must be relative `assets/<box_id>.png` paths.

## Mainline Boundaries

Use only `scripts/run_expert_mvp.py`, `scripts/sam_segment.py`, `scripts/run_expert_mvp.py apply-response`, `scripts/run_expert_mvp.py asset-ai-review`, and `scripts/run_expert_mvp.py package-run` for normal reconstruction and delivery.

Do not describe fallback outputs as final high-quality editable reconstructions.
