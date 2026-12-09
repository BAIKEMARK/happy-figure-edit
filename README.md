# Happy Figure Edit (v2.0)

> **Turn layered AI-generated scientific & architecture diagrams into editable SVG/PPTX decks (movable pieces automatically, native shapes & text on demand) and 3D Snowfall / Component-Cascade studio videos.**
>
> **将 AI 多图层学术机理图 / 系统架构图（Nano Banana 3、Qwen-Image-Layered 等）一键解耦、逐像素质检、SVG 外科修补，导出可编辑 SVG / PPTX（构件自动可拖动，按需升级为原生形状与文字），并渲染「全构件 3D 雪花飘落汇聚」短视频。**

<p align="center">
  <img src="examples/docs2kg/docs2kg_snowfall_assembly.gif" alt="3D Snowfall Assembly — 106 Independent Editable Elements" width="100%"/>
  <br/>
  <sub><b>106 truly independent native elements</b> (20 containers, 16 icons/UI windows, 4 graphs, 17 flow arrows, 50 editable text labels) fluttering down in 3D space and converging into a repaired, 100% editable diagram — <a href="examples/docs2kg/docs2kg_snowfall_assembly.mp4">Watch 1080p 60fps MP4</a>.</sub>
</p>

---

## Why Happy Figure Edit v2? / 为什么全面重构为 v2？

> **v1 → v2 架构跃迁**：相比 v1 依赖笨重的 `SAM3 + OCR` 单图硬拆，v2 全面拥抱**原生多图层模型**（Nano Banana 3、Qwen-Image-Layered 等）——零重型模型权重下载，直接以确定性算法 + 逐像素质检 + 两级渐进式 SVG/PPTX 编排打通最后一公里（旧版 v1 代码归档于 `v1-legacy` 分支）。

AI image models can now generate publication-grade academic diagrams and even split them into semantic layers — yet two stubborn problems remain:
1. **Bitmaps aren't editable**: You still can't double-click a label to fix a typo (like `"Expert Expert"`), recolor a module box, or drag an icon in PowerPoint.
2. **Layer-split models still make 5–10% local mistakes**: Dropped short arrows, hallucinated graph edges, or wireframe artifacts inside UI icons.

**Happy Figure Edit v2** bridges the last mile with a deterministic, agent-native closed loop:

```mermaid
flowchart LR
    A["Layered Figure<br/>(L1–L5 Transparent Layers)"] --> B["inspect & decouple<br/>校验通道 + 嵌套容器/连通域自动解耦"]
    B --> B2["draft-svg<br/>一级自动拼装（每个构件可拖动）"]
    B2 --> C["resvg qa-diff<br/>逐像素热力图定位红斑缺陷"]
    C --> D["VLM Visual Lock &<br/>Surgical SVG Patch<br/>手写原生 SVG 精准修补"]
    D --> E["export-pptx<br/>单一事实源编译原生 .pptx"]
    D --> F["render-3d-video<br/>3D 图层叠层 / 构件串型爆炸视频"]
```

### Showcase: Pixel-Diff Visual QA & Surgical SVG Repair / 逐像素质检与 SVG 外科修补

After decoupling, `lfs_cli.py qa-diff` renders the SVG via `resvg` and highlights every single layer-split defect (dropped arrows, hallucinated graph edges, wireframe UI clutter, drifted labels) in bright red so the Agent can lock onto and surgically patch ONLY the broken components with native SVG vectors:

![Pixel-Diff Visual QA & Surgical SVG Repair](examples/docs2kg/pixel_diff_before_after.png)

### Showcase: 3D Snowfall Assembly Storyboard & Deliverables / 分镜与实测成品

![3D Snowfall Assembly Storyboard](examples/docs2kg/docs2kg_snowfall_storyboard.png)

- **Live Example Bundle (`examples/docs2kg/`)**:
  - **1080p 60fps 3D Snowfall Assembly Video (106 Independent Elements)**: [`examples/docs2kg/docs2kg_snowfall_assembly.mp4`](examples/docs2kg/docs2kg_snowfall_assembly.mp4) · [`GIF (5.9 MB)`](examples/docs2kg/docs2kg_snowfall_assembly.gif)
  - **1080p 60fps Component-Cascade 3D Video**: [`examples/docs2kg/docs2kg_component_cascade_3d.mp4`](examples/docs2kg/docs2kg_component_cascade_3d.mp4)
  - **Zero-Dependency Interactive 3D HTML Viewer**: [`examples/docs2kg/docs2kg_viewer_3d.html`](examples/docs2kg/docs2kg_viewer_3d.html)
  - **Repaired Self-Contained SVG**: [`examples/docs2kg/Docs2KG_Patched_v2.svg`](examples/docs2kg/Docs2KG_Patched_v2.svg)
  - **Editable PowerPoint (135 objects: 102 native shapes/text + 33 pictures)**: [`examples/docs2kg/Docs2KG_Editable_v2.pptx`](examples/docs2kg/Docs2KG_Editable_v2.pptx)
  - **Pixel-Diff Before/After Proof**: [`examples/docs2kg/pixel_diff_before_after.png`](examples/docs2kg/pixel_diff_before_after.png)

- **Live Example Bundle — Case 2: Electrochemistry Scientific Mechanism (`examples/water_in_salt/`)**:
  ![Water-in-Salt Component-Cascade 3D Hero Preview](examples/water_in_salt/water_in_salt_component_cascade_3d.png)
  - **1080p 60fps Component-Cascade 3D Video**: [`examples/water_in_salt/water_in_salt_component_cascade_3d.mp4`](examples/water_in_salt/water_in_salt_component_cascade_3d.mp4) · [`GIF`](examples/water_in_salt/water_in_salt_component_cascade_3d.gif)
  - **Zero-Dependency Interactive 3D HTML Viewer**: [`examples/water_in_salt/water_in_salt_viewer_3d.html`](examples/water_in_salt/water_in_salt_viewer_3d.html)
  - **Repaired Self-Contained SVG** (patched missing `Li⁺` ion, missing `H` atom, true subscripts & clean rim): [`examples/water_in_salt/WaterInSalt_Patched_v2.svg`](examples/water_in_salt/WaterInSalt_Patched_v2.svg)
  - **Editable PowerPoint (105 objects: 58 native shapes/text + 47 pictures)**: [`examples/water_in_salt/WaterInSalt_Editable_v2.pptx`](examples/water_in_salt/WaterInSalt_Editable_v2.pptx)
  - **Pixel-Diff Before/After Proof (MAE `8.43/255`)**: [`examples/water_in_salt/pixel_diff_before_after.png`](examples/water_in_salt/pixel_diff_before_after.png)

---

## Installation / 安装

### Use as an Agent Skill (Claude Code / Codex / Antigravity / Gemini CLI)

Clone or link this repository into your agent's skills directory:

```bash
# Claude Code (personal skills directory)
git clone https://github.com/BAIKEMARK/happy-figure-edit.git ~/.claude/skills/happy-figure-edit

# Codex / Antigravity / Gemini CLI (shared agents skills directory)
git clone https://github.com/BAIKEMARK/happy-figure-edit.git ~/.agents/skills/happy-figure-edit
```

### Prerequisites / 环境依赖

- **[`uv`](https://docs.astral.sh/uv/)** (Python dependencies `pillow`, `numpy`, `python-pptx` are managed automatically via `pyproject.toml`)
- **[`resvg`](https://github.com/linebender/resvg)** (for `qa-diff` pixel-by-pixel rendering and `render-3d-video --svg`, i.e. `snowfall` / `components` modes):
  ```bash
  brew install resvg   # macOS
  # or: cargo install resvg
  ```
- **[`ffmpeg`](https://ffmpeg.org/)** (optional, for MP4/GIF video export):
  ```bash
  brew install ffmpeg  # macOS
  ```

---

## CLI Quick Start / 命令行快速上手

```bash
# 1. Verify layers (dimensions, real alpha) and compare recomposite vs original
uv run python scripts/lfs_cli.py inspect \
  --original examples/docs2kg/original.jpg \
  --layers examples/docs2kg/layers/layer1.webp \
           examples/docs2kg/layers/layer2.webp \
           examples/docs2kg/layers/layer3.webp \
           examples/docs2kg/layers/layer4.webp \
           examples/docs2kg/layers/layer5.webp \
  --output out/inspect

# 2. Decouple: nested base panels (fill/stroke/parent) + per-component sprites for every layer
#    (--original is optional; it only matters for layers exported on white instead of transparent)
uv run python scripts/lfs_cli.py decouple \
  --original examples/docs2kg/original.jpg \
  --layers examples/docs2kg/layers/layer1.webp \
           examples/docs2kg/layers/layer2.webp \
           examples/docs2kg/layers/layer3.webp \
           examples/docs2kg/layers/layer4.webp \
           examples/docs2kg/layers/layer5.webp \
  --roles base icons graphs arrows text \
  --output out/decouple

# 2b. Auto-assemble a Level-1 SVG: every component a movable <image>, no hand-writing
#     (upgrade only the parts you want to edit to native <text>/<rect>/<line> afterwards)
uv run python scripts/lfs_cli.py draft-svg \
  --manifest out/decouple/manifest.json \
  --output out/figure_v1.svg

# 3. Run resvg pixel-by-pixel QA heatmap & defect tiles on your SVG
uv run python scripts/lfs_cli.py qa-diff \
  --original examples/docs2kg/original.jpg \
  --svg examples/docs2kg/Docs2KG_Patched_v2.svg \
  --manifest out/decouple/manifest.json \
  --output out/qa

# 4. Compile verified SVG into PowerPoint (native shapes/text stay editable, <image> become movable pictures)
uv run python scripts/lfs_cli.py export-pptx \
  --svg examples/docs2kg/Docs2KG_Patched_v2.svg \
  --qa-image examples/docs2kg/pixel_diff_before_after.png \
  --output out/Docs2KG_Editable.pptx

# 5. Render a 16:9 1080p 60fps 3D Snowfall Assembly video (all 106 elements flutter down & converge!)
#    (Also supports --mode components for 3D cascade, or --mode layers for full layer stack)
uv run python scripts/lfs_cli.py render-3d-video \
  --mode snowfall \
  --svg examples/docs2kg/Docs2KG_Patched_v2.svg \
  --theme light \
  --duration 9.0 \
  --output out/snowfall_assembly.mp4 \
  --gif out/snowfall_assembly.gif

# 6. Or render a zero-dependency interactive 3D HTML viewer
uv run python scripts/lfs_cli.py render-3d-viewer \
  --layers examples/docs2kg/layers/layer1.webp \
           examples/docs2kg/layers/layer2.webp \
           examples/docs2kg/layers/layer3.webp \
           examples/docs2kg/layers/layer4.webp \
           examples/docs2kg/layers/layer5.webp \
  --output out/viewer_3d.html
```

---

## Repository Structure / 目录结构

```text
happy-figure-edit/
├── README.md                       # Bilingual overview & showcase
├── LICENSE                         # MIT License
├── SKILL.md                        # Agent Skill specification
├── pyproject.toml                  # uv dependency manifest
├── references/
│   ├── layer-split-prompts.md      # 5-layer decomposition prompt templates
│   └── svg-repair-playbook.md      # Heatmap reading & surgical SVG repair rules
├── scripts/
│   └── lfs_cli.py                  # Unified 7-command CLI
├── tests/
│   └── smoke_test.py               # End-to-end regression on examples/docs2kg
└── examples/
    ├── docs2kg/                    # End-to-end verified Docs2KG showcase bundle
    └── water_in_salt/              # Electrochemistry mechanism showcase bundle
```

---

## License

MIT © 2026
