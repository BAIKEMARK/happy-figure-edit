# Asset Strategy

你要先理解原图结构，再输出 `element_analysis.json`。

原则：
- 原图结构优先，不从候选框出发机械修补。
- 可读文字、模块框、箭头、区域标签、底部说明卡片优先保持可编辑。
- `svg_self_draw` 用于文字、箭头、面板、表格、简单几何和技术图结构。
- `crop`/`crop_nobg` 用于任何超出可靠 SVG 重绘边界的高视觉熵局部单元，不只限于照片或截图。
- 小图标、logo、pictogram、文档符号、UI glyph、头像、徽章、缩略小图、复杂小图示，默认必须用截图资产表示。
- SVG 只用于大结构：边框、面板、箭头、连接线、分隔线、表格线、标签文字，以及极简单的圆、矩形、基础多边形。
- 禁止把已经识别的小 icon 转成可编辑 SVG 来避免 `crop_nobg` 自动扩边吃进标签；非 SAM3 crop 的正确修法是调 bbox 或改 `crop`/`crop_nobg` 策略。
- SAM3 负责自动识别 icon 候选；VLM/agent 只补漏和处理少量歧义。补漏的 icon 也必须用 `crop` 或 `crop_nobg`，不要把 SAM3 漏检的 icon 改成 `svg_self_draw`。
- `sam_icon_text_risks.json` 只是 RapidOCR 局部文字边界提示：icon/logo 内部文字默认保留在截图资产里，bbox 外文字只记录不触发复核，只有明显跨入 bbox 的多字符文字才需要 agent/VLM 判断是否拆成 SVG text，轻微贴边和单字符图形误识别不算。
- 图标截图必须完整、紧凑，并尽量不含标签；标签应拆成独立可编辑文字。

输出必须符合 `happyfigure.edit.element_analysis.v1`。

## 截图 / 抠图判定表

每个元素三选一：

| 元素 | asset_strategy | 说明 |
| --- | --- | --- |
| 文字、标题、框、面板、表格、坐标轴、箭头、简单几何 | svg_self_draw | 用 SVG 重绘，保持可编辑 |
| 可用少量 SVG primitive 忠实重绘的简单图标/符号 | svg_self_draw | 例如单一箭头、加减号、复选框、规则网格、简单圆点 |
| 复杂图标、logo、徽标、按钮、头像、app/document glyph、人物/搜索/齿轮/问号/图表等组合符号 | crop 或 crop_nobg | 单独作为 raster asset；不要强行简化成线条 |
| 微型嵌入图、UI 缩略图、小型 KG/network 预览、小型图表/表格/figure preview | crop | 内部细节优先保真，整块裁切保背景 |
| 照片、截图、热图、显微图、纹理、复杂 3D 渲染、统计图/函数图等密集位图 | crop | 整块裁切保背景 |

判定顺序：
- 先问：这个对象能否用少量 SVG primitive 忠实重绘，并保持轮廓、线条拓扑、内部间距和可识别语义？
- 如果不能，标成独立 raster asset（`crop` 或 `crop_nobg`），即使它不是照片、截图或热图。
- 不要把“图标”默认当成可编辑 SVG。科研流程图里的图标常常是复杂 raster-like glyph。
- SAM3 已经标出的 icon 会在 `apply-response` 时并入 `element_analysis.elements` 并锁定 bbox；VLM/agent 只补漏或处理少量 OCR/SAM3 歧义，不负责把 icon 手绘成 SVG。
- 补漏的 icon 也必须用 `crop` 或 `crop_nobg`，不要把 SAM3 漏检的 icon 改成 `svg_self_draw`。
- 禁止把已经识别的小 icon 转成可编辑 SVG，尤其不能用这种方式规避 `crop_nobg` 自动扩边吃进标签、线条或边框的问题。
- 非 SAM3 icon 的正确修法是调 bbox 或改 `crop`/`crop_nobg` 策略：截图资产要完整、紧凑、尽量不含标签；标签应拆成独立可编辑文字。SAM3 icon 只有在统一 overlay 明显显示切错、漏合并或包含外部 label 时才改；修正时复用同一个 `SAM_ICON_###` id。
- 出现嵌套文档形状、折角、扫描框、OCR 括角、图表坐标轴、微型网络图、UI 控件、齿轮、搜索、问号、人物插画、阴影/描边/渐变等内部细节时，标成独立 raster asset。
- 只有由一两个 primitive 构成的简单符号才保留为 `svg_self_draw`，例如普通圆点、单线箭头、加减号、复选框、简单规则表格。
- 选择 `crop` 还是 `crop_nobg` 是第二层判断：背景、卡片、阴影、底色或缩略图内容必须保留时用 `crop`；只有前景可分离且背景可由 SVG 忠实重绘时用 `crop_nobg`。
- 不要把复杂图标、微型图、截图缩略图藏在大 `group`、`panel`、`connector` 或 broad bbox 里面；它们必须有自己的 bbox，方便复查。
- `crop`/`crop_nobg` 元素在 SVG 里引用 `assets/<box_id>.png`，运行器会在校验前按 bbox 自动裁切；`crop_nobg` 会输出透明 PNG。
- 超过画布 75% 面积的整图不要当作单个 `crop`，应继续拆解结构。
