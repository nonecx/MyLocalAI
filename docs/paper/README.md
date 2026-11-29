# docs/paper —— 中文 LaTeX 论文与可复现实验

论文：**《判定与生成分离：面向网络言论分析与谣言识别的确定性判定系统设计与实证评估》**

## 文件地图

| 路径 | 作用 |
| --- | --- |
| `main.tex` | 论文正文（XeLaTeX + ctex，17 页；中英文摘要、7 节正文、声明与参考文献） |
| `main.pdf` | 由 `main.tex` 编译的成品 |
| `MyLocalAI-论文.docx` | 由 `make_docx.py` 从 `main.tex` 生成的 DOCX 版本，随库提交；**改论文后需重新生成** |
| `generated/numbers.tex` | 正文所有数字宏，**由脚本从原始 JSON 生成，禁止手改** |
| `generated/table_api.tex` | 端到端结果表，同样自动生成 |
| `generated/table_topics.tex` | 五个真实话题的原始计量与两档关注度表，自动生成 |
| `experiments/dataset.json` | 40 条中文实验文本（四组各 10 条，含 `labeling_rubric`） |
| `experiments/bench_deterministic.py` | 确定性层基准（关注度/指纹/分层/风险分/护栏/韧性/空输入；指纹走生产管线、阈值取生产配置） |
| `experiments/bench_api.py` | 真实 API 端到端实验（消耗配额，产出 `data/api_summary.json`） |
| `experiments/bench_tests.py` | E1 规模统计 + 全量离线测试套件（产出 `data/tests.json`） |
| `experiments/bench_injection.py` | 提示注入实验脚本（**已就绪未运行**：2026-11-29 网关对生成型请求持续 5xx，数据待网关健康窗口补充） |
| `experiments/bench_baseline.py` | 直接询问基线脚本（同上未运行；支持 `--rubric` 公平对照臂） |
| `experiments/rebuild_api_summary.py` | 从 2026-11-25 运行的逐条记录重建 `api_summary.json`（统计全部由记录重算） |
| `experiments/make_tables.py` | 从 `data/*.json` 生成 `generated/*.tex` |
| `experiments/make_docx.py` | 把 `main.tex` 转成 DOCX（可选产物） |
| `experiments/_check_claims.py` | 论文硬编码数字 ↔ 原始数据的对账脚本（含 warm 均值一致性校验） |
| `experiments/_verify_pdf.py` | PDF 文本层核验（乱码/缺字/引用与标签完整性） |
| `data/` | 原始实验结果（JSON），论文数字的唯一来源（`deterministic/api_summary/tests.json`） |
| `figures/arch-1.png` | 架构图位图（`make_docx.py` 使用；PDF 里是 TikZ 矢量图） |

## 编译

```powershell
# 两次编译以正确生成交叉引用
xelatex -interaction=nonstopmode main.tex
xelatex -interaction=nonstopmode main.tex
```

需要 MiKTeX/TeX Live 的 `xelatex` 与 `ctex`（`fontset=windows` 用系统宋体/黑体）。
编译中间产物（`*.aux`、`*.log`、`*.out`、页面渲染 PNG）不入库。

## 复现实验

```powershell
# 1) 确定性层（不消耗 API 配额，约 1 分钟）
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\bench_deterministic.py

# 2) E1 规模与全量测试套件（不消耗 API 配额，约 5--6 分钟）
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\bench_tests.py

# 3) 端到端真实 API（消耗配额；需 .env 中配好密钥，12 条约 15--30 分钟，视网关拥塞而定）
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\bench_api.py --limit 12 --model deepseek-v4.1-flash

# 3') 若原始 api_summary 丢失，可由逐条记录重建（当前入库文件即由此生成）
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\rebuild_api_summary.py

# 4) 提示注入 / 直接询问基线（消耗配额；2026-11-29 网关故障未跑成，待网关健康窗口补充；
#    注入依赖第 3 步 api_summary 作未注入基线；基线 --rubric 构成公平对照臂）
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\bench_injection.py --limit 6 --model deepseek-v4.1-flash
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\bench_baseline.py --repeats 3 --model deepseek-v4.1-flash

# 5) 从原始数据重算全部数字宏与表格（幂等：无新实验结果时输出逐字节一致）
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\make_tables.py

# 6) 对账与核验
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\_check_claims.py
pdftotext -enc UTF-8 main.pdf main.txt
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\_verify_pdf.py
```

## 参考文献核验

2026-11-29 全量核查：21 条参考文献逐条验证存在性与元数据（Crossref / ACL Anthology /
arXiv abs 页 / OpenAlex / 出版商与官方网站），**无 FAIL 条目**。核查要点：

- 原始 15 条全部 PASS；Ma 2016 的页码以 IJCAI 官方 PDF 印刷页定案为 3818–3824
  （官网列表页漏计参考文献页，写 3818–3823）。
- 2026-11-29 新增 6 条 2024–2026 文献（CaMeL/SaTML 2026、NAACL 2025 谣言检测、
  KDD 2025 间接注入基准、EMNLP 2024 格式约束、arXiv 2024 温度 0 不可复现、
  arXiv 2024 微博谣言检测），作者名均与 arXiv/ACL Anthology 原页逐一核对。
- 补充 DOI：Greshake 2023（10.1145/3605764.3623985）、RAGAS 2024
  （10.18653/v1/2024.eacl-demo.16）、NeMo 2023（10.18653/v1/2023.emnlp-demo.40）、
  Zheng 2023（NeurIPS 36: 46595–46623, DOI 10.52202/075280-2020）。

## 数据口径与边界

- E3/E4 端到端数据采集于 **2026-11-25**（模型 `deepseek-v4.1-flash`，温度 0、推理档位关闭，
  网关为共享服务、实验期间拥塞，延迟方差大，论文如实保留未剔除）；入库的 `api_summary.json`
  由该次运行的逐条记录重建，统计值全部由记录重算（原始汇总当年未入库且统计段被手改）。
- E1/E2 数据于 **2026-11-29** 固定种子重跑生成（`seed=20261125`，与论文一致）。
- 提示注入与直接询问基线两个实验的**脚本已就绪、数据未采集**（2026-11-29 网关对生成型
  请求持续 5xx），论文相应章节与摘要均未引用其数字，待网关健康窗口补充。
- E1 行数口径为**原始物理行**（含空行与注释行，等价 `wc -l`），由 `tests.json` 的
  `meta.loc_mode` 字段声明。
- 数据 JSON 的 `meta` 不含本机路径与内网地址（脚本已脱敏）；`models_experiment.json` 与
  `api_runs.jsonl` 为本地过程产物，不入库。
- 12 条样本的组别标注由作者单人按 rubric 完成，**无双人独立标注**，因此论文只报告
  描述性一致性，不报告准确率推断统计。
- 关注度评分里的 `y`（阅读量）是平台热度指数或转引口径，`E` 只适合同口径相对排序。
- `reachable` 档位在两批真实话题上均未让任何话题越过 66（0/5），论文按实测数据报告，
  不宣称换档位可以制造高关注。

## DOCX 说明

DOCX 为**随库提交**的导出物（2026-11-29 起改为入库，`.gitignore` 仅保留 `~$*.docx` 锁文件
规则），由脚本从 `main.tex` 生成——改完论文必须重新生成并随代码一起提交：

```powershell
.venv\Scripts\python.exe -X utf8 docs\paper\experiments\make_docx.py
```

依赖 `python-docx`（如缺：`.venv\Scripts\python.exe -m pip install python-docx -i
https://pypi.tuna.tsinghua.edu.cn/simple`）。脚本展开 `generated/*.tex` 宏与三张表，
图用 `figures/arch-1.png`。`make_docx.py` 默认写 `docs/paper/MyLocalAI-论文.docx`；若该
文件正被 Word/WPS 打开，脚本会改写到 `MyLocalAI-论文.updated.docx` 并打印告警（不会留下
半成品）。关闭阅读器后覆盖重命名即可：

```powershell
Move-Item 'MyLocalAI-论文.updated.docx' 'MyLocalAI-论文.docx' -Force
```
