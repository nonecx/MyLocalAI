# PRINT_HANDOFF_V9 — 核心创新版块整段替换

## 版本链
V6（版面重构）→ V7（双标志，logo-adder）→ V8（左栏项目背景/摘要全文，text-updater）→ **V9（本版：右栏核心创新全文，innovation-updater）**

## 改动内容
- 右栏 section 12「核心创新｜流程工程组合」原 3 条 bullet + caption 整段删除，替换为约 1100 字新文案，全文照排、一字不改，含引言段与 1–5 编号小标题（每条标题独立成行）。
- 排版：右栏单栏、正文 17pt（字高约 6mm，满足最小 5.5mm 要求）、行距 1.5，逐行断行绘制；可见像素与隐藏 PDF 文本层逐行一一对应（同 long_block 方案）。
- 版面位置：RX=624mm 起，正文 y≈559–759mm（逻辑 mm），未超出中栏/右栏安全区（620–880mm）与底部 1330mm 限界。
- 后续版块相应下移：13 应用前景 y=776、14 不足与反思 y=888、15 隐私授权 y=1078、16 下一步验证 y=1130；所有版块底部均在 1330mm 内。
- 未改动：标题区双标志（V7）、左栏项目背景/摘要（V8）、中栏全部内容。

## 文件
- 脚本：`render_exhibition_board_v9.py`（基于 v8 复制修改）
- 输出：`exhibition_trifold_900x1340_150dpi_CMYK_v9.pdf / _v9.tif / _RGB_v9.png / preview_v9.png`
- 稳定路径：`exhibition_trifold_900x1340_150dpi_CMYK.pdf` 已指向 V9
- 人工核对图：`innovation_check.png`（右栏 x 618–884 / y 514–775mm 裁切）

## 检查结果
- 折线/边缘安全区审计：191 个文本段全部通过（三栏 20–280 / 320–580 / 620–880mm，上下 10mm 边距）。
- 核心创新块底部 758.9mm < 下一版块 776mm，无重叠；全文无删减。
- PDF：TrimBox/BleedBox/ArtBox 正常，隐藏文本层 191 runs（UTF-16 Identity-H + ToUnicode，可搜索复制）。
- 渲染参数：5315×7913px @150dpi，3mm 出血，TIFF LZW CMYK。

## 遗留问题
- 正文 17pt 单栏在右栏内完整放下，未需扩大版块占位；字号已是本项目长文下限附近，如需再大字号须扩大版块。
- Pillow getdata deprecation warning（沿用 v7/v8 代码，无功能影响）。
