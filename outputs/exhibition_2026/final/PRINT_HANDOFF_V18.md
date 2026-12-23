# PRINT_HANDOFF_V18 — 三折展板（900×1340mm，150dpi）

## 本轮更新

- “核心创新”压缩为235字，“未来展望”压缩为239字（Unicode字符计数，含标点；两段分别≤250字）。摘要保留应用组合、模型与代码分工、三条独立分析链、深读约束、来源留痕、评估计划、运行验证和后续扩展边界。
- 标题/校徽/社团标志构成独立顶板：x=20–880mm，y=8–145mm；浅蓝填充与细边框，原有标题、校徽和社团标志保持位置，标题区域后有分隔线。板面其余区域保持原底图。
- V17其余文字、工作流程图、UI位置、工程验证和性能内容沿用，不作修改。

## 检查结果

- 渲染脚本：`render_exhibition_board_v18.py`。
- 文案Unicode字符数：核心创新235；未来展望239。
- 文字安全区审计：161个文字跨度通过。
- 画布：5315×7913px，RGB，150dpi；预览1200×1787px。
- CMYK TIFF：5351×7949px（含3mm临时出血），150dpi。
- CMYK PDF：单页；含DeviceCMYK、TrimBox和BleedBox。TrimBox约900×1340mm，出血边缘约3mm。
- 目视预览：顶板、徽标与标题无重叠；其余三栏布局保持，右栏精简后留白增加。
- CMYK采用通用RGB→CMYK转换，未使用印厂专用ICC；正式印刷前仍需制作方核对刀模、RIP/ICC及打样。

## 输出

- `exhibition_trifold_900x1340_150dpi_CMYK_v18.pdf`
- `exhibition_trifold_900x1340_150dpi_CMYK_v18.tif`
- `exhibition_trifold_900x1340_150dpi_RGB_v18.png`
- `exhibition_trifold_900x1340_preview_v18.png`
- `render_exhibition_board_v18.py`
