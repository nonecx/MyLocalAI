# PRINT_HANDOFF_V15 — 三折展板（900×1340mm，150dpi）

## 版本链
沿用 V14 全部既有内容与布局数据；V15 本轮仅进行视觉样式排版微调，不修改、删减或增加任何已有展板文案。所有新增文件均以 `_v15` 命名；V14、原有稳定路径 PDF 与原始工作树均未改写。

## V15 样式调整
1. 将页面底色调整为亮浅蓝，并为左右栏添加柔和浅蓝底板；中央栏使用略浅的蓝白色作为视觉焦点，以提高三栏区分度。
2. 各栏目标题统一使用浅蓝横条、深蓝左侧强调色与加粗标题；标题字号由28pt微调为29pt。顶部导航栏同步改为浅蓝条，导航字号由23pt调至24pt。
3. 主体正文字号及原有排版尺寸保持不变，避免因放大字号导致密集文本挤压或溢出；原有徽标、截图、图表和右栏底部留白保留。
4. 中央“工程验证数据”栏目标题下移6mm，为既有图注留出清晰间距；没有增加文案填补右栏留白。

## 文案与版面检查
- 复现式 AST 对比结果：8/8 个正文赋值块（BG_TEXT、AB_TEXT、INNOV_TEXT、OUTLOOK_TEXT、DATA_ITEMS、left_items、right_items、flow）完全相等；75/75 个绘制调用字符串完全相等，差异为0。主代理另独立核对86处绘制字符串，差异同为0。
- 渲染脚本内置折边/边距审计通过：211条文本跨度通过三栏安全区及上下边距检查。
- 全板预览及中央图注高分辨率裁切已视觉复核：栏目层级清楚，图注与工程数据标题不再相压；未见文字裁切或越栏。右栏下方留白按要求保留。

## 印前文件与属性
- RGB校样：5315×7913px，RGB，150.012dpi（约900×1340mm裁切尺寸）。
- CMYK TIFF：5351×7949px、CMYK、150dpi；包含四边各18px（约3mm）临时出血。
- CMYK PDF：15,817,101 bytes；已核对 `/DeviceCMYK`、`TrimBox` 与 `BleedBox`，保留可搜索Unicode隐藏文本层。
- PDF MediaBox/BleedBox：2568.48×3815.52pt；TrimBox/ArtBox：[8.64, 8.64, 2559.84, 3806.88]pt。
- Pillow `Image.getdata()` 弃用警告不影响当前渲染。

## V15 文件清单
- `render_exhibition_board_v15.py`：可复现的样式渲染脚本。
- `exhibition_trifold_900x1340_preview_v15.png`：含折线标记的整板审核预览。
- `exhibition_trifold_900x1340_150dpi_RGB_v15.png`：全分辨率RGB校样。
- `exhibition_trifold_900x1340_150dpi_CMYK_v15.tif`：CMYK/LZW印刷TIFF。
- `exhibition_trifold_900x1340_150dpi_CMYK_v15.pdf`：CMYK印刷PDF。

## 印前提醒
3mm出血为临时边缘延展；正式印刷前请制作方确认刀模、折线方向及ICC/RIP色彩转换。展板仍为高分辨率栅格可见文字；PDF隐藏Unicode文本层仅用于搜索/复制，并非矢量字。