# Happy Figure Edit

把论文图、流程图、系统架构图和信息图从位图重建为可继续编辑的 `SVG` 与 `PPTX`。

项目采用 workflow-first：确定性工具负责证据、候选检测、校验、渲染和打包，视觉模型只在固定阶段生成或修正受 schema 约束的 `expert_response.json`。

## 效果展示

以下是仓库内真实运行的计算机领域案例。结构、文字和箭头尽量转成 SVG；复杂图标、截图和高密度局部保留为图片资产。

### Docs2KG 知识图谱架构

| 原图 | 重建结果 |
| --- | --- |
| ![Docs2KG 原图](docs/showcase/docs2kg-original.png) | ![Docs2KG 重建结果](docs/showcase/docs2kg-reconstructed.png) |

[查看差异图](docs/showcase/docs2kg-diff.png)

### Attention / Transformer 架构

| 原图 | 重建结果 |
| --- | --- |
| ![Attention 原图](docs/showcase/attention-original.png) | ![Attention 重建结果](docs/showcase/attention-reconstructed.png) |

[查看差异图](docs/showcase/attention-diff.png)

## 三分钟开始

```bash
python3 tools/bootstrap_uv.py --with-sam3
.venv/bin/hfe doctor
.venv/bin/hfe run --image /path/to/input.png --agent-mode host
```

`host` 模式会生成模型请求包并等待宿主模型写回响应；完成后，在项目根目录用同一条命令加 `--project-dir outputs/<image-stem> --resume` 继续运行。配置了模型 API 时，可改用 `--agent-mode api --agent-config agents/openai.yaml`。

结果位于 `outputs/<image-stem>/work` 和 `outputs/<image-stem>/delivery`。前者保存证据、候选、SVG 和质量报告，后者只保留最终交付文件。

## 适合做什么

- 将论文图、流程图、系统架构图和 AI 生成的信息图转成可编辑 SVG/PPTX。
- 保留原图布局、文字、箭头、区域框和视觉层级。
- 对图标、logo、截图、照片、热图和复杂局部保留为嵌入式图片资产，避免错误简化。

它不适合替代通用 OCR、自动排版软件，或承诺一次运行得到完美重绘。高质量结果仍需要视觉模型检查原图并进行必要修正。

## 安装

推荐使用 `uv` 初始化环境：

```bash
python3 tools/bootstrap_uv.py --with-sam3
.venv/bin/hfe doctor
```

SAM3 权重和运行时不随仓库提交。`hfe setup --with-sam3` 会准备默认的 `.local/drawai_runtime`；已有本地运行时可用 `hfe setup --sam3-runtime-root /path/to/drawai_runtime` 指定。`hfe doctor` 会明确报告缺失的依赖和路径。

## 在 Codex 里使用

直接告诉 Codex：

```text
使用 happy-figure-edit skill，把 /path/to/input.png 重建成可编辑 SVG 和 PPTX。
```

面向人的入口说明在本 README；面向 AI 的阶段顺序、JSON schema、候选引用规则和失败处理契约统一写在 [`SKILL.md`](SKILL.md)。不再维护第二份手动 CLI 指南。

完整工作流由 `hfe detect-text`、`hfe detect-arrows` 和候选汇总阶段生成 `candidates.json` / `candidate_reference.png`；仓库自检使用 `quick_validate.py`。

## 当前限制

- 外部视觉/分割模型只提供证据，高质量重建仍依赖视觉模型的判断和迭代。
- OCR 是候选证据，不会自动把所有识别结果写入 SVG。
- 没有 SAM3 等必备运行时或模型文件时，流程会停止并报告缺失项，不会伪造后续产物。
