# HFE 后续 TODO

这个文件记录 HFE 对比本地 Edit-Banana 和 AutoFigure-Edit 后沉淀下来的后续工作。这里不是当前运行时规则，不应该被当成 Skill 主流程提示词。

## 近期一致性

- [ ] 持续保持箭头文档、提示词、runtime contract 一致：当前基线是把 SAM3 `ARR_###` 候选保存为 mask-backed `crop_nobg` 资产；矢量几何只作为诊断或显式 fallback。
- [ ] 增加一个回归检查：如果公开提示词或 reference 再把 ARR 自动合并描述成默认 SVG `<line>` / `<polyline>` 路径，就让测试失败。

## 候选证据引导

- [ ] 增加类似 AutoFigure 的编号候选参考图，例如 `candidate_reference.png`，把 SAM icon、OCR 文本框、箭头候选都用稳定 ID 标出来。
- [ ] 把这张参考图加入 `agent_requests/reconstruct_draft.json`，让 VLM 比只读 JSON 更容易对应 `SAM_ICON_###`、`TXT_###`、`ARR_###`。
- [ ] 继续坚持 HFE 的 schema-first 方式：模型输出 `expert_response.json`，不要直接改文件，也不要绕过 `hfe apply`。

## 模型 Provider Runtime

- [ ] 把 provider 配置拆成明确的 wire API：`responses`、`chat_completions`，以及后续 provider 专用 adapter。
- [ ] 增加更清晰的 `.env.example`，覆盖 base URL、model、timeout、retry、图片压缩限制等常用配置。
- [ ] 改进中转 API 报错：记录请求 URL 形态、响应 content type、状态码、重试次数、已解析字段，但不能记录 secret。

## 部署与安装

- [ ] 依赖集合稳定后增加 `uv.lock` 或等价锁文件，方便复现安装。
- [ ] 增加 Docker / Docker Compose，用持久化 `outputs/`、模型 cache 和 `.env` 做一键本地产品演示。
- [ ] 保留 `hfe doctor` 作为统一健康检查，并在未来 service/UI 里复用。

## SAM/RMBG 服务化

- [ ] 评估类似 Edit-Banana 的常驻 SAM3 service，避免 `segment-icons` / `detect-arrows` 重复加载模型。
- [ ] 考虑一个轻量本地 service pool：健康检查、每进程一个模型、可选轮询调度。
- [ ] CLI 仍然必须能在无 service 情况下运行；service 模式只是性能优化，不是硬依赖。

## OCR 文本恢复

- [ ] 原型验证一个可选的 OCR-to-editable-text 阶段，用当前 `TXT_###` span 加字号/颜色估计处理明显标签。
- [ ] 不默认把所有 OCR span 转成 SVG text；必须保留 icon/logo 内部文字、小数字、低置信文本等 suppress 规则。
- [ ] 只有真实目标样例反复出现公式 OCR 问题后，再研究公式专用处理。

## 前端产品界面

- [ ] 基于 `hfe run`、`run_manifest.json`、`artifacts_index.json` 做一个轻量 FastAPI 或同类后端。
- [ ] UI 需要展示每个 workflow stage、日志、候选 overlay、rendered/diff 图、结果文件和历史记录。
- [ ] 增加可编辑 `expert_response.json`、元素 bbox、资产策略、最终 SVG 的操作流，再进入 package。
- [ ] 前端必须复用 HFE 已有 artifacts，不要另造一套状态格式。

## 许可证与代码复用

- [ ] 本地 AutoFigure-Edit 是 MIT，后续直接复用代码的许可证风险相对低。
- [ ] 本地 Edit-Banana 只作为思路参考，除非先解决许可证问题；它的 README 写 Apache-2.0，但 `LICENSE` 是 AGPL-3.0。
- [ ] 当目标架构和 HFE 不一致时，优先复刻思想并重新实现，不直接搬源码。
