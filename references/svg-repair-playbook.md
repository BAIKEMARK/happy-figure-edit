# Pixel-Diff Visual QA & Surgical SVG Repair Playbook

This playbook guides the Agent through locking onto defects detected by `lfs_cli.py qa-diff` and performing **minimal, surgical pure-SVG vector repairs** before exporting the final `.pptx`.

## 1. Reading `diff_heatmap.png` & `defect_tiles.png`

After running `lfs_cli.py qa-diff`, always open **both** `diff_heatmap.png` and `defect_tiles.png` visually:

| Visual Signature in Heatmap | Root Cause | Action |
| :--- | :--- | :--- |
| **Solid bright-red arrow shape** on empty area | Layer-split model dropped an arrow in L4 | Hand-craft a native SVG `<polygon>` / `<path>` arrow using 3× zoomed original crop coordinates. |
| **Red spiderweb / wrong-color cluster** inside a graph box | Layer-split model hallucinated extra edges or wrong colors in L3 | Drop the corrupted raster `<image>` and replace it with clean native SVG `<circle>` + `<line>` primitives. |
| **Red crosshairs / grey boxes** inside a UI window | Layer-split model painted wireframe placeholders inside L2 | Drop the dirty raster `<image>` and replace it with a clean native SVG `<g>` window (`<rect>` frame, titlebar dots, pure-white canvas, sidebar icons). |
| **Double-vision red ghosting** on a text label | Font size, alignment (`start`/`middle`/`end`), or `(x, y)` offset | Adjust `<text>` `x`, `y`, `font-size`, or `text-anchor` using exact `manifest.json` L5 text bounding boxes. |
| **Faint red halo** around text or curves | Cross-engine font rasterization / anti-aliasing. Hotspot detection already tolerates 1px shifts, so a remaining halo means a different font face or a >1px offset | **Do NOT over-patch.** Ignore it if layout and semantics are accurate. |
| **One D-box spanning a whole panel or column** | A long continuous stroke (panel border, swimlane) is offset by >1px and links every hotspot inside it | Fix that panel's `<rect>` position/size first, re-run `qa-diff`, then look at the smaller boxes. |

## 2. Surgical Patch Rules

1. **Preserve what already passes QA**: Keep clean raster sprites (`<image href="..."/>`) for complex high-entropy icons (e.g., stacked document illustrations, stylized pictograms, complex 3D spheres).
2. **Vectorize broken or structural elements**: Always use native SVG `<rect>`, `<circle>`, `<line>`, `<polygon>`, `<text>`/`<tspan>` for panels, arrows, geometric graphs, UI frames, and all text labels.
3. **Keep `patched.svg` as Single Source of Truth**: Every `<rect>`, `<circle>`, `<line>`, `<polygon>`, `<text>`, and `<image>` in `patched.svg` is compiled directly into native editable PowerPoint shapes by `lfs_cli.py export-pptx`.
4. **Verify every repair**: Re-run `lfs_cli.py qa-diff` after editing the SVG and confirm the targeted red hotspots vanish and global/local MAE drops before running `export-pptx`.
5. **Fix obvious AI text typos**: When the original AI-generated diagram contains duplicated or garbled words (e.g. `"Expert Expert"`), fix them cleanly in the SVG `<text>` and document the intentional fix.
