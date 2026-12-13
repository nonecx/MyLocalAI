# 展板制作交付索引

项目：**打破信息茧房——面向网络信息的智能处理与分析平台**

## 最新成品（V19校稿版）

- 独立顶板PDF（900×150mm Trim，含3mm出血）：`final/exhibition_top_panel_900x150_150dpi_CMYK_v19.pdf`
- 整板印刷PDF（900×1340mm Trim，含3mm出血）：`final/exhibition_trifold_900x1340_150dpi_CMYK_v19.pdf`
- 顶板单独RGB校样：`final/exhibition_top_panel_900x150_150dpi_RGB_v19.png`
- 整板RGB校样：`final/exhibition_trifold_900x1340_150dpi_RGB_v19.png`
- 整板预览（含折线辅助）：`final/exhibition_trifold_900x1340_preview_v19.png`
- V19渲染脚本：`final/render_exhibition_board_v19.py`；修改/印前说明：`final/PRINT_HANDOFF_V19.md`
- 顶板沿用V17原展板风格：浅蓝底、轻圆角、蓝色细边与强调条；保留原项目名、副标题、项目属性、署名及左右校徽/社团标志。
- 背景摘要加大到22pt；未能在左栏容量内放下的摘要段落顺序移至右栏顶部，之后依次为核心创新和未来展望。两段分别扩写为456字、440字；工程验证、流程图、界面和其他栏目保留。
- 顶板与整板PDF均为150dpi CMYK，含TrimBox/BleedBox与隐藏Unicode文本层。CMYK为通用转换，正式印刷仍请制作方确认刀模、ICC/RIP及打样。
- V18、V17与V5/V6稳定版本均保留，未覆盖。

## 历史校稿（V18）

- 校稿印刷候选（独立归档，不覆盖稳定路径）：`final/exhibition_trifold_900x1340_150dpi_CMYK_v18.pdf`
- 带3mm临时出血 CMYK TIFF：`final/exhibition_trifold_900x1340_150dpi_CMYK_v18.tif`
- Trim尺寸RGB校样：`final/exhibition_trifold_900x1340_150dpi_RGB_v18.png`
- 预览图（含仅供校稿的折线标记）：`final/exhibition_trifold_900x1340_preview_v18.png`
- 复现脚本：`final/render_exhibition_board_v18.py`
- 技术路线图源：`final/technical_route_schematic.svg`（展板流程区以高分辨率图像按比例呈现）
- V18将“核心创新”和“未来展望”分别压缩为235字和239字；标题、校徽和社团标志纳入独立顶板。V17其它栏目、署名、UI及验证数据保持原版。
- 背景仍使用原始底图，顶板仅作用于画布顶部标题区。PDF含150dpi CMYK位图、隐藏Unicode文本层、TrimBox和3mm出血框。
- V18已由V19取代；正式印刷前请制作方核对刀模、出血规范、ICC/RIP色彩转换并打样。

## 历史校稿（V17）

- 校稿印刷候选（独立归档，不覆盖稳定路径）：`final/exhibition_trifold_900x1340_150dpi_CMYK_v17.pdf`
- 带3mm临时出血 CMYK TIFF：`final/exhibition_trifold_900x1340_150dpi_CMYK_v17.tif`
- Trim 尺寸 RGB 校样：`final/exhibition_trifold_900x1340_150dpi_RGB_v17.png`
- 预览图（含仅供校稿的折线标记）：`final/exhibition_trifold_900x1340_preview_v17.png`
- 复现脚本：`final/render_exhibition_board_v17.py`
- 技术路线图源：`final/technical_route_schematic.svg`（展板中以高分辨率 PNG 比例嵌入）
- V17按要求移除了标题项目编号，将项目范围行替换为社团/作者署名；以技术路线图替换左栏工作流程步骤，并将真实项目界面移回中栏原位；合并工程验证数据与性能边界为一个板块。移除了“对比优势”模块，保留“结果使用原则”。
- 字号相对V16进一步增大；背景直接使用原始底图。PDF含150dpi CMYK位图、隐藏Unicode文本层、TrimBox和3mm出血框。
- V17保留为历史校稿候选，不再标为最新。正式印刷前请制作方核对刀模、出血规范、ICC/RIP色彩转换并打样。

## 协作产物

- `screenshots/mylocalai-chat-home.png`：本地真实 UI 的欢迎空态主内容面板截图；未使用左侧会话/档案区域，未发送分析或搜索内容。截图采集事实详见 `screenshots/SCREENSHOT_NOTES.md`。
- `screenshots_v3/usage_workflow_strip.png`：由真实首页与原生输入框截图排版的两步使用流程；显示文本已填入但未发送，无真实分析/检索结果。来源与边界详见 `screenshots_v3/USAGE_WORKFLOW_NOTES.md`。
- `content_v2/COPY_V2.md` / `content_v2/SOURCES_V2.md`：文案池、事实来源与数据口径；校审引用不印在成品上。
- `content/BOARD_COPY.md`：含三栏文案、图名图注及审核来源标记的完整文字底稿；`[S#]` 仅供校审、不印在成品上。
- `content/FACT_CHECK.md`：事实核查、风险边界、赛事内容禁区自查。
- `backgrounds/trifold_bg_900x1340_150dpi.png`：文字/截图以外的浅色三栏科技背景底图（RGB）。
- `backgrounds/trifold_bg_preview.png`：带折线辅助标记的底图预览。
- `backgrounds/trifold_bg_notes.md` / `render_trifold_background.py`：背景设计说明及复现源。

## 版式暂行假设

正面按 900×1340mm，全宽三栏各 300mm。折线 x=300、600mm，线两侧各20mm为重要信息禁区。规格给出 140mm 标题区 +1120mm 主体区 =1260mm，与 1340mm 总高相差 80mm；本版暂按上下各留 40mm处理。**请提交印前前先找主办方/制作方确认成品总高、折页模板/展开尺寸、留边与出血。**

左上留项目编号框但未编造编号。收到主办方分配号后再填。

## CMYK 色彩重要提示

PDF/TIFF 是 Pillow 通用 RGB→CMYK 转换、没有印厂专用 ICC 校准、专色、黑版或总墨量控制；CMYK 模式本身不保证最终油墨颜色。请让制作方提供 ICC 或按他们的 RIP 流程转换并打样；不要未经校色直接批量印刷。
