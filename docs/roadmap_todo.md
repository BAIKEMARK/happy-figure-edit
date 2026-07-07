# HFE Roadmap TODO

This file records follow-up ideas learned from comparing HFE with local Edit-Banana and AutoFigure-Edit. These are not current runtime rules.

## Immediate Consistency

- [ ] Keep arrow docs, prompts, and runtime contracts aligned with the current baseline: SAM3 `ARR_###` candidates are preserved as mask-backed `crop_nobg` assets by default; vector geometry is diagnostic/fallback only.
- [ ] Add a regression check that fails if public prompts or references again describe ARR auto-merge as the default SVG `<line>` / `<polyline>` path.

## Candidate Guidance

- [ ] Add an AutoFigure-style numbered candidate reference image, e.g. `candidate_reference.png`, that overlays SAM icons, OCR text spans, and arrow candidates with stable IDs for model stages.
- [ ] Include that reference image in `agent_requests/reconstruct_draft.json` so VLMs can map visual regions to `SAM_ICON_###`, `TXT_###`, and `ARR_###` more reliably than from JSON alone.
- [ ] Keep HFE schema-first: the model should still output `expert_response.json`, not directly mutate files or bypass `hfe apply`.

## Model Provider Runtime

- [ ] Split provider config into explicit wire APIs: `responses`, `chat_completions`, and future provider-specific adapters.
- [ ] Add clearer `.env.example` defaults for base URL, model, timeout, retries, and image compression limits.
- [ ] Improve error reporting for relay APIs by recording request URL shape, response content type, status code, retry count, and extracted response fields without logging secrets.

## Deployment And Setup

- [ ] Add `uv.lock` or another reproducible dependency lock once the dependency set stabilizes.
- [ ] Add Docker/Docker Compose for a one-command local product demo, using persistent `outputs/`, model cache, and `.env`.
- [ ] Keep `hfe doctor` as the single health check and expose it through any future service/UI.

## SAM/RMBG Service Layer

- [ ] Evaluate an Edit-Banana-style long-running SAM3 service so repeated `segment-icons` / `detect-arrows` calls do not reload the model.
- [ ] Consider a small local service pool with health checks, one model per process, and optional round-robin routing.
- [ ] Keep CLI behavior working without the service; service mode should be an optimization, not a hard requirement.

## OCR Text Restoration

- [ ] Prototype an optional OCR-to-editable-text pass for obvious labels, using current `TXT_###` spans plus font size/color estimation.
- [ ] Do not default to converting all OCR spans to SVG text; require suppression rules for icon/logo internals, tiny numerics, and low-confidence spans.
- [ ] Investigate formula-specific handling only after real target samples show formula OCR is a recurring problem.

## Frontend Product Surface

- [ ] Build a lightweight FastAPI or similar backend around `hfe run`, `run_manifest.json`, and `artifacts_index.json`.
- [ ] Add a UI that shows each workflow stage, logs, candidate overlays, rendered/diff images, output files, and history.
- [ ] Add editing flows for `expert_response.json`, element bboxes, asset choices, and final SVG before packaging.
- [ ] Reuse HFE artifacts rather than inventing a separate frontend state format.

## Licensing And Code Reuse

- [ ] Treat AutoFigure-Edit code as easier to reuse from a license perspective because the local copy uses MIT.
- [ ] Treat Edit-Banana as idea/reference material unless licensing is resolved; the local README claims Apache-2.0 but `LICENSE` is AGPL-3.0.
- [ ] Prefer reimplementation of concepts over direct source copying when the target architecture differs from HFE.
