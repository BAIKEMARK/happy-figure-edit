# Happy Figure Edit

把位图里的流程图、科研图、截图式图表重建成可编辑的 `SVG` 和 `PPTX`。

这个仓库是一个 Codex Skill。它的核心思路不是直接把整张图截图塞进 PPT，而是让 agent 先读图、拆元素，再把文字、框线、箭头、面板、表格等可编辑部分重绘成 SVG；照片、热图、复杂图标、logo 等不适合矢量重绘的区域会按规则裁切成局部图片资产。

## 适合做什么

- 把论文图、流程图、系统架构图、AI 生成的信息图转成可继续编辑的 SVG/PPTX。
- 保留原图布局、文字、箭头、区域框和视觉层级。
- 对复杂小图标、logo、头像等默认使用截图资产，避免错误地简化成线条图。
- 对照片、截图、热图、纹理、3D 渲染、统计图等密集位图使用 `crop`，保留原始视觉细节。

不适合直接当作通用 OCR、自动排版软件或纯命令行“一键完美重绘”工具。高质量结果依赖 Codex agent 对原图的视觉判断和迭代修正。

## 安装

先选择一种安装位置。

作为 Codex Skill 使用时，建议直接放到 skills 目录:

```bash
mkdir -p ~/.agents/skills
git clone https://github.com/BAIKEMARK/happy-figure-edit.git ~/.agents/skills/happy-figure-edit
cd ~/.agents/skills/happy-figure-edit
```

如果只是普通开发或调试，也可以放在项目目录:

```bash
git clone https://github.com/BAIKEMARK/happy-figure-edit.git
cd happy-figure-edit
```

第一次使用需要创建虚拟环境并安装依赖:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
brew install resvg
```

`resvg` 用于生成 SVG 渲染图和视觉差异报告。如果没有安装 `resvg`，仍然可以生成 `output.svg` 和 `output.pptx`，只是 `quality_report.json` 里的像素差异会标记为不可用。
`crop_nobg` 默认使用快速的本地边缘连通前景 mask。需要更高质量的 icon 去背景时，可以运行 `scripts/setup_rmbg.py` 从 ModelScope 下载 RMBG-2.0 ONNX 到 `.local/drawai_runtime/models/rmbg/model.onnx`，再用 `HFE_ENABLE_RMBG=1` 开启。开启后，如果模型、`onnxruntime` 或推理过程不可用，`apply-response` 会直接失败。已有本地模型时可用 `HFE_RMBG_MODEL_PATH=/path/to/model.onnx` 覆盖。

## 在 Codex 里怎么用

给 Codex 一张图，并明确调用这个 skill:

```text
使用 happy-figure-edit skill，把 /path/to/input.png 重建成可编辑 SVG 和 PPTX。
```

Codex 会按 `SKILL.md` 的流程执行:

1. 读取原图和画布尺寸。
2. 运行脚本生成运行目录、基础证据和保守兜底产物。
3. 必须运行 SAM3 识别 icon 候选，生成 `sam3/sam_icon_crops.json`。
4. 同步生成 `sam3/sam_icon_text_risks.json`，只提示 icon 附近的 OCR 文字边界风险。
5. 由 agent/VLM 结合 SAM3 候选、OCR 风险提示和原图视觉信息拆解元素，写入 `expert_response.json`。
6. 用脚本校验 JSON、合并并锁定 SAM3 icon 候选、生成 `output.svg`、裁剪资产和视觉差异报告。
7. 看统一的 `element_overlay.png`、`rendered.png`、`diff.png` 和 `quality_summary.txt` 做整体视觉确认。
8. `asset-ai-review` 只作为非 SAM3 crop 的可选调试工具，不再是打包前置关卡。
9. SVG 确认可接受后，再用 `package-run` 生成最终 `output.pptx` 和交付目录。

## 手动运行流程

下面所有命令都在 skill 根目录执行，也就是包含 `SKILL.md` 的目录。不要 `cd`
到 `outputs/*_work` 后再用相对路径试命令；正常使用时也不需要阅读 `scripts/`
或 `_vendor/` 源码，除非是在调试 skill 本身。

准备一张图的运行目录:

```bash
.venv/bin/python scripts/run_expert_mvp.py \
  --image /path/to/input.png \
  --out-dir outputs/example_work
```

默认把所有运行产物放在 skill 目录内的 `outputs/` 下：`outputs/<image-stem>_work`
作为工作目录，`outputs/<image-stem>` 作为交付目录。除非用户明确指定，不要写到
`/tmp`、`~/Documents` 或调用方当前目录。

这一步会生成:

- `outputs/example_work/evidence.json`: 原图尺寸和基础证据。
- `outputs/example_work/element_overlay.png`: 初始占位叠加图，通常只有整图 fallback 框；不要用它做元素拆解。
- `outputs/example_work/element_analysis.json`: 保守的元素分析。
- `outputs/example_work/output.svg`: 保守兜底 SVG。

然后由 agent 根据原图和 prompts 手写:

```text
outputs/example_work/expert_response.json
```

如果用临时 Python 脚本辅助生成 `expert_response.json`，把脚本放在
`outputs/example_work/` 下，但仍然从 skill 根目录执行:

```bash
.venv/bin/python outputs/example_work/build_expert_response.py
```

必须先用 SAM3 识别 icon 候选。当前 `.venv` 需要可用 SAM3 依赖，并且
`.local/drawai_runtime` 下要能找到 `models/sam3/sam3.pt` 和
`models/sam3/bpe_simple_vocab_16e6.txt.gz`。脚本会写出 `sam_regions.json`、调试用的
`sam_overlay.png`、`sam_icon_crops.json` 和 `sam_icon_text_risks.json`;其中
`sam_icon_crops.json` 已转换成 `crop_nobg` 图像资产候选。`sam_icon_text_risks.json`
来自本地 RapidOCR，会记录 icon bbox 附近的文字，并且只把明显跨入 bbox 边界的多字符文字标成疑点；轻微贴边和单字符图形误识别不算复核；它不修改 SAM3 bbox。
后续 `apply-response` 会强制读取
`outputs/example_work/sam3/sam_icon_crops.json`,把这些 icon 候选并入最终
`element_analysis.elements` 并标记为锁定的 SAM3 crop,因此正常检查只看统一的 `outputs/example_work/element_overlay.png`,
不用单独把 `sam_overlay.png` 当作流程关卡。

```bash
.venv/bin/python scripts/sam_segment.py \
  --image /path/to/input.png \
  --out-dir outputs/example_work/sam3 \
  --prompts icon
```

跨平台配置从 `config/sam3_runtime.example.json` 复制为 `config/sam3_runtime.json`,
分别填写 `darwin`、`linux`、`windows` 下的 runtime 路径、Python 路径和 device;
默认示例使用当前项目的 `.venv` 和 `.local/drawai_runtime`。也可以直接用
`--sam3-runtime-root`、`--device`、`--prompts` 覆盖配置。
如果 SAM3 没检测到 icon，`sam_icon_crops.json` 也必须存在，只是 `elements` 为空;
如果这个文件缺失，`apply-response` 会直接失败。

应用 expert response:

```bash
.venv/bin/python scripts/run_expert_mvp.py apply-response \
  --run-dir outputs/example_work \
  --response outputs/example_work/expert_response.json
```

如果 `expert_response.json` 或 SAM3 候选里包含 `crop_nobg`，默认会使用快速本地
mask 做背景移除。设置 `HFE_ENABLE_RMBG=1` 时才加载 ModelScope RMBG-2.0 ONNX；
开启后缺模型、缺依赖或模型加载/推理失败都会作为硬错误报出。

成功后重点看这些文件:

- `outputs/example_work/output.svg`: 可编辑 SVG。
- `outputs/example_work/element_overlay.png`: 元素框叠加图。
- `outputs/example_work/sam3/sam_icon_text_risks.json`: RapidOCR 局部文字观察和明显跨边界风险提示。
- `outputs/example_work/asset_review_top10_contact.png`: 可选的 `asset-ai-review --prepare` 非 SAM3 资产调试 contact sheet。
- `outputs/example_work/report.html`: 便于浏览的结果报告。
- `outputs/example_work/rendered.png`: SVG 渲染结果。
- `outputs/example_work/diff.png`: 原图与渲染图的差异。
- `outputs/example_work/quality_summary.txt`: 优先阅读的短质量摘要。
- `outputs/example_work/quality_report.json`: 差异指标和质量检查结果。
- `outputs/example_work/asset_review_tiles/*.png`: 可选资产裁切候选图，用于非 SAM3 crop 调试。
- `outputs/example_work/assets/*.png`: `crop` / `crop_nobg` 生成的局部图片资产。

`apply-response` 后由 agent/VLM 优先检查原图和统一的 `element_overlay.png`。SAM3 icon 默认保留，不经过旧的 asset-review 算法筛查，也不会被自动 crop 修边改 bbox；如果统一 overlay 明确显示 SAM3 bbox 错了，agent/VLM 可以在 `expert_response.json` 里用同名 `SAM_ICON_###` 写入修正 bbox，脚本会记录 `original_sam3_bbox` 并继续锁定这个修正结果。只有非 SAM3 crop 需要调试时，才运行 `asset-ai-review --prepare`，填写 `asset_ai_review.json` 并只修 `asset_action_required`。整体视觉确认看 `rendered.png`、`diff.png` 和 `quality_summary.txt`。

`report.html` 使用相对路径引用 `output.svg`、`element_overlay.png`、`rendered.png`、`diff.png`、`asset_review_tiles/` 和 `assets/`。交付目录默认只保留这些 canonical 文件，避免为同一份 `SVG` / `PPTX` 额外生成重复副本。

推荐使用内置打包命令生成交付目录:

```bash
.venv/bin/python scripts/run_expert_mvp.py package-run \
  --run-dir outputs/example_work \
  --out-dir outputs/example
```

这会复制 `report.html` 依赖的 canonical 文件，例如 `output.svg` / `output.pptx`，不会额外生成内容相同的改名副本。

## 元素策略

每个元素只能选择一种策略:

| 策略 | 用途 |
| --- | --- |
| `svg_self_draw` | 文字、标题、框、面板、表格、坐标轴、箭头、简单几何；用 SVG 重绘，保持可编辑 |
| `crop_nobg` | 可分离且背景可由 SVG 忠实重绘的前景截图资产；bbox 只包对象本身；默认快速本地扣背景，可用 `HFE_ENABLE_RMBG=1` 开启 ModelScope RMBG-2.0 ONNX |
| `crop` | 照片、截图、热图、纹理、3D 渲染、统计图等密集位图；整块裁切保背景 |

判定顺序:

1. 小图标、logo、pictogram、文档符号、UI glyph、头像、徽章、缩略小图和复杂小图示默认使用截图资产。
2. 只有能用少量 SVG primitive 忠实重绘的简单圆、矩形、基础多边形或单线符号，才用 `svg_self_draw`。
3. 禁止把已经识别的小 icon 转成可编辑 SVG 来规避 `crop_nobg` 扩边吃进标签；正确修法是调 bbox 或改 `crop`/`crop_nobg` 策略。
4. 重绘会失真但前景可分离的用 `crop_nobg`，保真优先且背景需要保留的用 `crop`。
5. 图标截图要完整、紧凑、尽量不含标签；标签应拆成独立可编辑文字。
6. 超过画布 75% 面积的区域不要直接当成一个大 `crop`，应该继续拆成更小的元素。

## 目录结构

```text
.
├── SKILL.md                 # Codex Skill 主说明
├── requirements.txt         # Python 依赖
├── assets/
│   └── report_template.html # 报告模板
├── scripts/
│   ├── run_expert_mvp.py    # 主入口: 准备运行目录 / 应用 expert response / 打包交付
│   └── sam_segment.py       # 必选 SAM3 icon 候选识别
├── prompts/                 # expert_response 和 SVG 规则提示
└── _vendor/                 # 内置 SVG 到 PPTX 转换器
```

## 校验

校验 skill 基本格式:

```bash
.venv/bin/python /path/to/skill-creator/scripts/quick_validate.py .
```

## 当前限制

- 外部视觉/分割模型只作为可选辅助；高质量重建仍由 Codex agent 读图后生成 `expert_response.json`。
- OCR 和坐标判断需要 agent/VLM 迭代，复杂图可能需要多轮修正。
