# Expert Response Contract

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

## SVG Generation

你要根据原图和 `element_analysis.json` 输出 `output.svg`。

硬规则：
- SVG 根节点必须使用原图尺寸的 `viewBox`、`width`、`height`。
- 主要文字必须尽量保持为可编辑 `<text>` / `<tspan>`。
- 模块框、箭头、面板、标签和简单符号必须尽量使用 SVG primitive。
- 小图标、logo、pictogram、文档符号、UI glyph、头像、徽章、缩略小图、复杂小图示，默认必须用截图资产表示。
- SVG 只用于大结构：边框、面板、箭头、连接线、分隔线、表格线、标签文字，以及极简单的圆、矩形、基础多边形。
- 禁止把已经识别的小 icon 转成可编辑 SVG 来避免 `crop_nobg` 自动扩边吃进标签；非 SAM3 crop 的正确修法是调 bbox 或改 `crop`/`crop_nobg` 策略。
- SAM3 负责自动识别 icon 候选；VLM/agent 只补漏和处理少量歧义。补漏的 icon 也必须用 `crop` 或 `crop_nobg`，不要把 SAM3 漏检的 icon 改成 `svg_self_draw`。
- `sam_icon_text_risks.json` 只是 RapidOCR 局部文字边界提示：icon/logo 内部文字默认保留在截图资产里，bbox 外文字只记录不触发复核，只有明显跨入 bbox 的多字符文字才需要 agent/VLM 判断是否拆成 SVG text，轻微贴边和单字符图形误识别不算。
- 图标截图必须完整、紧凑，并尽量不含标签；标签应拆成独立可编辑文字。
- 只允许使用证据包明确允许的本地 assets 路径。
- 禁止外部 URL、绝对路径、`file://`、base64、`<style>`、filter、mask、clipPath、foreignObject、textPath、symbol、use。

目标是生成可继续导出 PPTX 的 SVG，而不是生成只在浏览器里好看的 SVG。
