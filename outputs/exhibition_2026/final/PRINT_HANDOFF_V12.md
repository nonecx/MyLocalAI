# PRINT_HANDOFF_V12 — 三折展板（900×1340mm，150dpi）

## 版本链
v6 → v7（双标志）→ v8（项目背景/摘要全文）→ v9（核心创新全文）→ v10（未来展望全文）→ v11（删除「不足与反思」「隐私授权」）→ **v12（本次：删除「研发迭代｜按资料重构」）**

## V12 改动内容
基于 `render_exhibition_board_v11.py` 复制出 `render_exhibition_board_v12.py` 后修改：

1. **彻底删除**中栏 section 09「研发迭代｜按资料重构」的全部绘制代码：
   - `section(CX,970,"09","研发迭代｜按资料重构")`（标题+分隔线）
   - 4 张迭代阶段卡片（`stages` 列表 + 绘制循环：9月下旬｜特征分析、10月｜证据核查、10月底—11月初｜工程底座、11月中下旬｜能力扩展，含卡片边框/底色/文字）
   - `caption("图4｜据报告/日记归纳；阶段非官方版本号或迭代轮数。",CX,1075,PW)`
   - 隐藏文本层条目随 text()/caption() 调用一并消失（PDF 文本层 206 → 196 条，差 10 条正好对应：1 标题 + 4 卡片标题 + 4 描述 + 1 caption）
2. 未新增任何内容；腾出区域保持留白。未改动「工作流程步骤1–4」「工程验证与性能边界」等其它内容。
3. 输出文件名全部 _v11→_v12；PDF Info 标题改为「MyLocalAI 三折展板 V12」；稳定路径 `exhibition_trifold_900x1340_150dpi_CMYK.pdf` 现指向 V12。

## 版面留白情况（中栏）
- 「08 真实项目界面」图3 caption 之后，原 09 区域（约逻辑 y 960–1100mm，物理 y ≈ 945–1082mm）现为整片背景色留白。
- 「10 工程验证与性能边界」位置未动（标题物理 y≈1082mm），与上方留白自然衔接。
- 左栏、右栏未做任何改动。

## 内置安全检查（渲染时自动执行，全部通过）
- Innovation overflow 检查：ends 758.9mm < 1330 ✓
- Outlook overflow 检查：ends 1041.9mm < 1330 ✓
- `audit_fold_safety()`：196 条文本跨页/折线安全边界全部通过（折叠带 20mm、上下边距 10mm）✓
- TEXT_LAYER 最少 100 条检查 ✓
- PDF preflight：MediaBox/CropBox/BleedBox/TrimBox/ArtBox + 隐藏 Unicode 文本层写入成功 ✓
- 渲染日志：`done (5315, 7913) dpi 150 bleed px 18 fold/edge-safe text spans 196`

## 区域消失证据
- `rd_removed_check.png`：中栏原 09 区域裁图（物理 y≈932–1118mm），显示整片留白 + 下方「10 工程验证与性能边界」完好。
- PDF 隐藏文本层检索：「研发迭代」「按资料重构」「特征分析」「情绪/攻击」「图4」均不存在；「工作流程」「工程验证」仍存在。
- v11 vs v12 像素对比：原 09 区域有差异（内容被移除），「10」标题区无差异。

## V12 输出清单
| 文件 | 用途 |
| --- | --- |
| `exhibition_trifold_900x1340_150dpi_CMYK_v12.pdf` | 印刷 CMYK PDF（含出血 3mm、隐藏可检索文本层）|
| `exhibition_trifold_900x1340_150dpi_CMYK.pdf` | **稳定路径，指向 V12** |
| `exhibition_trifold_900x1340_150dpi_CMYK_v12.tif` | 印刷 TIFF（LZW）|
| `exhibition_trifold_900x1340_150dpi_RGB_v12.png` | RGB 全分辨率 |
| `exhibition_trifold_900x1340_preview_v12.png` | 低分辨率预览（含折线标记）|
| `rd_removed_check.png` | 中栏原 09 区域裁图（证明该区域已消失、留白确认）|
| `render_exhibition_board_v12.py` | 可复现渲染脚本 |
| `rd_removed_check_crop.py` | 裁图辅助脚本 |

## 遗留问题 / 提醒
1. 中栏、右栏版块编号不再连续（中栏 06–08、10，右栏 11–13）；如需重排编号请后续版本决定（本次未改动，避免影响其它栏位）。
2. 右栏顶部导航条文字仍为「对比优势 · 前景与反思」（v11 遗留问题，沿用）。
3. Pillow `getdata()` DeprecationWarning（不影响输出，v10 起沿袭）。
