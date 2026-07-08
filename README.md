# Happy Figure Edit

把位图里的流程图、科研图、截图式图表重建成可编辑的 `SVG` 和 `PPTX`。

这个仓库同时是一个 Codex Skill 和一个可安装的 Python CLI 项目。当前架构是 workflow-first：`hfe` CLI 负责准备证据、SAM3/OCR 辅助、候选汇总、JSON/SVG 校验、资产裁切、质量报告、运行记录和最终打包；模型只在固定阶段生成或修正受 schema 约束的 `expert_response.json`。Skill 只是 host 入口，不是唯一执行方式。

## 适合做什么

- 把论文图、流程图、系统架构图、AI 生成的信息图转成可继续编辑的 SVG/PPTX。
- 保留原图布局、文字、箭头、区域框和视觉层级。
- 对复杂小图标、logo、头像等默认使用截图资产，避免错误地简化成线条图。
- 对照片、截图、热图、纹理、3D 渲染、统计图等密集位图使用 `crop`，保留原始视觉细节。

它不适合直接当作通用 OCR、自动排版软件或纯命令行“一键完美重绘”工具。高质量结果仍依赖 VLM/LLM 对原图的视觉判断和迭代修正；不用 Skill 时，可通过 `hfe run --agent-mode api` 调用配置好的模型 API。

## 安装

推荐用 `uv` 一键创建虚拟环境、安装本项目，并生成本地运行时配置:

```bash
python3 tools/bootstrap_uv.py --with-sam3
```

默认会创建 `.venv/`。

安装后检查环境:

```bash
.venv/bin/hfe doctor
```

如果你已经手动创建了虚拟环境，也可以直接用 `uv` 安装:

```bash
uv venv .venv
uv pip install --python .venv/bin/python -e .
.venv/bin/hfe setup --with-sam3
.venv/bin/hfe doctor
```

没有 `uv` 时的 pip fallback:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/hfe setup --with-sam3
.venv/bin/hfe doctor
```

`hfe setup` 会创建 `config/sam3_runtime.json`。`hfe doctor` 会检查 Python 包、`hfe` 入口、`resvg`、SAM3 runtime、RapidOCR、RMBG 等依赖状态。

`resvg` 用于生成 SVG 渲染图和视觉差异报告。如果没有安装 `resvg`，仍然可以生成 `output.svg` 和 `output.pptx`，只是 `quality_report.json` 里的像素差异会标记为不可用。macOS 可用:

```bash
brew install resvg
```

SAM3 权重和 runtime 不随 git 仓库提交。`hfe setup --with-sam3` 会尝试 clone `facebookresearch/sam3`，复制 BPE，并从 ModelScope 下载 `facebook/sam3` 后寻找 `.pt` checkpoint。默认路径是 `.local/drawai_runtime`。如果你已经有本地 runtime，可以直接链接:

```bash
.venv/bin/hfe setup --sam3-runtime-root /path/to/drawai_runtime
```

也可以用 `DRAWAI_SAM3_RUNTIME_ROOT=/path/to/runtime` 覆盖运行时路径。`hfe doctor` 会报告缺失的 `source/sam3/sam3`、`models/sam3/sam3.pt` 或 `models/sam3/bpe_simple_vocab_16e6.txt.gz`。

`crop_nobg` 默认使用快速的本地边缘连通前景 mask。需要更高质量的 icon 去背景时，可以运行:

```bash
.venv/bin/hfe setup --with-rmbg
```

然后用 `HFE_ENABLE_RMBG=1` 开启。开启后，如果模型、`onnxruntime` 或推理过程不可用，`hfe apply` 会直接失败。已有本地模型时可用 `HFE_RMBG_MODEL_PATH=/path/to/model.onnx` 覆盖。

## 在 Codex 里怎么用

给 Codex 一张图，并明确调用这个 skill:

```text
使用 happy-figure-edit skill，把 /path/to/input.png 重建成可编辑 SVG 和 PPTX。
```

推荐让 Codex 走 host workflow:

```bash
hfe run \
  --image /path/to/input.png \
  --agent-mode host
```

默认会创建 `outputs/<image-stem>/work` 和 `outputs/<image-stem>/delivery`。`host` 模式会写入 `work/agent_requests/reconstruct_draft.json` 并等待 Codex/Claude Code 这类宿主模型按 `prompts/reconstruct_draft.md` 写回 `work/expert_response.json` 或 `work/agent_responses/reconstruct_draft.json`。之后用 `hfe run --project-dir outputs/<image-stem> --resume --agent-mode host` 继续 `apply`、必要修正和 `package`。

Codex 也可以按 `SKILL.md` 逐步调用 `hfe`:

1. 读取原图和画布尺寸。
2. 运行 `hfe prepare` 生成运行目录、基础证据和保守兜底产物。
3. 必须运行 SAM3，生成 `sam3/sam_icon_crops.json`。
4. 同步生成 `sam3/sam_icon_text_risks.json`，只提示 icon 附近的 OCR 文字边界风险。
5. 运行 `hfe detect-text`，生成 `ocr/text_spans.json` 作为整图 OCR 文本候选证据层。
6. 运行 `hfe detect-arrows`，生成 `arrows/arrow_candidates.json` 和 mask artifacts 作为箭头/连接线候选证据层。
7. 运行 `hfe summarize-candidates`，生成统一候选总表 `candidates.json` 和模型用主参考图 `candidate_reference.png`。
8. 由 agent/VLM 结合原图、`candidate_reference.png`、`candidates.json` 和请求内动态生成的 candidate summary 拆解元素，写入 `expert_response.json`。
9. 用 `hfe apply` 校验 JSON、合并并锁定 SAM3 icon 候选、校验 `TXT_###` / `ARR_###` 引用、生成 `output.svg`、裁剪资产和视觉差异报告。
10. 看统一的 `element_overlay.png`、`rendered.png`、`diff.png` 和 `quality_summary.txt` 做整体视觉确认。
11. `hfe asset-review` 只作为非 SAM3 crop 的可选调试工具，不再是打包前置关卡。
12. SVG 确认可接受后，再用 `hfe package` 生成最终 `output.pptx` 和交付目录。

如果必备模型、运行时文件、可执行程序或配置资产缺失，Codex 必须中断并报告具体缺失路径和失败命令，不能手写空 JSON、复用旧结果或继续后续步骤。依赖修好并重新跑成功后，才能继续 `apply` / `package`。

## 手动 CLI 流程

下面所有命令都建议在包含 `SKILL.md` 的仓库根目录执行。不要 `cd` 到 `outputs/*/work` 后再用相对路径试命令。

如果已经配置模型 API，可以用 workflow-first 聚合命令。推荐把密钥和模型写到仓库根目录 `.env`，这个文件已被 `.gitignore` 忽略:

```bash
OPENAI_BASE_URL=https://anyrouter.top
OPENAI_API_KEY=sk-...
HFE_RECONSTRUCT_MODEL=gpt-5.5
HFE_REVISION_MODEL=gpt-5.5
HFE_MODEL_REASONING_EFFORT=high
HFE_API_TIMEOUT_SECONDS=180
HFE_API_MAX_RETRIES=0
HFE_API_RETRY_BACKOFF_SECONDS=2
HFE_STRICT_RESPONSE_SCHEMA=true
HFE_AGENT_IMAGE_INLINE_ORIGINAL_MAX_BYTES=250000
HFE_AGENT_IMAGE_JPEG_QUALITY=78
```

`HFE_STRICT_RESPONSE_SCHEMA=true` 会在 Responses API 请求里优先启用 JSON schema 结构化输出，减少模型省略 `element_analysis.schema` / `canvas` / `review` 这类必填字段的概率。如果某个中转站不支持 structured outputs，CLI 会自动去掉 strict schema 重试一次普通 JSON 请求；写入 `expert_response.json` 前仍会做本地 schema 预校验。也可以手动设为 `false`，直接跳过 strict schema。

`HFE_API_MAX_RETRIES` 建议保持 `0`。HFE 的单次多模态请求可能非常大，HTTP/provider/model/空 SSE/timeout 这类错误可能已经被上游计费，CLI 不会自动重放；只有 DNS/连接启动这类请求大概率没到服务端的网络错误才会按该值重试，并会在终端打印 retry 提示。

`HFE_AGENT_IMAGE_INLINE_ORIGINAL_MAX_BYTES` 控制多大的原图可以直接作为模型输入；超过该大小会先写成 `work/agent_images/*.jpg` 预览图再发给模型。`HFE_AGENT_IMAGE_JPEG_QUALITY` 越低越省请求体积，越高清晰度越好。

然后运行:

```bash
hfe run \
  --image /path/to/input.png \
  --agent-mode api \
  --agent-config agents/openai.yaml
```

调试时可以停在确定性阶段:

```bash
hfe run --image /path/to/input.png --agent-mode api --until summarize-candidates
```

这会在 `outputs/<image-stem>/work` 里生成 `run_manifest.json`、`artifacts_index.json`、`candidates.json` 和 `candidate_reference.png`。模型请求会从 `candidates.json` 动态生成嵌入式 candidate summary，并额外记录 `agent_requests/*.json`、`agent_responses/*.json` 和 `api_calls.jsonl`。

准备运行目录:

```bash
hfe prepare --image /path/to/input.png --run-dir outputs/example/work
```

这一步会生成:

- `outputs/example/work/evidence.json`: 原图尺寸和基础证据。
- `outputs/example/work/element_overlay.png`: 初始占位叠加图，通常只有整图 fallback 框；不要用它做元素拆解。
- `outputs/example/work/element_analysis.json`: 保守的元素分析。
- `outputs/example/work/output.svg`: 保守兜底 SVG。

必须运行 SAM3 识别 icon 候选:

```bash
hfe segment-icons --run-dir outputs/example/work --prompts icon
```

`sam_icon_crops.json` 已转换成 `crop_nobg` 图像资产候选。`sam_icon_text_risks.json` 来自本地 RapidOCR，会记录 icon bbox 附近的文字，并且只把明显跨入 bbox 边界的多字符文字标成疑点；轻微贴边和单字符图形误识别不算复核；它不修改 SAM3 bbox。后续 `hfe apply` 会强制读取 `outputs/example/work/sam3/sam_icon_crops.json`，把这些 icon 候选并入最终 `element_analysis.elements` 并标记为锁定的 SAM3 crop。

如果这一步因为 SAM3 模型或运行时文件缺失而失败，直接停止并修复依赖。不要手动创建空的 `sam_icon_crops.json`，也不要跳过 SAM3 后继续 `hfe apply`。

运行整图 OCR 文本候选检测:

```bash
hfe detect-text --run-dir outputs/example/work
```

可选参数:

```bash
hfe detect-text --run-dir outputs/example/work --text-score 0.5
```

这一步会生成:

- `outputs/example/work/ocr/text_spans.json`: `TXT_###` 文本候选、bbox、polygon、置信度、估算字号/颜色和角色提示。

OCR 是证据层，不是自动文字化流程。`inside_icon_or_logo` 默认保留在 icon/logo 截图资产里；短小纯数字会标记为 `tiny_numeric_candidate` 并从普通 label review 里降噪。如果某个数字确实是重要标签，agent 仍可手动引用对应 `TXT_###`。

运行箭头/连接线候选检测:

```bash
hfe detect-arrows --run-dir outputs/example/work
```

可选参数:

```bash
hfe detect-arrows --run-dir outputs/example/work --prompts arrow,line,connector
```

这一步会生成:

- `outputs/example/work/arrows/arrow_candidates.json`: `ARR_###` 箭头/线/连接线候选、bbox、mask 路径，以及诊断用 polyline/marker/颜色/线宽估计。
- `outputs/example/work/arrows/masks/*.png` 和 `clean_masks/*.png`: SAM3 mask 和传统算法清理后的 mask。

箭头候选当前采用 mask-backed asset baseline。默认 SAM3 prompt 阈值是 `0.40`。`hfe apply` 会自动合并 `ARR_###` 候选为 locked `crop_nobg` 箭头资产，并插入 `assets/AUTO_ARR_###.png` 图像引用；这样优先保留原图里的箭头长度、轨迹、箭头头部和笔画质感。`polyline` / `marker` 字段只作为诊断和显式 fallback 证据，不是默认渲染路径。agent/VLM 只需要处理漏检、误检、候选取舍或语义说明；只有候选缺失或明显错误时才手画箭头。

汇总 SAM/OCR/箭头候选:

```bash
hfe summarize-candidates --run-dir outputs/example/work
```

这一步会生成 `candidates.json` 和 `candidate_reference.png`。`candidate_reference.png` 是交给 `reconstruct_draft` 模型阶段看的主候选参考图，默认只画结构候选短标签 `I###` / `A###`，只有 OCR 边界冲突这类文字风险才会显示 `T###`；普通 OCR 文本留在 `candidates.json` 里，避免遮挡原图。`candidate_summary` 不再作为独立文件落盘，而是在写 `agent_requests/reconstruct_draft.json` 时从 `candidates.json` 动态生成。

然后由 agent 根据原图、`candidate_reference.png`、`candidates.json`、请求内嵌 candidate summary 和 `prompts/reconstruct_draft.md` 写:

```text
outputs/example/work/expert_response.json
```

应用 expert response:

```bash
hfe apply \
  --run-dir outputs/example/work \
  --response outputs/example/work/expert_response.json
```

成功后重点看这些文件:

- `outputs/example/work/output.svg`: 可编辑 SVG。
- `outputs/example/work/candidates.json`: SAM/OCR/箭头候选总表；模型请求里的 candidate summary 从它动态生成。
- `outputs/example/work/candidate_reference.png`: 模型用候选参考主图，短标签 `I###` / `A###` 对应请求内 candidate summary 的 `reference_label`；普通 OCR 文本不画在图上。
- `outputs/example/work/element_overlay.png`: 元素框叠加图。
- `outputs/example/work/sam3/sam_icon_text_risks.json`: RapidOCR 局部文字观察和明显跨边界风险提示。
- `outputs/example/work/ocr/text_spans.json`: RapidOCR 整图文本候选，供 `source_candidate_ids` 引用。
- `outputs/example/work/arrows/arrow_candidates.json`: 箭头/连接线候选，供 `ARR_###` 引用。
- `outputs/example/work/asset_review_top10_contact.png`: 可选的 `hfe asset-review --prepare` 非 SAM3 资产调试 contact sheet。
- `outputs/example/work/report.html`: 便于浏览的结果报告。
- `outputs/example/work/rendered.png`: SVG 渲染结果。
- `outputs/example/work/diff.png`: 原图与渲染图的差异。
- `outputs/example/work/quality_summary.txt`: 优先阅读的短质量摘要。
- `outputs/example/work/quality_report.json`: 差异指标和质量检查结果。
- `outputs/example/work/text_cleanup_report.json`: 如果 SAM crop 边界带入外部 OCR 文本，会记录自动透明化清理的文字框。
- `outputs/example/work/asset_review_tiles/*.png`: 可选资产裁切候选图，用于非 SAM3 crop 调试。
- `outputs/example/work/assets/*.png`: `crop` / `crop_nobg` 生成的局部图片资产。

`hfe apply` 后由 agent/VLM 优先检查原图和统一的 `element_overlay.png`。SAM3 icon 默认保留，不经过旧的 asset-review 算法筛查，也不会被自动 crop 修边改 bbox；如果统一 overlay 明确显示 SAM3 bbox 错了，agent/VLM 可以在 `expert_response.json` 里用同名 `SAM_ICON_###` 写入修正 bbox，CLI 会记录 `original_sam3_bbox` 并继续锁定这个修正结果。只有非 SAM3 crop 需要调试时，才运行 `hfe asset-review --prepare`，填写 `asset_ai_review.json` 并只修 `asset_action_required`。

`hfe apply` 不会用 OCR 自动改 SVG。它只会校验 `source_candidate_ids` 里的 `TXT_###` 是否存在，并把 OCR 文本不一致、未引用高置信文本、icon 边界文字冲突、文本被 raster crop 高比例覆盖等问题写进 `quality_report.json` 和 `quality_summary.txt`。

`hfe apply` 会校验 `ARR_###` 是否存在。默认情况下，箭头候选会被自动合并为 locked `crop_nobg` arrow 元素，并通过 SAM/clean mask 生成透明 PNG 资产后插入 SVG。显式 `svg_self_draw + ARR_###` 仍保留为兼容/调试 fallback，但不是推荐主线。未覆盖或需复核的候选进入 `quality_report.arrow_review`，不直接失败。

对 SAM crop 边缘误带入的外部文本，`hfe apply` 会做一个保守的资产级清理：只处理 `role_hint=icon_boundary_text_conflict` 且匹配当前 `SAM_ICON_###` 的 OCR span，不处理 `inside_icon_or_logo`。清理框按文字长度方向内收 8%、高度方向内收 10%，贴着 crop 外边缘的一侧不收，然后把该局部区域 alpha 设为 0，避免用背景色糊掉文字。具体清理记录写入 `text_cleanup_report.json`。

生成交付目录:

```bash
hfe package --run-dir outputs/example/work --out-dir outputs/example/delivery
```

这会复制 `report.html` 依赖的 canonical 文件，例如 `output.svg` / `output.pptx`，不会额外复制工作流 JSON/debug 文件，也不会生成内容相同的改名副本。

低层调试入口:

```bash
.venv/bin/python scripts/run_expert_mvp.py --image /path/to/input.png --out-dir outputs/example/work
.venv/bin/python scripts/sam_segment.py --image /path/to/input.png --out-dir outputs/example/work/sam3 --prompts icon
.venv/bin/hfe detect-text --run-dir outputs/example/work
.venv/bin/hfe detect-arrows --run-dir outputs/example/work
.venv/bin/python scripts/run_expert_mvp.py apply-response --run-dir outputs/example/work --response outputs/example/work/expert_response.json
.venv/bin/python scripts/run_expert_mvp.py package-run --run-dir outputs/example/work --out-dir outputs/example/delivery
```

## 代码结构

```text
.
├── SKILL.md                         # Codex Skill 入口，保持简短
├── pyproject.toml                   # Python package 与 hfe console script
├── agents/openai.yaml               # API 模式模型配置
├── prompts/                         # reconstruct_draft / visual_revision 模型提示词
├── tools/bootstrap_uv.py             # fresh clone 后用 uv 一键创建环境并安装
├── src/happy_figure_edit/           # 正式运行时代码
│   ├── cli.py                       # hfe CLI
│   ├── doctor.py                    # 安装/运行时依赖检查
│   ├── runtime_setup.py             # 本地 runtime 配置和可选模型准备
│   ├── workflow.py                  # prepare/apply/package 主流程
│   ├── run_runtime.py               # hfe run workflow-first 编排
│   ├── assets.py                    # crop/crop_nobg 资产生成
│   ├── segmentation/                # SAM3 与 OCR 辅助
│   ├── exporters/svg_pptx.py        # 唯一允许调用 vendored converter 的 adapter
│   ├── resources/report_template.html
│   └── _vendor/svg_pptx_converter/  # 内置 SVG 到 PPTX 转换器
├── scripts/                         # 旧命令兼容 wrapper，不承载主逻辑
└── tests/
```

## 校验

```bash
.venv/bin/python -m compileall -q src scripts tests
.venv/bin/python -m unittest tests/test_skill_expert_runner.py tests/test_sam_segment.py tests/test_cli_layout.py
hfe --help
hfe prepare --help
hfe detect-text --help
hfe package --help
hfe doctor --json
hfe setup --dry-run --json --with-sam3
.venv/bin/python quick_validate.py .
```

## 当前限制

- 外部视觉/分割模型只作为辅助；高质量重建仍由 Codex agent 读图后生成 `expert_response.json`。
- OCR 只提供文本候选证据；复杂错字、多行合并、字体拟合和最终 SVG 文字拆分仍需要 agent/VLM 判断。
