# PRINT_HANDOFF_V14 — 三折展板（900×1340mm，150dpi）

## 版本链
v6 → v7（双标志）→ v8（项目背景/摘要全文）→ v9（核心创新全文）→ v10（未来展望全文）→ v11（删除「不足与反思」「隐私授权」）→ v12（删除「研发迭代｜按资料重构」）→ v13（新增论文工程验证数据）→ **v14（本次：顶部导航文字修正、右栏留白微调；其余文案与数据保持不变）**。

## V14 改动
基于 `render_exhibition_board_v13.py` 的完整内容，保留前任半成品 `render_exhibition_board_v14.py` 中的有效改动并完成输出版本切换：

1. 右栏导航从「对比优势 · 前景与反思」改为「对比优势 · 前景与展望」，与当前保留的版块一致。
2. 右栏「核心创新」标题位置从逻辑 y=518mm 下移至 532mm；「未来展望」从 y=776mm 下移至 788mm。两段已确认正文及所有数值未增删修改。实际渲染检查：核心创新正文底界约 772.9mm；未来展望正文底界约 1053.9mm，低于 1330mm 安全边界。保留未来展望以下约 276mm 的空白，不为填满而强行塞入内容；创新与展望之间仍保留清晰间距。
3. `section()` 的编号参数本来不绘制到画面；源码编号审计为左栏 03–05、中栏 06–10、右栏 11–13 连续。按要求未改动该渲染机制。
4. 其余文案、数据、图表、Logo、栏布局均沿用 V13；没有新增或删除任何内容。
5. PDF Info 标题与输出归档更新为 V14，稳定路径 PDF 指向 V14。

## 检查结果
- 脚本渲染完成：5315×7913px、150dpi、18px（约3mm）临时出血。
- 内置 `audit_fold_safety()`：**211 条文本跨度**通过三栏安全区（x=20–280 / 320–580 / 620–880mm）、折线禁区与上下10mm边距检查。
- 核心创新底界约772.9mm、未来展望底界约1053.9mm，均未越过1330mm底边安全上限。
- PDF preflight 成功：单页；MediaBox/BleedBox 2568.48×3815.52pt；TrimBox/ArtBox [8.64, 8.64, 2559.84, 3806.88]pt；隐藏文本 runs=211。
- `pdfinfo -box` 核实 PDF 标题为「MyLocalAI 三折展板 V14」、页面框正常；`pdftotext` 检索确认「对比优势」「核心创新」「未来展望」「工程验证数据」等文本均可搜索。
- `final_overview.png` 已检查：三栏、双标志、图表和文字均正常；右栏底部留白明确保留。
- Pillow 沿袭警告：`Image.getdata()` 将在 Pillow 14 弃用，目前不影响渲染。

## 输出文件
- `exhibition_trifold_900x1340_150dpi_CMYK_v14.pdf`：归档 CMYK PDF（3mm临时出血、可搜索隐藏文本层）。
- `exhibition_trifold_900x1340_150dpi_CMYK.pdf`：稳定路径，当前指向 V14。
- `exhibition_trifold_900x1340_150dpi_CMYK_v14.tif`：CMYK/LZW TIFF。
- `exhibition_trifold_900x1340_150dpi_RGB_v14.png`：全分辨率 RGB 校样。
- `exhibition_trifold_900x1340_preview_v14.png`：含折线标记的预览。
- `polish_before_after.png`：V13 / V14 并排对照。
- `final_overview.png`：V14 整板 800px 宽预览。
- `render_exhibition_board_v14.py`：可复现渲染脚本。

## 印前提醒
沿用既有交接提醒：3mm出血为临时边缘延展，正式印刷前请制作方确认刀模、折线方向及 ICC/RIP 色彩转换。展板仍是高分辨率栅格可见文字，PDF 隐藏 Unicode 文本层用于搜索/复制，并非矢量字。
