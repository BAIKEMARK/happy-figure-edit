# Reconstruction Workflow

Use this reference after `hfe prepare` and before writing `expert_response.json`.

## Required Inputs

- Open the original image with `view_image` at high detail.
- Read `outputs/<image-stem>_work/evidence.json` for exact canvas width and height.
- Do not use the initial baseline `element_overlay.png` for decomposition when it only shows the full-canvas fallback box.
- Use the original image for visual decomposition; use CLI artifacts for validation and review.

## SAM3, OCR, And Arrow Hints

Run `hfe segment-icons --run-dir outputs/<image-stem>_work --prompts icon` before `hfe apply`.

- `sam3/sam_icon_crops.json` is required and is merged into `element_analysis.elements` as locked `crop_nobg` image assets.
- If `hfe segment-icons` fails because a required SAM3 model/runtime file is missing, stop the workflow and report the missing path(s). Do not synthesize an empty `sam3/sam_icon_crops.json`, do not reuse stale SAM3 output, and do not proceed to `hfe apply` until the dependency is installed or linked and `hfe segment-icons` succeeds.
- `sam3/sam_icon_text_risks.json` is a RapidOCR local text-boundary hint around SAM3 icon boxes.
- text fully inside an icon/logo remains part of the cropped asset by default.
- Text outside an icon bbox is recorded as nearby context but does not trigger review by itself.
- `text_crosses_icon_boundary` means multi-character text clearly overlaps into the icon bbox; slight edge contact and glyph-like single-character OCR are not enough.
- VLM/agent review should only supplement missed icons or resolve a small number of SAM3/OCR ambiguities.
- If a SAM3 bbox is clearly wrong in the unified overlay, override it by reusing the same `SAM_ICON_###` `box_id`; `hfe apply` records `original_sam3_bbox` and keeps the corrected bbox locked.

Run `hfe detect-text --run-dir outputs/<image-stem>_work` after SAM3 and before writing `expert_response.json`.

- `ocr/text_spans.json` is a full-image RapidOCR candidate layer using `TXT_###` ids.
- OCR is evidence, not an instruction to convert every detected string into SVG text.
- Cite OCR evidence with `source_candidate_ids: ["TXT_###"]` on text elements when useful.
- `inside_icon_or_logo` means the OCR text falls inside a SAM3 icon/logo bbox and remains part of the cropped asset by default.
- `icon_boundary_text_conflict` means OCR text crosses an icon bbox boundary and should be checked in `element_overlay.png` / `quality_summary.txt`. During `hfe apply`, matching `SAM_ICON_###` assets are conservatively cleaned by making the boundary text box transparent. The cleanup box keeps the crop-edge side fixed and shrinks inward by 8% along text length and 10% along text height. The audit is written to `text_cleanup_report.json`.
- `tiny_numeric_candidate` is a lightweight suppress rule for short, small numeric OCR spans. It avoids noisy axis/tick prompts without adding chart structure detection. If the number is semantically important, cite the `TXT_###` manually.

Run `hfe detect-arrows --run-dir outputs/<image-stem>_work` after OCR and before `hfe summarize-candidates`.

- `arrows/arrow_candidates.json` is a SAM3 + traditional image processing candidate layer using `ARR_###` ids. The default SAM3 prompt confidence threshold is `0.40`.
- `candidate_reference.png` is the unified pre-model candidate reference image. Its short labels `I###` / `A###` map to `candidate_summary.json.reference_label` and should be used with the real source ids such as `SAM_ICON_###` or `ARR_###`. Ordinary OCR text is kept in JSON to avoid covering the figure; `T###` is only drawn for OCR boundary-conflict risks.
- Current baseline: `hfe apply` auto-merges ARR candidates into locked `kind: "arrow"` / `asset_strategy: "crop_nobg"` elements and inserts mask-backed transparent PNG assets. This is preferred because the real samples showed first-pass vectorization lost arrow length, trajectory, head shape, or stroke appearance.
- The candidate `polyline`, marker, stroke, and width fields remain diagnostic/fallback evidence. They should not be treated as the default rendering path.
- Cite arrow evidence with `source_candidate_ids: ["ARR_###"]` only when the model needs to force, suppress, replace, or explain a specific candidate. A human may still choose explicit `svg_self_draw + ARR_###` as a vector fallback for a simple arrow, but that is not the mainline workflow.
- Candidates that need review are written to `quality_report.arrow_review`; they are review prompts, not hard failures.

## Review Loop

After every `hfe apply`, review:

- Original image
- `element_overlay.png`
- `rendered.png`
- `diff.png`
- `quality_summary.txt`
- `text_cleanup_report.json`
- `crop_repair_report.json`

Inspect `granularity_warnings`, `declared_region_review`, and `unassigned_diff_regions` before global pixel-diff scores. Large text/group/panel bboxes can hide missing icons, card backgrounds, and connectors.

Also inspect `ocr_text_review` in `quality_report.json` / `quality_summary.txt`:

- missing `TXT_###` references are hard failures during `hfe apply`.
- OCR text mismatches are warnings only; OCR may be wrong.
- suppressed OCR spans are not included in normal unreferenced-text prompts.
- OCR text mostly covered by `crop` / `crop_nobg` should usually be split into SVG text unless it is `inside_icon_or_logo`.

Also inspect `arrow_review` in `quality_report.json`:

- missing explicit `ARR_###` references are hard failures during `hfe apply`.
- uncovered arrow candidates may indicate a missed connector or an intentional false-positive suppression.
- failed vectorization is not a mainline failure when the mask-backed asset is usable; draw manually only when the candidate mask cannot be used.

Iterate first on incomplete crops, over-large crops that include neighboring text, missing card backgrounds, wrong graph shapes or links, missing characters, and unmodeled elements. Treat tiny text/icon offsets as acceptable only when readability or meaning does not change.

## Optional Asset Review

Use Asset Review only for non-SAM3 crop debugging:

```bash
hfe asset-review --run-dir outputs/<image-stem>_work --prepare
hfe asset-review --run-dir outputs/<image-stem>_work --decisions outputs/<image-stem>_work/asset_ai_decisions.json
```

The prepare step writes `asset_review_top10_contact.png` and `asset_ai_review_request.json`. The decisions step writes `asset_ai_review.json` and refreshes the quality artifacts.

The contact sheet should show only the candidate number, `box_id`, and visual comparison panels. Inspect only the first 10 candidates in that pass. For every decision, provide `box_id`, `verdict`, `action_required`, `proposed_fix`, `result`, and `reason`.

Use these verdicts:

- `actual_clipped`: the visible asset is cut off.
- `over_includes_text`: a label or other readable text is inside the asset.
- `over_includes_neighbor`: a nearby line, arrow, border, icon, or panel fragment is inside the asset.
- `wrong_strategy`: the element should switch between `crop` and `crop_nobg`, or split into editable SVG plus a crop.
- `acceptable_crop`: the asset is visually complete and does not contain unrelated visible content.
