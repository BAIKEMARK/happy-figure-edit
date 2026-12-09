---
name: happy-figure-edit
description: >-
  Turn layered AI-generated scientific or architecture diagrams (e.g. from Nano Banana 3
  or Qwen-Image-Layered) into editable SVG and PowerPoint (.pptx) decks: an automatic Level-1
  assembly where every decoupled component (including nested panels) is a movable piece, then
  on-demand Level-2 upgrades to native text/shapes, verified by resvg pixel-diff QA—plus optional
  studio-grade 3D Snowfall / Layer-Stack / Component-Cascade videos and interactive HTML viewers.
  Also supplies 5-layer decomposition prompt templates when starting from a single flat image.
---

# Happy Figure Edit (v2.0)

## Overview

`happy-figure-edit` solves the #1 pain point of AI-generated academic mechanisms and system architecture diagrams: they look great as flat bitmaps, yet cannot be edited in PowerPoint or showcased in 3D.

Instead of fragile single-pass image-to-PPTX guessing, this skill executes a **6-stage closed loop**:

1. **Layer Acquisition (Dual Entry)**: Accept pre-split transparent layers directly, or guide the user with tailored 5-layer decomposition prompts (`references/layer-split-prompts.md`).
2. **Integrity Check (`inspect`)**: Verify identical dimensions and genuine alpha channels; composite layers into `recomposited.png` and measure MAE/RMS against the original.
3. **Component Decoupling (`decouple`)**: Split the base layer into nested container panels (fill/stroke colours, parent links, independent sprites) and each foreground layer via connected components into transparent sprites (`manifest.json`). Text components are pixel bboxes of the text layer—neighbouring words/lines may share one sprite, and there is no OCR.
3b. **Level-1 Assembly (`draft-svg`)**: Auto-assemble every component into `figure_v1.svg` as a movable `<image>`—no hand-writing.
4. **Pixel-by-Pixel Visual QA (`qa-diff`)**: Render the canonical SVG with `resvg`, compute global and per-component pixel diffs, and generate `diff_heatmap.png` + zoomed 3-column `defect_tiles.png`.
5. **Surgical SVG Repair**: Visually inspect `diff_heatmap.png` and `defect_tiles.png` following `references/svg-repair-playbook.md`, then patch ONLY the defective components (missing arrows, corrupted graphs, dirty UI wireframes, drifted text) with hand-crafted native SVG vectors and re-verify via `qa-diff`.
6. **Delivery (`export-pptx` + `render-3d-video` / `render-3d-viewer`)**: Compile the QA-passed SVG directly into `.pptx` (Single Source of Truth): native SVG primitives become editable PowerPoint shapes/text, remaining `<image>` elements become movable pictures, and anything unsupported is reported as a warning. Optionally render a **16:9 1080p 60fps 3D video** in **Snowfall** (default), **Layer-Stack** or **Component-Cascade ("构件串型")** mode.

## Dependencies

- **Python runtime**: `uv` (automatically provisions `pillow`, `numpy`, `python-pptx` from `pyproject.toml`).
- **System binaries** (optional per stage, fail loudly with install guidance if missing):
  - `resvg` (`brew install resvg` or `cargo install resvg`) — required for `qa-diff` and for `render-3d-video --svg` (`snowfall` / `components`).
  - `ffmpeg` (`brew install ffmpeg`) — required for `render-3d-video` MP4/GIF rendering.

## Quick Start

Always run CLI commands from the skill root directory using `uv run`:

```bash
# 1. Verify layers & recomposite
uv run python scripts/lfs_cli.py inspect \
  --original path/to/original.jpg \
  --layers l1.webp l2.webp l3.webp l4.webp l5.webp \
  --output work/inspect

# 2. Decouple all layers into sprites + manifest.json
uv run python scripts/lfs_cli.py decouple \
  --layers l1.webp l2.webp l3.webp l4.webp l5.webp \
  --roles base icons graphs arrows text \
  --output work/decouple

# 3. Auto-assemble a Level-1 SVG (every component a movable <image>; no hand-writing)
uv run python scripts/lfs_cli.py draft-svg \
  --manifest work/decouple/manifest.json \
  --output work/figure_v1.svg

# 3b. Run pixel-by-pixel QA (re-run after every Level-2 upgrade)
uv run python scripts/lfs_cli.py qa-diff \
  --original path/to/original.jpg \
  --svg work/figure_v1.svg \
  --manifest work/decouple/manifest.json \
  --output work/qa_v1

# 4. Visually inspect work/qa_v1/diff_heatmap.png & defect_tiles.png,
#    patch defects in work/figure_patched.svg, re-run qa-diff to confirm fix, then export PPTX:
uv run python scripts/lfs_cli.py export-pptx \
  --svg work/figure_patched.svg \
  --output delivery/editable_figure.pptx

# 5. Optional: Render 16:9 Component-Cascade ("构件串型") 3D exploded video
uv run python scripts/lfs_cli.py render-3d-video \
  --mode components \
  --svg work/figure_patched.svg \
  --theme light \
  --output delivery/component_cascade_3d.mp4 \
  --gif delivery/component_cascade_3d.gif
```

## Utility Scripts (`scripts/lfs_cli.py`)

Every subcommand writes structured outputs to `--output` and prints only concise status lines to stdout.

| Subcommand | Required Flags | Purpose |
| :--- | :--- | :--- |
| `inspect` | `--layers ... --output <dir>` (`--original` optional) | Check dimensions/alpha, save `recomposited.png` & `inspect_report.json` |
| `decouple` | `--layers ... --output <dir>` (`--roles`, `--original` optional) | Nested base-panel splitting (fill/stroke/parent + sprites) and connected-component sprites cut by each component's own mask; layers without alpha get their white background keyed out (pass `--original` so enclosed white object fills stay opaque while letter counters / ring holes stay transparent) |
| `draft-svg` | `--manifest <manifest.json> --output <file.svg>` | Auto-assemble a Level-1 SVG: canvas `<rect>`, then every base panel (parents before children) and every foreground component as a movable base64 `<image>` with its manifest `id`, grouped by `data-layer` |
| `qa-diff` | `--original <img > --svg <svg> --output <dir>` | Render via `resvg`, produce `diff_heatmap.png`, `defect_tiles.png`, `quality_report.json` |
| `export-pptx` | `--svg <svg> --output <file.pptx>` (`--qa-image` optional) | Compile SVG `<rect>/<circle>/<ellipse>/<line>/<polygon>/<polyline>/<path>/<text>/<image>` into `.pptx` (honours `<g>` inheritance, `style=""`, `translate()`; arcs and other transforms are skipped with a warning) |
| `render-3d-video` | `--mode snowfall\|components\|layers --output <file.mp4>` | Render 16:9 1080p 60fps Light/Dark studio 3D video (+ `--preview-only` / `--gif`). `snowfall` (default) needs `--svg`; `components` takes `--svg` or `--layers`; `layers` needs `--layers` |
| `render-3d-viewer` | `--layers ... --output <file.html>` | Generate zero-dependency interactive 3D HTML viewer |

## Workflow Protocol for Agents

1. **Dynamic Domain-Agnostic Layer Definition (Never Hardcode a Single Domain)**:
   - Always inspect the input image first and define **3–6 layers** based on **Universal Visual Grammar** (`backdrop/containers` → optional `regions/fields` → `objects/entities` → `flows/relations` → `annotations/text`) using terminology from the user's actual domain (biology, chemistry, hardware, UI, posters, or system architecture). See `references/layer-split-prompts.md`.
   - If the user only uploaded a single flat image, adapt the template to their exact diagram and return/run the tailored split prompts.
2. **Once layers are present**: Run `inspect` and `decouple` first. Read `inspect_report.json` and `manifest.json` before building the SVG.
3. **Level 1 — auto-assemble (`draft-svg`, always do this first)**: Run `draft-svg` to get `figure_v1.svg` with zero hand-writing. Every component is a movable `<image>` whose `id` matches `manifest.json`; this is already a valid deliverable (`export-pptx` → PPTX with draggable pieces, `render-3d-video --mode components --svg`). Ask the user which parts they actually need to edit before upgrading anything.
4. **Level 2 — upgrade on demand (only what the user wants to edit)**: Replace individual `<image id="...">` elements in place with native primitives; leave every other `<image>` untouched:
   - Native SVG `<rect>` for containers/panels with exact RGB colors from `manifest.json`.
   - Native SVG `<text>`/`<tspan>` for labels the user wants to retype, aligned to that text component's bbox.
   - Native `<line>`/`<polygon>` for arrows or connectors that need restyling or were dropped by the layer-split model.
   - Keep the top-level grouping `<g data-layer="1" data-label="..." data-cascade="plane|cards">` (or universal ID prefixes `P*`, `I*`, `G*`, `A*`, `T*`) so `render-3d-video --mode components` works seamlessly on **any** diagram type without domain assumptions.
5. **Run `qa-diff` & visually inspect**: Open `diff_heatmap.png` and `defect_tiles.png`. Follow `references/svg-repair-playbook.md` to lock onto true defects (missing arrows, corrupted graphs, dirty UI windows, shifted text). A pure Level-1 SVG should score about the same MAE as `recomposited.png` in `inspect`; new hotspots after a Level-2 upgrade point at the replaced elements.
6. **Apply surgical SVG patches & verify**: Replace broken rasters with clean native SVG primitives (`<polygon>`, `<circle>`, `<line>`, `<rect>`), re-run `qa-diff` to verify the red hotspots disappear, then run `export-pptx` directly from the verified SVG.
7. **Showcase rendering (when requested)**: Always test with `--preview-only` first and visually verify framing/contrast before rendering a full 60fps MP4. `--mode components` works with **either** `--svg` (using repaired vectors) **or** directly with `--layers` (auto-decoupling intermediate layers into floating 3D component cards for any image type).

## Common Mistakes

- **Dark studio background with white-canvas academic diagrams**: Black typography and pastel fills look muddy on pitch-black backgrounds. Default to `--theme light` for scientific/architecture figures; use `--theme dark` for dark illustrations or photography.
- **Over-patching anti-aliasing noise**: A faint 1px red outline on `diff_heatmap.png` is normal font rendering variance. Only patch real structural defects (solid red shapes, missing arrows, corrupted graphs, obviously offset labels).
- **Forgetting relative asset paths in SVG**: Embed `<image>` sprites as base64 data URIs in the final `patched.svg` so the file renders identically in `resvg`, browsers, Figma, and `export-pptx` regardless of working directory.
