# PRINT_HANDOFF_V19 — 三折展板（900×1340mm，150dpi）

## 修改摘要

- 顶板沿用V17原展板风格：浅蓝底、轻圆角、蓝色细边和强调条。校徽置左、社团标志置右；保留原项目名称、副标题、项目属性和署名。
- 背景、摘要字体调至22pt。背景正文完整保留在左栏；摘要依原文段落顺序拆分，左栏放入前两段，余下约210字符作为“摘要（续）”移至右栏顶部。右栏续文之后依次为“核心创新”和“未来展望”，两块仍处于最末。
- 核心创新456字、未来展望440字（Unicode字符数，含标点）；内容依据V17文案及论文已核实技术事实扩写，保留准确率与端到端验证边界。
- 工程验证数据、流程路线图、真实UI、项目其它文字与V18保持原文。

## 检查与印前

- 渲染画布：5315×7913px，RGB，150dpi；整板预览1200×1787px。
- CMYK TIFF：5351×7949px（含约3mm出血）。整板CMYK PDF单页并通过文字安全区审计（174个文字跨度）、TrimBox/BleedBox预检。
- **独立顶板PDF已单独生成**：Trim尺寸约900×150mm，另含约3mm出血；CMYK PDF含4个顶板文字运行、TrimBox及BleedBox。另有顶板单独RGB PNG与CMYK TIFF。
- 高分辨率预览检查：顶板标志与文字无重叠；左栏摘要终止于设计目标前，摘要续文在右栏创新/展望之前；右栏顺序为“摘要续文→核心创新→未来展望”，无明显越界或裁切。
- CMYK是通用RGB转换，未使用印厂ICC。印刷前请制作方复核刀模、裁切、折线及RIP/ICC，并先打样。

## 交付文件

- `exhibition_top_panel_900x150_150dpi_CMYK_v19.pdf`（独立顶板PDF）
- `exhibition_top_panel_900x150_150dpi_CMYK_v19.tif`
- `exhibition_top_panel_900x150_150dpi_RGB_v19.png`
- `exhibition_trifold_900x1340_150dpi_CMYK_v19.pdf`（整板集成版）
- `exhibition_trifold_900x1340_150dpi_CMYK_v19.tif`
- `exhibition_trifold_900x1340_150dpi_RGB_v19.png`
- `exhibition_trifold_900x1340_preview_v19.png`
- `render_exhibition_board_v19.py`
