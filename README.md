# MyLocalAI —— 网络言论智能分析与谣言识别

对一段网络文本（评论、帖子、聊天记录）做**多维度分析与风险判定**，并提供可交互的展示网站
和可被 MCP 客户端接入的谣言识别 Agent。全部靠**提示词工程 + 大模型 API** 实现，无需 GPU。

## 目录结构

```text
.
├── src/mylocalai/              唯一的包（pip install -e . 后 import mylocalai.*）
│   ├── core/
│   │   └── tiering.py          四档言论分层的唯一实现（classic.judge 与 verdict 共用）
│   ├── llm/                    LLM 网关（唯一构造路径）
│   │   ├── llm_client.py       提供方成组绑定 + 配置自检 + 备用链路 + JSON 稳健解析 + 进程级真实用量计数（M4）
│   │   ├── llm_cache.py        进程内结果缓存（同请求只调一次）+ 请求级时长预算
│   │   ├── adapter.py          LangChain 聊天模型构造（Agent 侧，同源同一网关）
│   │   └── providers.json      提供方表（密钥/地址/模型/能否关思维链）——改这里而非改代码
│   ├── config/                 统一配置加载（叶子层）
│   │   ├── config_loader.py    JSON 配置加载器（失败退回默认 + 告警）
│   │   ├── prompt_config.py    提示词与枚举白名单的加载（整套替换 + 增量覆盖）
│   │   ├── rules.py            判定口径/信源名单加载（阈值等全部外置）
│   │   ├── verdict_rules.json  分层阈值/风险分阈值/封顶/抬分锚点/稳定性/话术权重
│   │   └── sources_registry.json  信源分级名单与官方/非官方站名表——改这里而非改代码
│   ├── retrieval/              联网取数基础设施
│   │   ├── search.py           搜索聚合（多源装配/反爬冷却/RSS/降级六态）
│   │   ├── search_sources.json 结构化检索源清单（API 源 + rss_sources 段，改这里而非改代码）
│   │   ├── browser.py          受控浏览（原文抓取约束）
│   │   ├── dns_fallback.py     DNS 兜底
│   │   └── sources.py          域名分级/站名归一（名单读 config/sources_registry.json）
│   ├── classic/                classic 引擎
│   │   ├── language.py         情感 + 攻击性分析（提示词与白名单可外置，越界回退）
│   │   ├── logic.py            逻辑关联性与谬误分析
│   │   ├── judge.py            核心裁判：并行三模块 → 四档结论 → 报告
│   │   └── report.py           报告生成（API 失败回退本地模板，永不抛异常）
│   ├── rumor/                  谣言识别 Agent（联网取证、受控浏览、确定性打分）
│   │   ├── agent.py / verdict.py / evidence.py / state.py / tools.py / ...
│   │   ├── mcp.py              MCP 服务器封装（python -m mylocalai.rumor.mcp）
│   │   ├── prompts.json        Agent 提示词与枚举白名单——改这里而非改代码
│   │   └── README.md           Agent 的详细说明（证据本、受控浏览、MCP、降级行为）
│   ├── attention/              关注度评分、现象判读与深读（确定性公式 + 形态判读 + 受控生成）
│   │   ├── attention.py        E/S 确定性公式、参数档位、derive_signals 结构化信号
│   │   ├── phenomenon.py       现象判读：五档形态 + 判读句 + 可复算依据（纯函数，零 LLM）
│   │   ├── estimate.py         话题联网估参（产出 x/y/z，带 estimated/quality 口径）
│   │   ├── attach.py           关注度挂载器（入口层接到 classic 结果上；classic 不 import attention）
│   │   ├── deep_read.py        深读主流程（触发判定、受控生成、回退、物理隔离）
│   │   ├── deep_read_guard.py  后处理护栏（议题封闭/证据/L3 挂靠/禁词，代码实现）
│   │   ├── attn_rules.json / deep_read_rules.json / society_issues.json / prompts.json
│   │   └── README.md           关注度、现象判读与深读的完整说明（公式、形态、触发、护栏、隔离）
│   ├── dossier/                档案库（SQLite 单文件 + WAL）
│   │   ├── store.py            连接工厂、schema_version 顺序迁移（v4 指纹表+话术标记表、v6 Profile 工作区、v7 材料批次、v8 监测订阅、v9 编排 plan/三轴列、v10 监测平台三表、v11 平台信息源与领域列、v12 巡检报告 scan_reports、v13 平台观测字段、v14 轮次成本 turn_costs + 批次原文到期列、v15 平台信息流时间/存量/深查结论列；双重判定 = 版本账本 + schema 实态核对，重编号/半途中断自愈补跑、UPDATE 回填不重放）、档案域七表 + 会话域三表 + 批次两表 + 轮次成本表
│   │   ├── profiles.py         Profile 工作区（多档案数据分家 + 角色，v6）
│   │   ├── batches.py          材料批次存储（v7）
│   │   ├── batch_summary.py    批次汇总纯函数（零 LLM，永不抛）
│   │   ├── subscriptions.py    监测订阅存储（v8）
│   │   ├── service.py          建档编排：结论卡片化落库、证据批次、recheck 版本化、六章节聚合与导出、初扫 markers 沉淀
│   │   └── insights.py         参谋三聚合纯函数：话术模式库 / 信源画像 / 周报（零 LLM，永不抛）
│   ├── assistant/              智能助手核心（对话 → 路由 → 工具 → 叙述 → 落库）
│   │   ├── loop.py             外层工具循环（事件流、单轮上限、轮预算 CHAT_TURN_DEADLINE_S、取消链）
│   │   ├── router.py           意图路由（chat_json + 封闭枚举 + 四层防护链，绝不猜）
│   │   ├── registry.py         工具注册表（schema 校验、权限分级、成本/延迟元数据）
│   │   ├── tools_verify.py / tools_heat.py / tools_memory.py / tools_chapters.py
│   │   ├── tools_evidence.py / tools_research.py / tools_authority.py
│   │   │                       取证三技能 / 资料收集 / 权威核验（只读对话能力）
│   │   ├── tools_source.py / tools_guide.py
│   │   │                       信源可信度速查 / 辟谣方法指南（第四波只读对话能力）
│   │   ├── tools_statistics.py / tools_compare.py / tools_timeline.py
│   │   │                       统计说法核查 / 档案对比 / 事件时间线（第五波专用只读对话能力）
│   │   ├── tools_batch.py      材料批次编排（阶段 2：同源分组 + 逐条核查 + 双预算）
│   │   ├── tools_monitor.py    领域监测编排（阶段 3：授权闸 + 检索 + 变化摘要）
│   │   ├── fingerprint.py      话术指纹纯函数（归一化/shingle/Jaccard——谣言库秒回的地基）
│   │   ├── reminders.py        被动提醒纯函数（档案年龄/热度变化 → 一行提示）
│   │   ├── context.py          上下文窗口构建器（12k 字符预算、裁剪与摘要）
│   │   ├── events.py           SSE 事件协议（封闭枚举：meta…done/error）
│   │   ├── session_store.py    会话域三表读写（sessions/messages/tool_runs）
│   │   ├── mcp_server.py       助手 MCP（python -m mylocalai.assistant.mcp_server）
│   │   ├── capabilities/       用户能力层：13 份人读 SKILL.md（头注释带 分类/适用角色，
│   │   │                       不注入模型；机器契约唯一来源=registry+对应 pipeline）
│   │   ├── skills/             技能执行层（SKILL.md 注入模型，注释头带 分类/服务能力）：
│   │   │                       取证三技能 domain/sources/evidence、资料收集 research/、
│   │   │                       权威核验 authority/、信源速查 source/、辟谣指南 guide/、
│   │   │                       第五波专用三技能 statistics/comparison/timeline
│   │   ├── workflow/           编排引擎（Agent工作流规格 §3 Router/Plan/Run）：registry
│   │   │                       （能力注册表 13 条 + 6 个横向工具裁定）、plan（expand_plan
│   │   │                       代码展开，claim-checking 六步复用 core/claim_workflow）、
│   │   │                       runner（三轴状态/拓扑步序/持久化包装）、claim（六步执行器：
│   │   │                       state 共享 + 传播取证首次接入 + compile_answer 答案编译）
│   │   ├── prompts.json        人设与固定话术（system 类提示词带 角色/目标/边界 三段结构，
│   │   │                       支持 ASSISTANT_PROMPTS_PATH/_EXTRA_PATH 覆盖）——改这里而非改代码
│   │   └── assistant_rules.json  路由模型/上限/预算/指纹阈值/信源画像阈值/拒绝词表——改这里而非改代码
│   ├── platform/                监测平台（巡检发现 → 热度估计 → 传播风险分级 → 信息流 → 巡检报告，代码判定不打分）
│   │   ├── store.py              平台域表读写（watch_queries/feed_entries/scan_runs/scan_reports + patrol_sources）
│   │   ├── runner.py             两阶段巡检编排（发现 → 初筛 → 深查 → 风险 → 落库 → 报告）
│   │   ├── report/               巡检报告技能（pipeline.py 三段式 + SKILL.md；LLM 只做语言组织与逻辑判断，不判真假）
│   │   ├── sources.py            检索源与用户自建 RSS/页面源（候选归一化去重）
│   │   ├── candidates.py         候选归一化/去重/热度输入（批内 URL 键只剥跟踪参数、保留身份参数；title_similarity 复用 dossier.store）
│   │   ├── events.py             确定性事件聚类（rule_v1：同话题/阶段/时间窗 + 标题 2-gram/指纹；资料页/聚合页单列）
│   │   ├── heat.py / risk.py     热度估计纯函数（有符号环比/五态增长状态）/ 传播风险分级纯函数（大模型不参与打分）
│   │   ├── domains.py            监控词与信息流领域（JSON 可配，代码不写死领域名）
│   │   ├── rules.py / scheduler.py / __main__.py  规则外置 / 巡检调度 / CLI 入口（python -m mylocalai.platform）
│   │   └── platform_domains.json / platform_rules.json  领域表与预算开关——改这里而非改代码
│   ├── web/                    FastAPI 网站 + static/（src/mylocalai/web/app.py）
│   │   ├── app.py              REST API 全貌（分析/关注度/对话/会话/档案/画像/Profile/批次/监测/监测平台）+ lifespan 调度（监测订阅 + 平台巡检）
│   │   ├── profiles_api.py     Profile 工作区 CRUD + 激活（v6）
│   │   ├── batch_api.py        材料批次 API + SSE 进度（v7）
│   │   ├── materials_api.py    上传文件内存解析（txt/md/csv/json，不落盘）
│   │   ├── monitor_api.py      监测订阅 API + 调度线程（v8）
│   │   ├── platform_api.py     监测平台 API（状态/信息流/预警/监控词 CRUD/巡检触发/信息源 CRUD 与试运行/领域/巡检报告；前缀 /api/platform，已挂载进 app.py）
│   │   └── static/             单一对话页的全部界面：index.html + shell.js（file:// 引导/服务状态）
│   │                           + chat.js/cards.js（会话、档案库、事件流与全部卡片渲染）+ chat.css
│   │                           + profiles.js（档案切换器）+ batch.js（材料批次面板）+ monitor.js（领域监测面板）
│   │                           + platform.js/platform.css（监测平台视图，index.html 已接线）
│   │                           + ui-polish.css（证据工作台视觉层）+ mobile.css（手机/平板小屏覆盖层，最后引入）
│   │                           + install.js / sw.js / manifest.webmanifest / icons/（添加到桌面：PWA 快捷入口）
│   ├── util/                   text_safety（代理项规整）/ console_io（stdio 规整）
│   └── cli.py                  命令行入口（python -m mylocalai.cli）
├── my_website/                 启动器（start.bat / start.sh，支持 --lan 开局域网）与说明，实际代码在 src/mylocalai/web/
├── scripts/                    仓库级辅助脚本（gen_pwa_icons.py：生成添加到桌面所需图标；
│                               audit_capability_usage.py：只读能力使用率审计）
├── tests/                      离线测试套件与真实 API 端到端脚本（import mylocalai.*）
├── docs/                       检验报告、修复说明、项目/研究报告与关注度标定报告；
│                               docs/paper/ 为中文 LaTeX 论文（main.tex + 实验脚本 + 原始数据）
├── pyproject.toml              src 布局包定义（pip install -e .）
└── archive/                    遗留资产归档区（2026-10-30 清场建立，不入库）
```

依赖方向只有一条：`core ← llm ← retrieval ← {classic, rumor, attention} ← {dossier, assistant} ← platform ← web/cli/mcp`；
classic / rumor / attention 互不 import，dossier/assistant 不得被上游反向 import
（`tests/test_import_rules.py` 用 AST 锁定）。

## 快速开始

```bash
# 1. 建虚拟环境并安装依赖（可选依赖见 requirements.txt 注释），再可编辑安装本包
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe -m pip install -e .            # src 布局：import mylocalai.* 全仓库可用

# 2. 配置密钥：复制样例文件后填入自己的 Key
cp .env.example .env        # Windows PowerShell: Copy-Item .env.example .env

# 2b. 首次运行授权（默认 fail-closed，不授权就不落盘、不外发）
#     保存三类数据 + 授权外部提供方，均在 data/privacy_preferences.json（不入库，见下）
#     网页端：顶栏「设置」→「隐私与授权」→ 开「允许外部处理」总开关；在「内置联网服务」
#     中分别授权「公开网页搜索」(public-search) 和「公开网页读取」(public-web)，需要外部模型时
#     再在「模型提供方」中勾选对应项 →「保存隐私授权」；保存后立即生效、无需重启服务；
#     localhost / 127.0.0.1 / ::1 的提供方视为本地、自动放行；数据保留三项本期不在面板里改
#     （保存时原值回传）
#     GET  /api/privacy/preferences   查看当前授权
#     PUT  /api/privacy/preferences   设置（面板保存走这条；也可 curl 直调）
#     数据保存三类开关（results / raw_input / external_cache）与保留天数在同一个 JSON 里：
#     raw_input 关闭时批次文本、URL 抓取正文与由材料摘要派生的默认标题都不落库；
#     external_cache 关闭时证据正文（snippet）不落库（URL/标题/立场等短元数据仍保留）。
#     偏好变更只影响后续写入、不追溯删除历史；历史数据用清理入口（只清到期行）：
#     GET  /api/privacy/cleanup/preview   按类别预览逐表到期行数（dry-run，不改数据）
#     POST /api/privacy/cleanup           仅清理已到期行，返回逐表 removed 计数（幂等）
#     服务内还有保留策略维护线程（默认每小时一轮、幂等；MYLOCALAI_MAINTENANCE_INTERVAL_S 可调）
#     技能资源模式：设置 → 技能 → 常规 / 最大功率；或直接读写
#     GET/PUT /api/skills/preferences。最大功率将技能配额和回合总时限抬到安全上限（3600s），
#     用户可随时停止；隐私授权、单页安全参数与判定阈值保持不变。

# 3. 自检 + 跑一次分析
.venv/Scripts/python.exe tests/smoke_api.py            # 配置自检 + 连通性
.venv/Scripts/python.exe -m mylocalai.cli --text "气死了！听说自来水被人下毒了，官方根本不敢说！"

# 4. 谣言识别 Agent（联网取证）
.venv/Scripts/python.exe -m mylocalai.rumor "网传喝隔夜茶会致癌，转给家人看看！"

# 5. 展示网站
双击 my_website/start.bat，或看 my_website/README.md 的命令行方式
#    Linux / macOS：cd my_website && ./start.sh（端口用 PORT= 覆盖，解释器用 PYTHON= 覆盖）
#    默认只监听本机：python -m uvicorn mylocalai.web.app:app --host 127.0.0.1 --port 8000
#    手机/平板也要用（配合「添加到桌面」）：加 --lan 换成 0.0.0.0 并打印局域网地址
#      my_website/start.bat --lan      # 或 ./start.sh --lan
```

网页左栏的「档案库」默认收起，以便快速到达聊天输入框；点击标题旁的「展开/收起」按钮可查看档案列表。档案条目本身也可用键盘聚焦并展开详情，详情区域会在侧栏内部滚动，不会无限撑开页面。

`.env` 的基础选择变量是 `LLM_PROVIDER`（默认 longcat），并按该提供方配置对应密钥与接口地址。提供方各自的 `*_MODEL`（例如 `LONGCAT_MODEL`、`DEEPSEEK_MODEL`）可指定运行模型；密钥、接口地址、模型名仍按提供方成组解析，密钥与提供方不匹配时启动自检会直接报错，不会静默把请求发到别家。完整变量说明见 `.env.example` 与 `src/mylocalai/rumor/README.md`。

除了改 `.env`，也可以在网页上配置：顶栏「设置」→「模型」Tab 维护提供方、模型目录与密钥（保存在本机 `data/model_secrets.json`，接口只回掩码）。模型卡会标明**面板所选模型**并允许直接「设为当前模型」；运行时若提供方的 `*_MODEL` 环境变量覆盖面板选择，界面会另外说明**运行时生效模型**及检查方向。设为当前提供方时，同提供方会保留当前面板模型；切换到另一提供方则不预选目录首项，而由运行时依次解析环境变量、存储选择、可用内置模型，最后才回退到目录首个启用模型。模型优先级为：当前提供方对应的 `*_MODEL` 环境变量 → 面板已选/存储模型 → 内置模型 → 模型目录中第一个启用模型（仅末级回退）；因此目录排序不会覆盖显式选择或可用的内置默认模型。

设置弹层中的「隐私与授权」和「技能」页在内容超过窗口高度时可在右侧内容区纵向滚动，保存按钮不会被弹层边界裁掉。

保存既有提供方或切换当前提供方时，如模型目录有未保存草稿，界面会先确认；取消确认不会发出写请求。模型目录重命名通过单次原子更新完成：若旧 ID 是当前模型，且重命名后的模型仍启用，则当前选择随之迁移；若新模型被禁用，则清除该显式选择，运行时依模型优先级回退到可用内置模型或首个启用模型。目标 ID 冲突会拒绝且保留旧模型。输入类型必须至少选择一种，全部取消时会提示错误，不再静默改回文本。

该 Tab 顶部有一张**密钥体检卡**，显示当前运行时密钥来源——环境变量 / 设置面板保存 / 未配置；未配置时分析链路将以降级模式运行、证据发现不可用，卡片会直接提示先选提供方并填密钥。

提供方与模型都带「启用」开关（2026-12-06，N11/N12）：`enabled=false` 的提供方/模型**不参与主链与备用链**（在发起任何外发之前拦下、零调用零计费），`set_active` 会拒绝停用目标并给中文原因；删除提供方是 models.json + secrets.json 的**可回滚双文件流程**（任一步失败还原配置并清理残留密钥，同 ID 重建不会复用旧密钥）。

## 两条分析路径

| | classic（网站默认 / `main.py`） | agent（谣言识别） |
| --- | --- | --- |
| 做什么 | 情感 + 攻击性 + 逻辑三路分析 → 规则引擎四档结论 → 报告 | 七路分析 + **联网搜索证据本** + 受控浏览原文 → 标签 + 0-100 风险分 |
| 结论 | 高度疑似水军/煽动性言论、疑似情绪化谣言、理性探讨、情绪化宣泄/普通网络争论 | 高风险谣言、疑似谣言、存疑待核实、低风险、无可核实陈述 |
| 判定来源 | 代码里的 if-else（**大模型不参与打分**） | `verdict.assess` 纯函数（**大模型不参与打分**，注入改不动） |
| 耗时 | 约 10-30 秒 | 约 30-120 秒（含联网） |

两条路径都有降级：单模块失败不影响整体，报告回退本地模板，Agent 超时只用已完成组件。

**关于"同输入同结论"的适用范围**：可复现靠的是进程内结果缓存（同请求只真正调用一次），
所以范围是**同一进程、缓存 TTL（默认 900 秒）内、且检索层拿回同一批证据条目**。进程重启、
多进程/多 worker 部署、TTL 过期、条数淘汰之后，上游模型的采样漂移会重新显现——上游不认 seed，
这一点工程侧只能收敛、无法根除。agent 模式还会受检索结果本身变化的影响。

## 检索层：源优先级、反爬冷却与降级六态（2026-11-25）

`src/mylocalai/retrieval/search.py` 是全部联网检索的唯一入口（`search_all`），
2026-11-22 的实测暴露了它的短板：中文搜索引擎反爬（百度 302 跳 `wappass`、Bing 同意页、
360/Sogou 风控页）会让发现层拿到 0 条，**而旧口径把"被拦截"显示成"没查到"**——这比模型不够强
更致命。本节的四项改动就是针对它：

**① 源优先级**：结构化源优先于网页解析源，顺序固定为
`search_sources.json` 的 API 源（`sources`，bing/bocha）→ RSS/Atom 源（`rss_sources`）→
网页解析源（`RUMOR_SEARCH_BACKENDS=so360,toutiao,baidu`，默认）。结构化源结果稳定、无验证码，
是生产推荐形态；一个结构化源都没启用时只装配默认网页解析源（既有守卫用例锁定）。

**网页源后备（2026-12-19）**：实测 360 主源会间歇性返回人机验证页并进入 1800 秒冷却，
百度则稳定 302 跳安全验证；只有 `so360,baidu` 两源时，监测平台巡查会连续多轮 0 候选。
默认网页源因此改为 `so360,toutiao,baidu`：新增 `ToutiaoProvider`（`so.toutiao.com`
服务端渲染结果页），在 360/百度不可用时仍返回与监控词相关的候选；其 `/search/jump`
跳转链接会逐层还原真实 http(s) URL，非 http(s) 目标丢弃，自身 403/验证页与 360 共用冷却表。
`RUMOR_SEARCH_BACKENDS=so360,baidu` 可显式关闭该后备；`search_all` 的 `engines` 会如实给出
`toutiao` 槽位（`ok/count/blocked/reason`）。

**② 反爬识别与冷却**：共用判定 `detect_verification_page()` 三路信号任一命中即算拦截页——
关键词（`wappass`/`captcha`/`geetest`/安全验证/人机验证/异常流量/`unusual traffic`/
`before you continue`）、结构特征（captcha 容器、`challenge` 表单、滑块容器）、
正文长度阈值（去脚本样式后的可见正文 < 400 字符且解析不出结果）。命中后该源进入冷却：
时长由 `search_sources.json` 顶层 `cooldown_seconds` 控制（默认 **1800 秒**，上限 86400），
冷却期内**零外发**，`engines` 里该源标 `blocked: true` + 中文 `reason`，到期自动恢复；
`/api/health` 的 `retrieval.cooldowns` 与返回体都如实可见（不静默、不抛异常）。

**③ RSS/Atom 源配置位**：`search_sources.json` 的 `rss_sources` 段，每条
`{name, url, enabled, weight, timeout_s, allow_domains, deny_domains}`；缺省（空列表）是合法配置。
XML 用标准库 `xml.etree.ElementTree` 解析（**不新增第三方依赖**），按查询关键词过滤条目、
按 URL 归一化去重、按域名白/黑名单过滤，`pubDate`/`published` 解析失败不抛（最差 `date=None`）；
单源失败只影响自己。国内可用的 RSS 源（政务/媒体/RSSHub 中转）**待实测**，仓库只给配置位与注释示例。

**④ 降级六态（`status`）**：`search_all` 返回体恒定带
`status / degraded / all_blocked / sources_configured / api_sources / rss_sources /
web_sources / degraded_reason`，每个 `engines{name}` 槽位带
`{ok, error, count, blocked, reason}`：

| `status` | 含义 | `degraded` |
| --- | --- | --- |
| `ok` | 有结果，所有源都成功 | false |
| `partial` | 有结果，但至少一个源失败/被跳过/被拦截 | true |
| `empty` | 确实查到 0 条（有源成功返回空结果）——**不是降级** | false |
| `all_blocked` | 0 条且全部源被反爬拦截——**"被拦截"不等于"没发现"** | true |
| `no_sources` | 没有可用源（未装配任何源；或只有网页解析源且全挂、API/RSS 都没配置） | true |
| `all_failed` | 0 条且所有源都失败（网络/解析错误，不是拦截） | true |

`sources_configured=false` + `api_sources=[]` 是"只有网页解析源、遇反爬无备用通道"的显式信号
（日志、`/api/health`、返回体三处一致）。上层已按同一口径接线：`rumor.collect_evidence` 把拦截
记成 `search_status=blocked_by_antibot`（不再是 `搜索无结果`）、`assistant` 的检索工具透传
`status/all_blocked/degraded_reason`、`platform` 的搜索发现源按 `degraded` 标降级并带中文原因。

## 关注度（Attention）评估

`src/mylocalai/attention/` 把"一件事有多少人关注"变成一个**确定性分数**，**不调用大模型、不联网取数**
（同一组输入离线必然复现同一分数）：

```
E = 100 * (1 - exp(-λ·S))
S = w_x·ln(1+x)/ln(1+x0) + w_y·ln(1+y)/ln(1+y0) + w_z·ln(1+z)/ln(1+z0) + ε
```

`x`=文章数量、`y`=文章阅读量、`z`=文章留言量；默认 `x0=100, y0=100000, z0=1000,
w=(0.2,0.5,0.3), λ=0.7, ε=1e-6`；约束 `w_x+w_y+w_z=1`、各权重 `>0`、`E∈(0,100)`。
`E>66` 进入「高关注」档并触发深读（严格大于才算）。

命令行：

```bash
.venv/Scripts/python.exe -X utf8 -m attn_agent.attention --x 1000 --y 100000000 --z 1000000 --json
```

**网页端已实现**（双击 `my_website/start.bat`：单页对话 composer 上方的「算热度」快捷面板，
填 x/y/z 后经结构化 `action={"name":"compute_heat","args":{x,y,z}}` 发一轮对话，纯公式、零 LLM）。
接口契约全部不变，只是页面入口由原「工具模式」页合并进对话页：

| 能力 | 接口 | 说明 |
| --- | --- | --- |
| 手动算分 | `POST /api/attention` | 对话页「算热度」面板填 x/y/z（等价于 `compute_heat` action），纯确定性返回 E、S、三个分项、档位、是否触发深读 |
| 话题联网估参 | `POST /api/attention/search` | 输入话题，`src/mylocalai/attention/estimate.py` 走真实检索估出 x/y/z 后算分；单页化后只保留接口，页面暂无联网估参入口 |
| 深读解读 | 上述两个接口的 `deep_read` 字段 | 触发时做**受控生成**：议题标签 + 张力 + 现象 + 反方 + 边界；`applicable=false` 是正常出口；LLM 不可用或被护栏全丢时回退本地模板并标 `degraded` |
| 分析记录内嵌 | `POST /api/analyze` 返回的 `attention` 字段 | classic / agent 两种模式都带一个确定性关注度分 |

命令行：

```bash
# 直接算分（默认档位 spec）
.venv/Scripts/python.exe -X utf8 -m attn_agent.attention --x 1000 --y 100000000 --z 1000000 --json

# 切换到「reachable」档位（拉高可达性，让真实头部话题能越过 66）
.venv/Scripts/python.exe -X utf8 -m attn_agent.attention --x 1000 --y 100000000 --z 1000000 --profile reachable

# 对高关注度话题生成深读解读（--no-llm 跳过模型调用，仅用本地模板）
.venv/Scripts/python.exe -X utf8 -m attn_agent.deep_read --query "某话题" \
    --x 1000 --y 100000000 --z 1000000
```

**参数档位**：`spec`（默认，即最初指定的参数）与 `reachable`（拉高可达性）。
切换档位会改变所有分数，属于口径变更，需显式选择；未指定时行为与引入档位机制前完全一致。

### 现象判读：同一 E 分，不同形态

`E` 是**标量**，只回答"多热"；`attention.phenomenon.classify_phenomenon(x, y, z)`
把 `derive_signals` 的三个比值翻成**形态判读**，回答"是哪一种热"：

```
spread           = x       传播广度（文章数）
engagement_ratio = z / y   参与深度（读的人里多大比例留言）
resonance        = z / x   共鸣强度（单篇平均留言）
```

**为什么需要它**：同一个 E≈48.53 的话题，可能是"多篇文章 + 深参与"的全网热议，
也可能只是"一篇文章引爆"。只按 E 分档，这两种事件会被判成同一结论——形态判读
只看比值结构、不看 E，两者正交（测试里用五组 E≈48.53 的输入锁定）。

| `archetype` | 档位名 | 判据（阈值全部外置） |
| --- | --- | --- |
| `broad_deep` | 全网热议 | 广度达标 且 参与深度达标（单篇共鸣达标为加强项） |
| `broad_shallow` | 广而浅·媒体议题 | 广度达标 且 参与深度未达标 |
| `narrow_deep` | 窄而深·圈层激辩 | 广度未达标 且（深度达标 或 单篇共鸣达标） |
| `single_point` | 单点引爆 | 广度未达标 且（单篇触达 ≥100 万 或 单篇留言 ≥500） |
| `low_attention` | 低度关注 | 广度、深度、单篇共鸣均未达标 |
| `unknown` | 无法判读 | 输入不足（`x<=0`）或输入非法（非有限实数/负数），不猜 |

默认阈值：`spread_min=20`（20 篇以上算"多篇在说"）、`engagement_min=0.002`
（读的人里 ≥0.2% 留言才算"参与深"）、`resonance_min=5`（单篇平均 ≥5 条留言）、
`single_point_reach=1e6`、`single_point_resonance=500`。全部在
`src/mylocalai/attention/attn_rules.json` 的 `phenomenon` 段（含五档中文档位名
`labels`），改阈值/改文案不改代码；缺段、类型错、JSON 坏时退回内置默认并在
`basis` 里留「口径告警」，不崩。

**返回字段**（固定键，便于单测逐项断言）：`archetype`（封闭枚举）/ `label`（中文短语）
/ `sentence`（一句人话判读，**必带「同口径相对 · 代理估计」限定**，禁止"全社会广泛关注"
这类绝对断言）/ `basis`（可复算依据，如 `x=30 ≥ 20（广度达标）`、`z/x=1.2 < 5（共鸣低）`）/
`ratios` / `confidence`（`high`/`medium`/`low`）/ `profile` / `proxy_flags`。

**代理值边界**：`x` 是检索命中的独立文章数（下限），`y`/`z` 是代理/估计值——所以判读
只适合同口径相对比较；`y<=0`（缺阅读量）时参与深度不可判，按广度与单篇共鸣**降级判读**
并把 `confidence` 降为 `low`；`z<=0` 时降为 `medium`；`x<=0` 或输入非法时给 `unknown`。
纯函数、零 LLM、零网络、不抛异常，退化输入绝不返回 inf/nan。

接线：`POST /api/attention`、`POST /api/attention/search`、`/api/analyze` 的 `attention`
字段、热度卡 `compute_heat`/`check_heat` 与 CLI 的 `attention_for_text` 都带 `phenomenon`；
网页热度卡里显示为一行「现象判读」（档位徽章 + 判读句），展开可看可复算的判读依据。
判读只是附加字段：**E、档位、risk_score、verdict 标签一律不变**。

### 深读（Deep Read）：受控生成

深读回答"为什么关注"。它**不参与任何打分**：是否触发由确定性代码决定，
解读文本不改 E、不改档位、不进 verdict、不写主分析缓存（物理隔离）。

**触发规则**外置在 `src/mylocalai/attention/deep_read_rules.json`（`DEEP_READ_RULES_PATH` 整套替换、
`DEEP_READ_RULES_EXTRA_PATH` 增量覆盖），四种模式：

| 模式 | 含义 | 默认档位 |
| --- | --- | --- |
| `absolute` | E **严格大于**阈值（等于不算） | `spec` 档（保留 E>66 原始口径） |
| `quantile` | 同批 Top-K%（当前话题在本批 E 里排进前 K%） | `reachable` 档 |
| `change_rate` | 环比增幅，**预留未实现**（恒不触发） | — |
| `any` | absolute 或 quantile 任一满足 | — |

`spec` 档实测 5 个真实头部话题 0/5 越过 66（问题 A），所以 `reachable` 档默认改
`quantile`；切档位是显式行为，未指定时与改造前逐位一致。判定是纯函数
`should_deep_read(scores, profile, rules)`，不碰 LLM、可单测。

**输入信号**：`attention.derive_signals(x, y, z)` 派生 `engagement_ratio`（z/y，参与深度）、
`spread`（x，传播广度）、`resonance`（z/x，单篇平均留言）、`share_x/y/z`（三项占 S 比例）、
`profile`、`proxy_flags`，全部随 prompt 给模型——只给一个 E 值时模型只能复述"关注度高"。

**封闭议题清单**：`src/mylocalai/attention/society_issues.json`（40 个中性命名的中文议题，
每项含 `tension_a_hint`/`tension_b_hint`/`include`/`exclude`）。LLM 只能从清单里选
`issue_tags`，不得自创 id；清单外一律归 `other`。写坏时退回内置最小默认
（`info_transparency_trust` + `other`）并留告警。

**输出 schema**（`applicable=false` 是**必须支持的出口**：纯情绪/纯事实/证据不足时
输出 `{"applicable": false, "reason": "..."}`，不为"有输出"而编）：

```json
{
  "applicable": true, "degraded": false,
  "issue_tags": [{"id": "info_transparency_trust", "confidence": "medium", "evidence_ids": ["e3","e5","e7"]}],
  "tensions": [{"a": "信息发布节奏", "b": "公众知情需求", "evidence_ids": ["e3","e7","e9"], "level": "L3"}],
  "phenomena": [{"text": "多条发言指向通报时间晚于网络传闻", "level": "L1", "evidence_ids": ["e3","e5","e7"], "count": "7/12"}],
  "counter_reading": {"text": "3 条发言认为质疑源于误解", "evidence_ids": ["e11"]},
  "boundary": {"scope": "sample", "sample_size": 12, "proxy_flags": ["y_proxy"]},
  "uncertainty": ["代理阅读量口径为估计值，E 仅同口径可比"]
}
```

**后处理护栏**（`src/mylocalai/attention/deep_read_guard.py`，不依赖模型自觉，全部代码实现）：
议题封闭性（清单外 → other/low 或丢弃）、证据有效性（无效 `evidence_id` 剔除，
剔除后为空 → 丢条目）、L3 挂靠（全篇无 L1/L2 时 L3 降级为显式不确定性）、
禁词禁归因（`banned_patterns` 正则：具体主体归因 / 样本推普遍 / 价值判断 / 预测，
命中整段丢弃并记 `guard_dropped`）、反方必填、字数上限（超限截断 + uncertainty 追加）。
任何条目被丢弃 → `degraded=true`。

**降级行为**：LLM 不可用或输出被护栏全丢 → 本地模板回退（按结构化字段拼接，
不做自由生成），`degraded=true`，`degraded_reason` 记录是 LLM 失败还是护栏丢弃。
前端据此显示「降级：本地模板」「未触发深读解读」「代理/估计值」三种徽章。

```bash
# 命令行分析时联网估算热度（需联网；失败自动退回占位值，不影响主流程）
python -m mylocalai.cli --attention-online "某段待分析的文本"
```

**读数边界（页面会原样标注）**：话题模式下 `x` 是检索命中的独立文章数（下限，不是全网总数），
`y`/`z` 是代理值——**没有任何站点公开文章级精确阅读量**（搜狐文末「阅读 ()」为空、
人民网文章页的 222 是模板占位），所以页面一律显示「代理 / 估计值」徽章，
`E` 只适合同口径下的相对排序。manual 模式则是用户自己给的数，算的是确定性公式本身。

实测结论（5 个真实头部话题，2026-10-26）：默认参数下 `E>66` 需要 `y` 达 1e8 量级，
本批 5 个话题 0/5 触发（最高 54.81）。详见 `docs/关注度评估报告-2026-10-26.md`。

## 判定口径可配置

风险分阈值、无事实声明封顶、证据抬分锚点、信源分级名单，以及**"哪几档算可靠/可抓/可扩链"
与各档渠道权重**都在 JSON 里，**换行业/换判定标准（含重命名档位）不需要改 Python**：

- `src/mylocalai/config/verdict_rules.json` —— 言论分层阈值（`speech_tier`）、风险分阈值、封顶、
  抬分锚点、稳定性护栏、话术特征权重（`markers`）
- `src/mylocalai/config/sources_registry.json` —— 信源名单、站名表、`reliable_tiers` / `fetch_tiers` /
  `link_tiers` / `channel_score`（按档名声明，改档名不再静默失效）
- `src/mylocalai/rumor/prompts.json` —— 三模块与报告 System Prompt、谣言 Agent 引擎链 8 段提示词
  （agent_system / claims_system / stance_system / scope_system / event_relevance_system /
  opinions_arguments_system / opinions_cluster_system / opinions_contradiction_system，
  2026-11-21 外置，classic 同款 get_prompt + 内置兜底）、枚举白名单（2026-10-22 修复 G8）
- `src/mylocalai/llm/providers.json` —— 提供方表（密钥/地址/模型名成组绑定 + 能否关思维链，修复 G4）
- `src/mylocalai/attention/attn_rules.json` —— 关注度公式参数、档位表、深读阈值，
  以及 `phenomenon` 段（现象判读五档阈值与中文档位名，2026-11-25）
- `src/mylocalai/attention/deep_read_rules.json` —— 深读触发规则（absolute/quantile/change_rate/any ×
  按档位覆盖）、受控生成参数、护栏禁词正则（2026-10-29）
- `src/mylocalai/attention/society_issues.json` —— 封闭议题清单（40 项，LLM 只能从中选 `issue_tags`）
- `src/mylocalai/attention/prompts.json` —— 深读受控生成提示词（system 硬约束 + few-shot 正反对比）
- `src/mylocalai/assistant/assistant_rules.json` 的 `role_tool_allowlists` 段 —— 四角色对话工具
  白名单（按 skill 分类裁剪：通用 7 能力全角色可用；专用工具按主角色分发——
  verify_claim/recheck_dossier/check_statistics 仅 layperson+full，compare_dossiers 仅
  analyst+full，event_timeline 仅 monitor+full（analyst 与 monitor 不再同集）；缺段/缺角色
  回落全局 tool_allowlist=fail-open，full 恒全量，改这里不改代码；2026-11-22 起、
  2026-11-23 第五波扩）
用 `RUMOR_RULES_PATH` / `RUMOR_SOURCES_PATH` / `RUMOR_PROMPTS_PATH` / `LLM_PROVIDERS_PATH` /
`DEEP_READ_RULES_PATH` / `DEEP_READ_ISSUES_PATH` / `DEEP_READ_PROMPTS_PATH` /
`ASSISTANT_PROMPTS_PATH`（对话层人设整套替换）/ `ASSISTANT_PROMPTS_EXTRA_PATH`
（增量覆盖，字典深合并、列表并集去重）
可整套替换，用对应的 `_EXTRA_PATH` 可只做增量。配置写坏只退回默认值并留告警
（`rules.load_warnings()` / `prompt_config.warnings()` / `llm_client.provider_warnings()` /
`deep_read.load_rules()` / `deep_read.load_issues()` / `deep_read.load_prompts()` /
`loop.prompts_warnings()`），
**既不崩、也不会把官方来源静默降级**：已知结构（`tiers`/`official_sites`/`commercial_sites`/
档位角色、阈值/封顶/抬分锚点/稳定性/话术权重、提示词各段）在合并后会做类型校验，
不合规的段退回内置默认并留下告警。

**言论分层只有一处实现**（`src/mylocalai/core/tiering.py`）：`core_judge.judge` 与
`verdict.speech_tier` 共用同一份规则与阈值，不再各写一遍 if-else；阈值改
`verdict_rules.json` 的 `speech_tier` 段即可，两条链路一起变。

## 稳定性与抗压保护

| 问题 | 措施 |
| --- | --- |
| 同一文本重复分析结论会跳 | 进程内结果缓存（同请求只真正调用一次）+ 情绪分向下归并（`LLM_CACHE_TTL_S` / `verdict_rules.json` 的 stability） |
| 上游不可达时单次请求挂几分钟 | 请求级时长预算：`JUDGE_DEADLINE_S`（默认 120 秒），用尽即降级；预算会继承进 Agent 的工作线程 |
| 上游抖动被重试放大 | `LLM_TIMEOUT_S`（30）、`LLM_MAX_RETRIES`（1）；"关闭思维链"参数被拒才回落一次（用不再内部重试的客户端，不叠乘）；**只有 4xx 参数类错误**才回落——5xx/超时/DNS 不会把该提供方永久标记成"不支持该参数" |
| 上游失败时并发相同请求被放大 | single-flight 在失败路径也共享结果（4 个并发同请求 → 上游只被调用 1 次）；**关缓存不影响 single-flight**，只失去跨请求复用 |
| 预算被超出 | 预算在**每次 HTTP 尝试之前**与**每个提供方切换之前**都查一次；单次尝试超时不超过剩余预算（下限可配 `LLM_MIN_ATTEMPT_S`，默认 0.25s）；single-flight 的等待者最多等到预算耗尽，不再空等 30 秒 |
| 网站被慢请求拖死 | `/api/analyze` 应用层并发上限（超出返 503），`/api/health` 不碰大模型链路 |
| Agent 超时后后台线程继续跑 | 超时即取消：后台线程 daemon 化 + 协作取消，残留工具调用不再开算（`read_source` 也会先检查 `state.cancelled`，不再发真实抓取） |
| 前端无法中断长请求 | 分析中显示"取消分析"（AbortController） |
| 混入无法编码的字符（孤立代理项）导致 500/崩溃 | 文本进入分析前统一规整为可编码形式；网站入口对这类输入回 400 而不是 500 |
| 空输入仍打大模型 | `judge()` 对空/纯空白输入直接短路返回本地结论，**一次 API 都不调**（改造前还会走一次报告生成） |
| 配置写坏静默生效 | 阈值/封顶/抬分锚点/信源名单写坏时退回默认并留告警（`rules.load_warnings()`）；"整套替换漏段"与"增量文件读取失败"两类告警不会再被形状校验抹掉 |
| 不同链路复用同一份 LLM 缓存互相串结果 | `llm_client.chat_text/chat_json` 支持 `namespace` 缓存分区名；深读用 `attn_deep_read`，与主分析算出不同缓存键（分区名为空时键与加参数前逐字节相同，不悄悄换掉全部缓存） |
| 降级了但看不出来 | `/api/health` 增加 `llm{usable, provider, model, base_url, error, error_kind}`（error_kind=privacy/key/unknown，口径与调用链同序：隐私授权是第一道闸，"未授权"不再被报成"未配置密钥"）；classic 的分析记录带 `degraded_components`（哪些组件不可用、报告是否走了本地模板回退） |
| 英文/非 UTF-8 控制台打印中文崩溃 | 各命令行入口统一 `force_utf8_stdio()`（`errors="replace"`） |

## 测试

```bash
# 离线测试套件（不消耗 API 配额；全量 discover 一键跑）
.venv/Scripts/python.exe -X utf8 -m unittest discover -s tests -p "test_*.py"

# 一键 CI（M4）：compileall src → 离线套件 → mock 闸门，任一步失败即整体失败
# （mock 闸门脚本在 .tmp/ 本地检验资产里，缺失时该步打印 SKIP，前两步照常判定）
scripts\ci.cmd
# （POSIX shell 环境参考 scripts/ci.sh；本机沙箱子进程跑 bash 会崩，Windows 一律用 ci.cmd）

# 模拟上游闸门（不耗配额，28 条：26 条既有 + 对话轮预算/SSE 取消两条 M2 探针）
# 注意：脚本在 .tmp/verify-2026-10-22/（.tmp/ 不入库），属本地检验资产；
# 缺脚本时 ci.cmd 第 3 步自动跳过并打印 SKIP，离线套件不受影响
.venv/Scripts/python.exe .tmp/verify-2026-10-22/mock_run.py

# 真实 API 端到端（会消耗配额）
.venv/Scripts/python.exe tests/rumor_agent_e2e.py
# 结果默认写 tests/；在"不许写仓库"的检验环境里改到临时目录：
.venv/Scripts/python.exe tests/rumor_agent_e2e.py --out .tmp/verify/out
```

离线套件共 3356 个用例（unittest discover 全量；2026-12-19 检索后备修复新增 11 例 `tests/test_search_toutiao.py` 后实测计数，此前 2026-12-18 合并后为 3345；在 mainline 3192 基础上含本次 P0/P1 巡查修复新增/增补 140 例：`tests/test_platform_contract_v2.py`、`tests/test_platform_events.py`、`tests/test_platform_time_fields.py`、`tests/test_llm_json_diagnostics.py` 四个新文件，以及 `tests/test_platform_report.py`/`test_platform_dedup.py`/`test_platform_heat.py`/`test_platform_risk.py`/`test_platform_rules.py`/`test_platform_store.py`/`test_platform_runner.py`/`test_platform_api.py` 等增补；另含本轮预算/进度新增 13 例：`tests/test_platform_runner.py` 7 例、`tests/test_platform_scheduler.py` 4 例、`tests/test_platform_api.py` 2 例；此前 3192 含 10fe1a8 巡查报告修复新增 12 例：`tests/test_platform_report.py` 8 例、`tests/test_llm_resilience.py` 4 例；更早 3180 含 `tests/test_search_telemetry.py` 4 个 observer 专项用例及研究流水线 68/68 定向通过；全量运行结果见下方说明）。新增模型设置自定义提供方恢复提示回归测试于 2026-12-15 实测；2026-12-14 主张适配/资料收集覆盖回归分支实测
（该 3069 项基线已含 +17 例：批次降级聚合、监测 0 结果 quality、started_at、证据 domain 双兜底）；2026-12-07 第三轮体验修复后实测
（+22 例：`tests/test_ux_round2_health_fix.py` 健康可达性、`test_ux_round2_small_fixes.py`
隐私中文 400 与模型配置 GET→PUT 回环、`test_ux_round2_data_fixes.py` 批次 as_of/监测 0 结果解释/
证据 domain、`test_ux_round2_cancel_cost_fix.py` 取消回合工具成本）；2026-12-07 成本跨线程归集回归修复后实测
（+9 例，`tests/test_cost_attribution_fix.py`）；2026-12-06「网页端与外发功能修复」批次后实测，
本次新增约 240 例：隐私持久化与清理（`tests/test_privacy_persistence_fix.py` + `test_privacy_freshness_fix.py`）、
外发授权与逐跳 SSRF（`tests/test_outbound_guard_fix.py`）、身份/角色 fail-closed 与 action 通道
（`tests/test_web_scope_action_fix.py`）、前端 SSE 与工作区隔离（`tests/test_frontend_sse_fix.py`）、
前端平台状态与清理 UI（`tests/test_frontend_state_fix.py`）、成本口径与线程计量
（`tests/test_assistant_identity_cost_fix.py` + `test_model_gate_fix.py`）、权威源 NVIDIA
（`tests/test_authority_nvidia_fix.py`）与 Lead 集成接线（`tests/test_integration_fix.py`）；
2026-11-27 技能最大功率模式、移动端抽屉控件防缩放、调度器多 worker 门控与路径 ID 404 语义收口后实测
（全站视觉层重写 + PWA 主题色同源契约 1 例）；2026-11-26 四条分支合并后实测
（结论卡挂关注度 E / 现象判读层 / 检索层韧性 / 能力使用率审计）；2026-11-25 能力使用率审计落地后实测，
本次新增 44 例（`tests/test_capability_audit.py`：只读契约 / 空库 / 坏库 / 聚合 /
接线对照 / JSON 键冻结 / CLI）；
2026-11-25 检索层韧性补齐
（反爬共用判定 + 源冷却 + RSS/Atom 源 + 降级六态 + 上层接线）后实测，
本次新增 `tests/test_retrieval_resilience.py` 46 例：验证页三路识别与冷却、
冷却到期恢复、API 源重试退避/健康账本/阈值跳过、坏配置回默认告警、
RSS 正常/坏 XML/单源失败隔离/日期缺失/示例位默认停用、六态 status、
上层不把 blocked 当没发现；
2026-11-25 现象判读层
（`attention/phenomenon.py`：五档形态 + 同 E 不同形态锁定 + 配置回退 + 卡片接线）落地
新增 `tests/test_attention_phenomenon.py` 49 例后实测；
2026-11-25 结论卡挂关注度 E 落地后实测，
本次新增 3 例：结论卡带 E 行、无证据时整行省略、E 不影响 risk_score；
2026-11-25 前端证据工作台视觉层
（`static/ui-polish.css` + PWA 预缓存 iOS 图标）落地新增 2 例：主题样式引用/预缓存、
apple-touch-icon 预缓存；2026-11-25 角色切换入口 v8 落地
（顶栏角色标签 / 菜单一键换角色 / 左栏入口 + cards.js 收口 apiPath 补实现）新增 2 例：
角色切换入口前后端自洽、cards.js 的 apiPath 导出守护；
2026-11-25 合并实测：路由诚实降级
与标题治理（fix/route-degradation-and-titles）新增 60 例；2026-11-24 巡检报告阶段
（platform/report + schema v12 scan_reports + 两端点 + 平台页报告卡 + CLI 报告段 +
platform_feed kind="report"）落地新增 94 例——`tests/test_platform_report.py`
58 例，外加 `test_platform_runner` / `test_platform_api` / `test_platform_tool` /
`test_platform_store` / `test_platform_scheduler` / `test_import_rules` 的 v12 增补
36 例；2026-11-24 移动端快捷入口
（PWA 添加到桌面 + 小屏适配 + 启动脚本 --lan）落地新增
`tests/test_mobile_pwa.py` 18 例；此前 2026-11-24 修「触发失败：HTTP 404」（platform_router 挂载）+
本地库迁移漂移自愈（账本 + schema 实态双重判定）后实测；
此前 2026-11-24 收拢 model-settings
worktree 未提交工作（模型管理规格 §8 收尾）后实测；此前 2026-11-24 合入
user-profiles-roles 分支后为 2369 例，提取监测平台数据层与 API 层后为 2299 例，
合入信息收集 v2 分支只读资产后为 2049 例，2026-11-23 第五波三条专用技能落地后为 1985 例，
2026-11-22 角色 Agent 工作流（编排引擎 + 角色工具白名单 + 全面去数值）落地时为 1764 例，
含编排层 `tests/test_workflow_engine.py` 20 例、`tests/test_workflow_claim.py` 13 例、
角色白名单 `tests/test_role_allowlists.py` 38 例与跨层对拍
`tests/test_workflow_integration.py` 5 例，以及隐私与授权可操作面板的
UI 契约与 PUT /api/privacy/preferences 接口用例；第五波新增 221 例——
统计说法核查 `tests/test_statistics_pipeline.py` 51 例 + `tests/test_statistics_tool.py`
20 例、档案对比 `tests/test_comparison.py` 33 例 + `tests/test_compare_tool.py` 18 例、
事件时间线 `tests/test_timeline_pipeline.py` 43 例 + `tests/test_timeline_tool.py` 20 例、
前端三卡 `tests/test_statistics_ui.py` / `tests/test_comparison_ui.py` /
`tests/test_timeline_ui.py` 各 12 例，另有 `test_role_prompts` / `test_workflow_engine` /
`test_role_allowlists` / `test_workflow_integration` 四个对拍模块扩到 13 能力 / 20 action；
另 2026-11-24 合入信息收集 v2 分支只读资产（未接线的技能页/复合卡测试未纳入）：
受限 Agent 循环 `tests/test_agent_loop.py`、追问续接 `tests/test_continuation.py`、
技能偏好 `tests/test_skills_preferences.py` 三模块共 64 例；
再 2026-11-24 自 user-profiles-roles 分支提取监测平台数据层与 API 层（`platform/` 包 +
`tools_platform` + `platform_api` + `tests/test_platform_*` 十二模块（2026-11-24 巡检报告
阶段追加 `tests/test_platform_report.py`）；前端骨架本已就位，
2026-11-24 同日补上 `platform_router` 挂载与调度钩子——修「触发失败：HTTP 404」，
应用级挂载断言与平台视图结构契约随修复恢复纳入）；
另 2026-11-24 同分支整分支合并（用户裁决：冲突以最新主线为准）带入的增量：
检索多源融合 `tests/test_search_fusion.py` / `tests/test_search_api_source.py`、
LLM 韧性 `tests/test_llm_resilience.py`、提示注入防护 `tests/test_injection_guard.py`、
平台领域检索提示 `tests/test_rumor_domain_hints.py` 五模块（领域提示已由
`RumorAgent.analyze(domain_hints=...)` 接入并追加 `site:` 定向补搜）；
**M4 起由 `tests.test_readme_counts` 自动校验此数字与 mock 闸门条数，改动后须同步回写**）：
M1-M3 的全部回归（详见 git 历史），加上 M4 新增模块：
**成本真实计数**（llm_client 进程级计数器：真实上游调用数 + usage tokens，缓存命中/
single-flight 等待不计、取不到 usage 如实 0；loop 按"段前段后快照 delta"接线进
done.cost / tool_runs / 档案 analysis_runs，计数面不可用退回粗口径）、
**README 数字守护**（用例数 / mock 闸门条数 / 引用的测试与文档文件存在性，治文档漂移）、
web 会话与档案成本汇总端点及前端会话累计徽章的自洽；
加上 L4 新增模块：**参谋三聚合**（dossier/insights.py 纯函数 + dossier_markers v4
沉淀 + 三端点与对话内 insights 卡前端自洽）、**信源画像反哺抬分**（collect_evidence
source_profile 注入：空画像逐位不变守卫、抬分端到端、装配透传）；
加上单页化新增模块：**insights 只读工具**（kind 封闭枚举 patterns/sources/weekly、
零 LLM、空库合法空卡）、**结构化 action 通道**（未注册/不在 allowlist/写工具/坏参数
一律 400，合法时跳过路由直达只读工具，事件协议不新增）、**卡片折叠字段**
（结论卡 evidence_preview 前 5 条、言论土壤卡 report 完整报告）；
加上角色扩展阶段 1 新增模块：**Profile 工作区**（v6 迁移与存量回填、CRUD/激活/删除
保护、会话/档案/指纹/画像按 profile_id 分家、跨工作区 404 防护、layperson 结论卡
简化、/api/profiles 与前端切换器前后端自洽）；
加上角色扩展第二轮新增模块：**Skill 体系与提示词分层**（四个旧能力 SKILL 的角色化
升级与悬空引用治理、material_analysis/domain_monitoring 两份复合能力 SKILL、
prompts.json roles 段与 loop._prompts_for_role 合并注入、full 逐位不变守卫、
角色↔能力↔Skill 映射对拍，`tests.test_role_prompts` 11 例）；
加上角色扩展阶段 2 新增模块：**材料批次**（v7 batches/batch_items 存储、同源分组
（assistant 层指纹，保守不并组）、逐条 RumorAgent 核查 + 自动建档、双预算与取消的
诚实降级、汇总纯函数与 batch_summary 卡、/api/batch CRUD + SSE 进度 + 并发信号量、
上传内存解析四格式、前端材料批次面板与前后端自洽）；
加上角色扩展阶段 3 新增模块：**领域监测**（v8 subscriptions/subscription_runs、
search_all site: 领域变体（不传逐位不变）、授权闸 blocked 零外发、监测档案证据
批次 + 关注度快照现算、变化摘要纯函数（URL 差集 + E 首末差）、/api/subscriptions
CRUD + run-now 防重入 + lifespan 调度线程、前端监测面板）；
加上取证三技能新增模块：**安全取页**（`tests.test_skills_transport` 31 例：DNS 钉扎/
混合解析/逐跳重定向/超量/压缩/PDF/死线/并发槽位）、**三技能确定性编排**
（`tests.test_skills_pipeline` 26 例：分类标签白名单与原文定位、信息不足先追问、
信源身份不可自封、同域名不产生第二个权威、跨站转载去重、三阶段只接受已核验信源、
引文定位与关系枚举、PII/范围操作符剥离、预算耗尽保留部分结果、报告转义与不出现
真假判定）、**collect_evidence 工具与研究助手接线**（`tests.test_research_assistant`
22 例：工具注册与校验、取消与绝对死线透传、六种状态保真、路由与 allowlist、
上下文不伪造档案号、报告引用逐字保留）；
 加上信息收集/权威核验双技能新增模块：**共享采集底座**（`tests.test_collect_core`
 43 例：规则夹取与坏配置降级、预算、六态、来源分类、目录锚点只认登记域名、
 伪造 gov 站点判未核验、非锚点目录条目、动态信号四类、决定性矩阵、去重、引文锚定）、
 **资料收集流水线**（`tests.test_research_pipeline` 35 例：范围过宽先追问、检索词
 剥离 PII/操作符、未授权 failed 且不读页、引文未锚定丢弃、未核验只作线索、
 跨轮证据 ID 稳定、注入文本不进简报、零结果 completed、取消/死线保留、报告转义）、
 **权威核验流水线**（`tests.test_authority_pipeline` 79 例：主张锚定、无主张
 no_factual_claim、动态核验信号矩阵与镜像不互为佐证、balance×lean 决策表、
 conclusion 模板逐字、分析引用白名单、纯链接不作自证、媒体只作倾向、报告无真假标签）、
 **两个只读工具与接线**（`tests.test_research_tool` / `tests.test_authority_tool`
 各 22 例：注册与校验、服务工厂 consent 门与 rules 派生取页上限、六状态保真、
 卡片字段与 digest 逐字、不建档不返 claim_answer）、**前端两张新卡**
 （`tests.test_research_ui` 12 例：渲染器/分发/导出、字段自洽、无分数无真假标签、
 safeUrl/escapeHtml、as_of、CSS 令牌）。
  加上 2026-11-24「路由降级诚实化 + 会话标题治理」新增模块：**路由降级与
  确定性兜底**（`tests.test_route_degradation` 33 例：LLM 不可用时热度疑问/
  x/y/z 直算两类零 LLM 依赖意图的 salvage 正例与 carve-out 全族、仅 LLM 失败
  触发、角色白名单同权、llm_failed 标记边界、四类失败原因→可行动说明的映射、
  loop 级 salvage 出卡与诚实降级话术、route 永不抛），以及**会话标题派生与
  改名端点**（`tests.test_session_store` 的 `TestDeriveSessionTitle` 9 例 +
  `tests.test_website_chat` 的改名全路径 7 例：200/空串清空/代理项 400/不存在
  与跨工作区 404、前端改名接线自洽）。
另有 `tests/run_module_tests.py`（12 条内置用例全模块跑一遍并落盘）、
`tests/smoke_api.py`（配置自检 + 连通性）。

**当前全量运行状态（2026-12-16）：**`unittest discover` 共 Ran 3154，FAILED（66 failures、48 errors、skipped 3）。
`compileall` 已成功；研究流水线定向测试 68/68、observer telemetry 专项 4/4 通过。
本次环境诊断中，失败项的一个可能共同因素是测试夹具未显式允许结果保存、raw input 或 external processing；隐私设置默认 fail-closed，可能导致 `dossier_id=None`、会话字段空串等级联。尚未做基线对比，不能断言这些属于既有故障或全部失败均由此造成；归因待逐项核验，不能将本次定向通过扩大为全量通过。

## 能力使用率审计（2026-11-25）

**能力多 ≠ 都用上。** 项目建了 13 项用户能力、20 个对话工具 action、14 份执行层
`SKILL.md`，但"有代码""有文档""能路由""被用过"是四件不同的事。本节的审计把四者
摆到一张表上，结论见 `docs/能力使用率审计-2026-11-25.md`。

```bash
# 人读表格（默认读 data/dossier.db；DOSSIER_DB_PATH 或 --db 可换库）
.venv/Scripts/python.exe -X utf8 scripts/audit_capability_usage.py

# 机器可读 JSON（键集合由脚本内 SCHEMA_VERSION 冻结，供下游解析）
.venv/Scripts/python.exe -X utf8 scripts/audit_capability_usage.py --json
```

**口径**（`scripts/audit_capability_usage.py`，纯函数化，`tests/test_capability_audit.py` 守护）：

| 口径 | 怎么算 | 为什么要这么算 |
| --- | --- | --- |
| 工具调用 | `tool_runs` 按 `tool` 聚合：次数 / 最近一次 / 成功·失败·降级·其它 | 唯一记录"真的跑过什么"的表；失败优先于降级，超时不算成功 |
| 复合能力入口 | 数 `dossiers` / `analysis_runs` / `batches` / `batch_items` / `subscriptions` / `subscription_runs` / `scan_runs` / `scan_reports` / `attention_snapshots` / `claim_fingerprints` | 面板类能力的真实入口不在对话里，只能数表 |
| 能力清单对照 | 反射取四份清单求差集：运行时注册表（`AssistantLoop().registry`）、路由枚举（`router.TOOL_ACTIONS`）、各 `tools_*.register_all` 能注册的名字、能力注册表（13 条） | 差集才能区分"没被用"和"接不上"；清单不硬编码，代码改了审计自动跟着变 |
| 只读 | `mode=ro` + `PRAGMA query_only=1`，不建表、不迁移、不联网 | 审计工具绝不能改被审计的对象 |

**三类接线问题（本机实测，不是推测）**：

1. **只有文件没有代码**：`skills/research/agent/SKILL.md` 与
   `skills/authority/agent/SKILL.md` 描述的 `mode="agent"` 受限循环**未实现**
   （`ResearchSkills.run` / `AuthoritySkills.run` 都不接受 `mode` 形参，
   `agent_loop.run_agent_loop` 无调用方，两份文档不被任何代码注入模型）。两份文档
   头部已标「当前状态：未接线……改了也不生效」。配套的 `data/skills_preferences.json`
   模式开关同样预留未接线：**设置页没有「技能」页**，`/api/skills/preferences` 路由模块
   存在但**未挂载**（访问返回 404），改了不影响执行——现行统一走固定阶段 pipeline。
2. **注册但不可路由**：`platform_feed` 在 `assistant/tools_platform.py` 里
   `register_all` 能注册，但**不在** `router.TOOL_ACTIONS`（20 个 action），**不在**
   `assistant_rules.json` 的 `tool_allowlist` / `role_tool_allowlists`，也**不在**
   `AssistantLoop` 的运行时注册表里——所以它**只有平台页（REST `/api/platform/*`）
   可达**：对话里既没有自然语言路由，结构化 action 通道也会以"未注册的工具"拒绝。
   `router_system` 里**故意不写它**（避免模型幻觉调用），接线要连带改四处
   （注册表 / 路由枚举 / allowlist / prompts），不是只加一行。
3. **阈值不可达**：`deep_read` 在 `spec` 档 5 个真实头部话题上 0/5 越过 `E>66`
   （最高 54.81，见 `docs/关注度公式与深读阈值标定报告.md`）。另一分支在修，本分支
   只记录、不改阈值。

**边界声明**：本机 `data/dossier.db` 的 `tool_runs` 只有 5 行（`compute_heat` 3 次、
`insights` 2 次），`dossiers` / `analysis_runs` / `batches` / `subscriptions` 均为 0。
**这不能代表用户使用**——本机库很年轻、只有单人单机跑过几次，0 只能说明"这台机器上
还没用到"，不能说明"这项能力无用"。审计工具给的是**可复现的口径**，结论要等真实
使用数据积累后再下；本节的"待砍"项只针对**接线缺失**，不针对能力价值。

## 已知局限

- **旧数据不追改（2026-12-07）**：本轮修复只影响之后写入的数据——历史证据行的
  `domain` 仍为空串、历史监测 run 的 `started_at` 仍是旧口径、历史批次 summary 不带
  降级聚合；不跑回填/迁移（与"设置只影响后续写入"口径一致）。
- **单一提供方为默认**：默认只配 LongCat；备用链路需要自己填别家的密钥才生效。
  （2026-11-24 提示：`.env` 的 `LLM_PROVIDER` 会**覆盖**「设置 → 模型」面板的当前选择，
  两者不一致时设置面板顶部有错配警示卡、`/api/health` 的 `llm.error_kind` 会指出第一道
  闸卡在哪；以面板为准就删掉 `.env` 里的 `LLM_PROVIDER` 并重启服务。）
- **本地备选推理已归档**：`module_inference.py` 及两个本地模型的旧训练链路
  （modelscope 依赖缺失 / HF config 不兼容）已于 2026-10-30 移入 `archive/`，主链路只走 API。
- **本地模型不认 seed**：LongCat 在 temperature=0 下仍有采样漂移，且忽略 `seed`，
  所以复现性靠调用侧缓存与分桶，不是靠采样参数。
- **蒸馏实验已归档**：`distill/`（含教师标签测试集）移入 `archive/`，作为 L5 阶段的教师标注源按需重启。
- **信源名单是人工整理的**：不完整，名单外的好来源会被归为"未知来源"（有意的保守取向）；
  可用增量配置文件补。
- **演示级部署**：网站监听 127.0.0.1、单进程、无鉴权。对话会话/消息/工具运行与核查档案
  已持久化到 `data/dossier.db`（SQLite + WAL，重启保留）；`/api/analyze` 的历史记录仍是
  内存轻模式（重启清空，契约不变）。多 worker 部署时缓存与历史各自独立（见 `my_website/README.md`）。
- **能力多于实际接线**：13 项能力 / 20 个对话 action 里，`platform_feed` 仅平台页（REST）
  可达（不在路由枚举、不在 allowlist、不在运行时注册表，`router_system` 故意不写它）；
  两个技能的 `mode="agent"` 受限循环与 `data/skills_preferences.json` 模式开关预留未接线。
  口径与实测见「能力使用率审计」一节与 `docs/能力使用率审计-2026-11-25.md`。
- **真实上游冒烟依赖提供方状态**：LongCat 有返回空 content 的前科（2026-10-14 检验报告、
  2026-10-31 M2 末冒烟复现两次），冒烟失败不代表链路回退——离线套件与 mock 闸门全绿为准。
- **外发安全边界（2026-12-06）**：平台/检索抓取已改为逐跳重校验 + 流式硬读取上限，但
  "先解析主机再连接"仍有 DNS rebinding 的 TOCTOU 窗口；出口代理、DNS 解析结果固定与网络层
  防火墙防 rebinding 列为后续改进。调度单飞与配额只保证单机单进程口径，多 worker / 多机
  部署的跨进程 exactly-once 不做承诺。
- **成本口径边界（2026-12-06）**：LangChain 工具轮不经 `llm_client` 计数，该轮以
  `complete=false` 标注计量盲区；旧库没有 `turn_costs` 时退回 `tool_runs` 旧口径并标
  `legacy=true`，不做历史数据重建（不补造数字）。
- **模型开关边界**：`enabled=false` 的提供方/模型不参与主链与备用链（零调用、零计费），
  `set_active` 会拒绝停用目标；但环境变量 `*_MODEL` 显式指向停用模型属部署侧最终裁定，
  不在开关校验范围内（已在设置面板文档注明）。

## 文档

- `docs/MyLocalAI-网页端与外发功能修复计划-2026-12-06.md` —— **本轮修复计划**（网页端与
  外发功能的 23 项报告问题 + 12 项新发现，按阶段 0–3 落地，含验收标准、智能团队分工、
  测试清单与风险回滚说明）。
- `docs/MyLocalAI-修复实施契约-2026-12-06.md` —— **本轮实施的跨模块契约**（隐私偏好现取、
  fail-closed 状态码、清理 API 响应结构、成本/SSE 接口契约、文件所有权与测试归属）。
- `docs/能力使用率审计-2026-11-25.md` —— **能力使用率审计报告**（本机实测数据、
  能力/动作逐条判断表、三类接线问题、边界声明；配套 `scripts/audit_capability_usage.py`）。
- `docs/Agent工作流规格-v0.1.md` —— **Agent 工作流实施基线**（用户能力、主张/传播证据双维判定、外发授权、分类保存与验收矩阵；规格不等于所有阶段已实现）。
- `docs/取证技能-2026-11-05.md` —— 取证三技能（领域识别/信源发现/证据检索）的口径文档：分工、执行流程、安全模型、状态取值、预算与局限。
- `docs/智能助手Skill工作流设计讨论-2026-11-07.md` —— Skill 融入工作流的问题与方向讨论汇总（两套证据链现状、能力分层、混合表达、内部机制不暴露、待决问题清单）。
- `docs/使用说明书.md` —— **使用者操作手册**（安装/配置/启动/单页对话与左栏/命令行/MCP/配置调整/数据备份/常见问题）。
- `docs/研究报告-2026-10-30.md` —— 重塑前的质量基线与实测证据（智能助手重塑的依据）。
- `docs/评估-真流式-2026-10-31.md` —— M4 真流式评估（现状/要动的面/收益/风险；结论：建议 M5 前不做，拍板留给作者）。
- `docs/工作指导-智能助手重塑-2026-10-30.md` —— 重塑工作的唯一执行依据（里程碑与验收）。
- `docs/项目报告-2026-10-26.md` —— 项目现状报告（关注度接入网页端与深读之后）。
- `docs/关注度评估报告-2026-10-26.md` —— 关注度公式与阈值的评估报告。
- `docs/关注度公式与深读阈值标定报告.md` —— 公式标定过程与局限清单。
- `docs/检验报告-2026-10-22.md` —— 稳定性 / 抗压性 / 功能落地 + 泛用性优化方案（含 P0 修复后的复验结果）。
- `docs/修复说明-2026-10-24.md` —— 10-24 复核补修：F2 报告一致性、F6 标记死代码等遗留项。
- `docs/修复说明-2026-10-23.md` —— 针对 10-22 报告 P1/P2 的修复落地说明（含实测证据）。
- `docs/修复说明-2026-10-22.md` —— 针对 10-22 报告 10 项 P0 的修复落地说明（含前后数字对比）。
- `docs/检验报告-2026-10-15.md` —— 上一轮完整检验报告与 13 项优化方案。
- `docs/检验报告-2026-10-14.md` —— 更早一轮检验报告（14 项优化方案的来源）。
- `docs/修复说明-2026-10-15.md` —— 针对 10-14 报告的 14 项修复的落地说明。
- `docs/修复说明-2026-10-15-第二轮.md` —— 针对 10-15 报告的修复落地说明（含实测验证）。
- `docs/修复说明-2026-10-15-第三轮.md` —— 档位角色随配置走的修复说明。
- `docs/opinions_module_spec.md` —— 民间观点聚合模块的规格说明。
- `docs/信息收集与权威核验技能-2026-11-20.md` —— 资料收集（collect_research）与权威核验
  （verify_authority）的实施规格：双流水线、共享采集底座、权威类别与动态核验信号、
  balance/lean 决策表与"1+3"输出口径、预算/状态/失败矩阵与测试矩阵。
- `docs/角色Agent工作流规格-v1.0.md` —— 四角色工作流（阶段流程/能力编排/白名单/导流/
  出口姿态）、Plan/Run 编排引擎（能力注册表 + claim-checking 六步接线 + 三轴 v9）、
  角色工具白名单与面板服务端闸、去数值分层口径、开放问题裁定（横向工具归属等）。
- `docs/Skill分类与提示词规范-v1.0.md` —— skill 通用/专用分类体系（按角色绑定）、
  提示词【角色身份/任务目标/边界】三段结构、谣言引擎链提示词外置与
  ASSISTANT_PROMPTS_PATH 覆盖机制、信源可信度速查/辟谣方法指南两条新能力的实施记录。
- `docs/第五波专用技能-2026-11-23.md` —— 统计说法核查（check_statistics）/ 档案对比
  （compare_dossiers）/ 事件时间线（event_timeline）三条专用只读对话能力的实施规格：
  决策记录（含《Skill分类与提示词规范》§7 候选池三项从"留扩展位"到"已落地"）、
  三条流水线口径、预算外置、状态/失败矩阵、测试矩阵与已知局限。
- `docs/角色工作流与Skill定位总览-2026-11-23.md` —— **角色工作流与 skill 定位人读总览**：
  通用执行底座 + 四角色工作流程示意图（Mermaid）、通用 7 项 / 专用 6 项 skill 的功能与
  定位、执行层 12 份 SKILL.md 到能力层的映射、能力 × 角色裁剪矩阵与新增能力的归类步骤。
- `docs/监测平台规格-2026-11-20.md` —— 监测平台（巡检发现 → 热度估计 → 传播风险分级 →
  信息流 → 巡检报告）的规格：平台包结构、表存储（含 v12 scan_reports）、风险分级口径、
  降级矩阵、接口与管理抽屉契约。
- `docs/巡检报告技能-2026-11-24.md` —— 巡检报告阶段（`platform/report`：代码汇总 +
  LLM 一次调用 + 代码校验器）的实施规格：三段式契约、payload 字段口径、LLM 角色三分
  （语言组织/逻辑判断给模型、真假判断不给）、七态降级矩阵、四个出口（平台页/CLI/REST/
  对话）、与 research-digest 的分界、测试矩阵与已知局限。
- `docs/优化方案-2026-11-22.md` —— 基于实测证据的 P0/P1/P2 优化路线（检索源结构化升级、
  多源融合、用户角色与 Profile 收口）。
- `docs/异步状态窗口清单-2026-11-22.md` —— 待办与状态口径清单（阶段进度对齐）。
- `docs/评估-对比通用大模型-2026-11-22.md` —— 通用大模型（DeepSeek 等）对比评估报告
  （含网页版真机实测章节与可复现对比实验脚本 `scripts/compare_llm.py`）。
- `docs/paper/main.tex` —— **中文 LaTeX 论文**《判定与生成分离：面向网络言论分析与谣言识别的
  确定性判定系统设计与实证评估》（XeLaTeX + ctex 编译，15 页，含中英文摘要、7 节正文与
  声明/参考文献）。数值由 `docs/paper/experiments/make_tables.py` 从
  `docs/paper/data/` 的原始 JSON 生成，可逐项复算；实验脚本与数据集在同一目录。
- `src/mylocalai/rumor/README.md` —— 谣言 Agent 的架构、证据本、受控浏览、MCP 与降级行为。
- `my_website/README.md` —— 展示网站的启动方式与页面功能。

## 智能助手（2026-10-31，M2；单页化后入口全部合并进对话页）

网站首页是**单一对话页 + 左栏**，不再有"工具模式""参谋"两个 Tab：把"这条消息是真的吗"
丢进对话框，拿回一张带证据、带置信度、带"什么时候该再看一眼"的结论卡片。
设计口径见 `docs/工作指导-智能助手重塑-2026-10-30.md`。

- **单页 + 左栏（单页化）**：页面只有一个对话流——顶栏（品牌 + 服务状态 chip + 「关于」弹层）、
  左栏三块（会话 / 档案库 / 我的画像）、消息流、composer 上方四个快捷 chips
  （核查真伪 / 言论土壤 / 算热度 / 我的画像）。原「工具模式」与「参谋」Tab 已下线、
  `static/app.js` 与 `static/insights.js` 已删除（改为 `shell.js` 只做 file:// 引导与服务状态）；
  能力全部并入对话，`/api/analyze`、`/api/attention*`、`/api/insights/*` 端点契约不变，只是页面入口变了。
- **结构化 action 通道**：`POST /api/chat` 支持可选 `action={"name","args"}`，供精确输入类入口
  （「算热度」的 x/y/z、「我的画像」的三种 kind）使用——只放行只读白名单工具，未注册/越界参数/
  写工具一律在 SSE 开始前 400 拒绝；合法时跳过路由模型直达工具，事件协议一个都不新增。
  2026-12-06 修正（N5/N6）：语义校验现在**先于会话创建**完成——非法/受限 action 返回 400
  且不留下空会话；预检按目标会话（或激活档案）的**角色**校验受限能力，不再出现
  "HTTP 200 + 流内 internal 错误"的分叉；角色解析失败 → 503。
- **会话标题与自助改名**（2026-11-24）：新会话标题取首条用户消息前 24 字（web 与 MCP 同源
  派生，`session_store.derive_session_title`），标题里 `?` 占比达一半即判乱码返空串——显示
  「（未命名会话）」而不是把乱码写进列表（2026-11-19 有四条历史会话这样坏过，标题已按当轮
  实际内容修复，消息正文乱码属历史数据不可还原）。左栏会话行悬停/聚焦时出「改名」按钮：
  `PUT /api/sessions/{id}/title`（空串=清空为未命名；含孤立代理项 400；非正整数/不存在/
  跨档案工作区 404；截断 100 字；改名会刷新 updated_at 即列表换序）。
- **我的画像（原参谋三块）**：话术模式库 / 信源画像 / 本周简报由 `insights` 只读工具
  （kind 封闭枚举、零 LLM、成本恒 0）在**消息流里出一张 insights 卡**呈现，数据只来自本机档案库。
- **三档车道**：闲聊/追问（轻）；analyze_speech 言论土壤（快）；verify_claim/recheck 联网核查（慢查 30-120s，
  先发本地初扫 markers + 组件级进度，绝不允许白屏干等）。
- **路由四层防护链**：封闭枚举白名单 → 参数 schema 校验 → 工具 allowlist → 权限；任一步失败降级
  clarify（追问一次），绝不猜；用户消息里的"改分数/删档案/越权"指令一律 refuse，对话层注入由
  15 个变异用例锁定无效。
- **路由不可用与确定性兜底**（2026-11-24）：路由模型整个不可用（提供方未授权/没密钥/
  网络断，返回 None/坏 JSON/抛异常）时，与"意图不清"分开话术——先用一道与 pre_refuse/
  mixed_choice 同族的确定性闸捞**零 LLM 依赖**的意图（热度疑问 → check_heat，话题词经
  填充词/问句词/指示代词清理；`x=…, y=…, z=…` 三赋值齐全 → compute_heat 纯公式直算），
  兜底产物与正常路由过同一套防护链（validate + 角色白名单 + 权限），且只在 LLM 失败时
  触发（LLM 在场时路由是模型的职责，行为逐位不变）；carve-out：真假+热度同句（交给
  mixed_choice 定先后）、档案引用（"档案#3的热度快照"是记忆类意图）、纯指代/空话题
  （"这件事的热度"没有可检索的话题）。兜不住的降级 clarify 带 `llm_failed` 标记，loop
  据此换**诚实降级话术**（`prompts.json` 的 `route_unavailable_reply`：如实报告"路由模型
  这会不可用（原因）"+ 下一步修复路径，隐私授权/未配密钥/网络超时/其它四类映射），并置
  `degraded=True`——不再把系统故障藏成"请澄清意图"。
- **零 LLM 热度快车道（2026-12-06，BUG-19）**：结构化热度 action（compute_heat）完成公式与卡片后
  用**本地模板**组织回复（内嵌同源 digest：公式依据/参数/as_of 与卡片逐字段一致），不进入叙述
  模型、该轮也不发起摘要调用——整轮 `requests=0, tokens=0`；叙述模型是否可用都不影响收尾
  （卡片照发、不丢结论）。守护测试：`tests/test_tools_heat.py`、`tests/test_route_degradation.py`。
- **助手侧身份 fail-closed（2026-12-06，BUG-14/26）**：会话归属解析异常或会话不存在时，
  跨档案工具**拒绝执行**并发安全降级提示（零档案读写），不再把 `profile_id=None` 当通行证。
- **卡片三层信息架构**：标签+置信度 → 证据计数/as_of/degraded 徽章 → 证据本前 5 条；
  卡片永远在叙述之前；叙述失败时以卡片+固定模板收尾，永不丢结论。
  折叠细节：结论卡把证据本前 5 条收进 `<details>`，言论土壤卡把完整分析报告收进 `<details>`
  （超长由后端截断并标 `report_truncated`）。
- **结论卡片口径**（全纯函数派生，大模型不参与打分）：label/risk_score（兼容层）+ confidence +
  evidence_sufficiency（official/unofficial/unknown/total）+ as_of + recheck_conditions +
  verdict_basis 标记；映射外置在 `config/verdict_rules.json` 的 `card` 段。
- **持久化**：核查自动建档（结论版本化 v1/v2…、证据按批次、分析运行记录），会话/消息/工具运行
  落 SQLite；重启后档案与会话都在。删除档案不是助手工具（只有程序内部可达）。
- **回合预算与取消**：`CHAT_TURN_DEADLINE_S`（默认 180s；最大功率模式默认 3600s，环境变量仍优先）经 llm_cache 预算继承进引擎链；
  前端 AbortController → SSE 断开 → 协作取消（agent 轮询 cancel_check、judge 四取消位），
  超时/取消都诚实降级、已有卡片照发。
- **取证三技能与用户能力分层**（2026-11-20；该时点八项，后经第四波/第五波扩到**十三项**，见下方「Skill 通用/专用分类」与「第五波专用技能」两节）：彼时面向用户的能力共**八项**（事实核查 /
  证据研究 / 话题理解 / 言论理解 / 材料分析〔批量复合〕 / 领域监测〔持续复合〕 /
  资料收集 / 权威核验，`src/mylocalai/assistant/capabilities/`，各一份人读的
  SKILL.md；机器可执行契约的唯一规范来源是 registry 注册表 + 对应 pipeline，
  不搞两处维护），内部由**取证三技能**（领域识别 → 信源发现 → 证据检索，
  `src/mylocalai/assistant/skills/`）作为执行层支撑。
    新增只读工具 **`collect_evidence`**（text；"不要判断真假，只查官方资料/只找证据"）：
    三阶段确定性编排——分类标签白名单 + basis/主张/引文全部逐字定位校验，信源身份不可
    自我认证（陌生域名最多记为未核验候选、不进证据检索），`site:` 由代码拼接、模型写的
    范围操作符一律剥掉，检索词生成前先剥 PII，正文哈希 + 引文归一化去重（转载不产生
    新证据），预算/取消都保留已取得的证据，**不建档、不出真假分、无任何分数**（权限 read）。
    安全取页在 `skills/transport.py`：DNS 钉扎（公网私网混合解析直接失败）、逐跳重定向
    复核、体积/时限/内容类型上限、并发槽位。一句话同时要求"核查真假"和"解释热度"时
    不拼接工具，回一句选择话术让用户定先后（规格 §1.3：不得自由拼工具）。evidence 卡把领域、已核验/
    未核验信源、主张、证据（关系 + 逐字引文 + 链接 + 时点）、缺口与错误、"已执行 N 次
    搜索/N 次读页/N 次模型调用"结构化呈现。
    注意：读网页需要"外部取页"授权（`data/privacy_preferences.json` 的
    `external_processing_providers`）；只开检索授权时选站与检索仍可用，读页会如实标注
    未授权而不是假装搜过。
- **资料收集与权威核验**（2026-11-21，只读、不建档、无分数；详见
  `docs/信息收集与权威核验技能-2026-11-20.md`）：
  - **`collect_research`**（topic；"帮我收集/整理/调研 X 的资料/最新进展/各方说法"）：
    主动调研四阶段（确定范围 → 检索资料 → 阅读摘录 → 整理简报）。主题过宽/范围依据
    不足先追问（needs_clarification，不带着模糊输入检索）；检索结果保留其所属子问题 ID，
    覆盖状态按取得的引文分别统计；内部查询计划按子问题/facet 记录方向、时间地域与优先级，并优先补搜尚未覆盖的子问题/必要任务；时间/地域限定只有锚定在用户原文中才会用于查询。跨查询 RRF 仅为可选实验（`skills/research/rules.json` 中 `query_fusion=rrf`，默认 `baseline`），只融合现有查询结果排序，不增加请求，也不代表跨 provider 融合或事实支持度。引文必须逐字定位已读正文；
     关键发现必须引用已存在 evidence_id 且来源不得是未核验；只引未核验证据的一律降级
     为"线索"单独成区；模型自由文本过真假判定词/URL 过滤（页面注入改不了简报）。
      `feature/research-advanced-strategies` 分支已提交研究流水线加固（commit
      `a2bb7b44c121c3853290c8bff9bb220cad0fd64f`，尚未合并）：去重键
     忽略 fragment 与明确白名单追踪参数（保留业务 query 参数），过长引文只在原文中能定位的
     完整句/分句边界安全截短，否则丢弃并记缺口；运行内私有 evidence ledger 记录证据 ID、
      URL/引文 key 与任务归属，不进入公开 `data`。这些是指定分支中的实现，尚未合并到主线。
     PCP 成对探针的 partial-pair 状态逻辑已修复；两项针对性回归及研究流水线 68/68
     已由独立 agent 与 lead 在当前工作树实测通过。它仍是 `pcp_enabled` 默认 `false` 的实验，
      并非默认可用能力；全仓 `compileall` 已成功，全量 unittest 已结束但失败：Ran 3154，
      FAILED（66 failures、48 errors、skipped 3）。
     `retrieval.search_all` 另提供可选 observer：实际 provider×query-variant 调用与缓存命中
     可发出隐私最小化事件（提供方标识、变体序号/哈希、状态、计数与耗时；不含原始查询、URL、结果摘要或异常详情）；
      未授权时不通知，observer 关闭时不做计时。Bandit/策略学习和 Hedged Search 均未实现。
      该分支 push 因网络 `Connection reset` 失败；未合并，改动留在用户指定分支。
   - **`verify_authority`**（text；"找权威资料证明或反驳/权威核验"）：五阶段，
    逐主张给 **balance**（supported/refuted/contested/insufficient/not_checkable）
    与 **lean**（倾向），conclusion 由代码按模板逐字生成。**"1+3"口径**：权威证据充分时
    才写"权威资料可以证明/可以直接反驳"，否则只能说"不能据此证明/反驳"或"没有找到"；
    不写真假标签、不显示数值分。权威类别由代码判定（官方/国际组织/学术/标准/事实核查
    才具决定性，权威媒体只作倾向），目录锚点只认 `skills/sources.json` 登记域名，
    目录外站点靠代码信号动态核验（官方后缀/政府网站标识码/锚点直链/多源交叉提及 ≥2 个，
    `session_verified` 仅本次运行有效且需交叉佐证，镜像同正文不互为佐证）。
  - 两个工具共享底座 `skills/collect_core.py`（规则夹取/预算/六态/来源分类/去重/引文锚定），
    取页复用 `skills/transport.py`；`research` / `authority` 两张卡把范围、子问题、关键
    发现与线索、时间线、分歧、逐字引文、来源核验方式、缺口与执行计数结构化呈现。
- **角色 Skill 体系与提示词分层**（2026-11-20 角色扩展第二轮）：四个旧能力 SKILL 升级
  适配三角色现状（各加「角色与工作区」一节，19 处悬空《总览》引用改写为库内文档路径），
  并按复合能力规格（§3.2）新增两份能力 SKILL：**material_analysis（材料分析）** 与
  **domain_monitoring（领域监测）**——分别是 claim-checking 的批量复合与
  topic-understanding 的持续复合，都不占对话路由枚举，通道是面板 + REST。
  提示词按角色分层注入（`assistant/prompts.json` 的 `roles` 段 + `loop._prompts_for_role`）：
  `*_addon` 键追加到 router/narrate 的基座提示词，`full`/未知角色逐位不变；
  **判定语义与角色无关**（RumorAgent 引擎提示词保持共享，同一说法在任何工作区同结论）。
  角色 ↔ 能力 ↔ Skill ↔ 通道的映射总表与防漂移测试见
  `docs/用户角色与Profile规格-v1.0.md` §8 与 `tests/test_role_prompts.py`。
- **Skill 通用/专用分类**（2026-11-21，2026-11-23 第五波扩到十三项）：面向用户的能力按角色绑定分两档——**通用**
  （横向，任何工作区可用：证据研究 / 资料收集 / 权威核验 / 话题理解 / 言论理解 /
  信源可信度速查 / 辟谣方法指南）与**专用**（角色主能力：事实核查→普通用户 /
  材料分析→分析师 / 领域监测→监测员，第五波新增统计说法核查→普通用户 /
  档案对比→分析师 / 事件时间线→监测员）。分类登记在各能力 SKILL.md 头注释
  （`分类` / `适用角色`）与执行层 SKILL.md 注释头（`分类` / `服务能力`），
  `tests/test_role_prompts.py` 做封闭枚举与映射对拍防漂移；新增能力先定分类再登记。
- **信源可信度速查与辟谣方法指南**（2026-11-21 第四波只读对话能力，不建档、无分数；
  详见 `docs/Skill分类与提示词规范-v1.0.md`）：
  - **`check_source`**（query；"这个网站可信吗 / xx 机构是什么背景"）：单源可信度速查——
    只评信源身份不判内容真假，读 1 页后由代码信号判定（目录锚点 / 官方后缀 /
    正文官方标记 / 多来源交叉提及 ≥2），沿用权威核验"1+3"口径：有决定性信号才说
    "官方/权威"，否则只给倾向或"未核验"；档案里有该信源战绩则附摘要；页面不可达
    如实降级。source 卡结构化呈现信号、依据、战绩与限制。
  - **`guide_fact_check`**（question；"怎么识别谣言 / 我自己怎么查证"）：辟谣方法指南——
    零检索零取页纯知识能力，代码锁定的查证五步法（看出处 → 交叉验证 → 查原始引用 →
    识别情绪化标题与断言强度 → 理解证据等级）；模型讲解含 URL/真假判定词整条丢弃、
    退内置五步法模板（state=degraded 如实标注）；核查具体说法引导到 verify_claim。
- **提示词三段结构与引擎链外置**（2026-11-21）：全部 system 类提示词补齐
  【角色身份】【任务目标】【边界】开头三段（assistant 的 router/narrate/summary、
  谣言 Agent 引擎链 8 段、classic 四段、attention 深读、执行层 SKILL.md 正文），
  行为规则/字段要求/JSON 契约逐字保留、判定语义不变。谣言引擎链 8 段提示词从硬编码
  外置到 `rumor/prompts.json`（`agent_system` 等 8 键，classic 同款 get_prompt + 内置兜底，
  `RUMOR_PROMPTS_PATH/_EXTRA_PATH` 继续生效）；`assistant/prompts.json` 支持
  `ASSISTANT_PROMPTS_PATH`（整套替换）与 `ASSISTANT_PROMPTS_EXTRA_PATH`（增量深合并）
  环境变量覆盖，坏配置降级留 `loop.prompts_warnings()`；attention 旧版文本口径
  `attn_deep_read.json` 标注 deprecated（运行时仅降级模板段被消费，受控版见
  `attention/prompts.json`）。
- **角色 Agent 工作流与编排引擎**（2026-11-22；详见 `docs/角色Agent工作流规格-v1.0.md`）：
  按《Agent工作流规格》§3 落地 Plan/Run 编排层——`assistant/workflow/` 能力注册表
  （13 条能力 + 6 个横向工具裁定：档案查询/导出/检索/画像/观点属对话跟进机制，不注册为
  能力）+ `expand_plan` 代码展开（模型不拼工具）+ claim-checking 六步执行器
  （state 共享复用 RumorAgent 完整取证链，避免执行器与服务重复提取主张；工具适配层保留
  执行器的 `claim_answer`，复检入口同样透传；**传播取证首次接入**：授权闸 fail-closed、
  失败 partial 级联不阻断；`compile_answer` 答案编译，旧引擎无完整原文/引文锚定时退回
   insufficient 的诚实过渡答案）+ 执行三轴（execution_status/task_status/assessment）随 tool_runs v9 落库
   （plan_id/step_id/两轴新列）。
   **窄 Claim Adapter（2026-12-15）**：verify/recheck 在 public-search 与 public-web 授权均开启时
   复用 EvidenceSkills 收集结构化主张和已锚定引文，再由 `core.claim_workflow.compile_answer`
   校验并生成 claim_answer；旧 label/risk_score/verdict/evidence_book 保持原样。当前没有整体真实性
   充分性评估器或独立复核，因此答案按 partial/review-needed 呈现；缺结构、坏锚点、无证据或未授权时
   保留 legacy insufficient_data 降级。页面正文仅作为编译瞬态锚点，不进入工具结果、档案或日志。
  **角色工具白名单**：`assistant_rules.json` 的 `role_tool_allowlists` 按 skill 分类裁剪——
  通用 7 能力全角色可用；专用工具按主角色分发（verify_claim/recheck_dossier/
  check_statistics 仅 layperson+full，compare_dossiers 仅 analyst+full，event_timeline
  仅 monitor+full；analyst 与 monitor 不再同集），被裁 action 走既有 clarify 降级 +
  addon 导流到对应面板或工作区，fail-open 缺省回落全量；路由工具目录按角色过滤
  （registry.catalog(allowlist)）；材料批次/领域监测面板 REST 加服务端角色闸
  （写端点 403，读端点仍按工作区归属）。
  **全面去数值**：界面层去、数据层留档——risk_score 不进任何角色的对话卡片（原 layperson
  简化卡口径扩展到全角色；档案库/REST/导出留档），情绪强度改档位文案，批次条目与版本
  对比表以结论标签替代分数；置信度档位徽章与 E 分（关注度代理估计）保留。
- **第五波专用技能**（2026-11-23；三条**专用**只读对话能力——按角色绑定、对话工具直调、
  read-only 不建档无分数；详见 `docs/第五波专用技能-2026-11-23.md`）：
  - **`check_statistics`**（text；"这个数字对吗 / 说得是不是这个数 / 口径一样吗 / 帮我核对下数据"）：
    **统计说法核查**（layperson 主责）——贴一段含数字的说法，逐条把数字与已读来源正文做
    口径比对，给四态判语"一致 / 不一致 / 口径不一致 / 未核实到"；数值抽取、千分位与
    单位进率归一、约数容差（约/近 ±10%、超过=来源不低于、不足=来源不高于）与比对矩阵
    **全部由代码完成**，LLM 只做摘录结构化与段落定位（引文不逐字锚定即丢弃）；
    只比数字不判真假，「未核实到」不写成"数字为假"；原文一个数字都没有 →
    `no_factual_claim` 合法空出口。检索/读页各受 public-search/public-web 授权闸
    fail-closed，未授权零外发、状态如实。
  - **`compare_dossiers`**（left_id/right_id；"对比档案 #3 和 #7 / 这两份档案差在哪"）：
    **档案对比**（analyst 主责）——两份档案的只读 diff：结论标签演进（左档案首版 →
    右档案末版）+ as_of + 置信度档位徽章、证据条目与信源域名增减（按 url 去重）、
    两条声明原文的指纹相似度（达阈值只标「疑似同源」，**不是同一性证明**）；
    纯函数从档案库直读派生，**零模型零网络**，不做升级/降级判断、不评证据强弱与
    域名可信度；档案不存在/跨工作区同形拒绝，相同 id 指路 `get_dossier` 看版本历史。
  - **`event_timeline`**（query；"把某话题的事件按时间排一下 / 这事先后顺序是怎样的"）：
    **事件时间线**（monitor 主责）——按主题从授权检索渠道找来源、逐页读正文，抽出
    "有来源记录的事件"（归一日期 + 一句描述 + 逐字引文 + 来源 URL）按时间排成一条线；
    无日期事件单独成区不混主线，同源转载去重（合并不并结论）；不判真假、不外推趋势、
    不给分数，读页域名锁定为候选来源自己的域。
  - 三条的共享接线：`router.TOOL_ACTIONS` 17 → 20、`workflow/registry.py` 能力注册表
    10 → 13 条、`assistant_rules.json` 的 `role_tool_allowlists` 按主角色分发专用工具
    （check_statistics 仅 layperson+full、compare_dossiers 仅 analyst+full、
    event_timeline 仅 monitor+full，**analyst 与 monitor 不再同集**）+ 新增
    `statistics_model` / `timeline_model` 两个模型段（档案对比无模型段）、
    `loop._CARD_TYPE` 三条卡片映射 + `statistics_skills` / `timeline_skills` 两个服务工厂
    （档案对比不进服务盒）、`prompts.json` 的 router_system 目录补三条 action 与分流提示、
    前端 `cards.js` 新增 renderStatistics / renderComparison / renderTimeline 三张卡。
- **MCP 同期交付**：见下节。

## 记忆与完整性（2026-10-31，M3）

- **谣言库指纹秒回**：每次核查把原文归一化指纹（NFKC+去标点+blake2b shingle）沉淀进
  `claim_fingerprints` 表；相似说法再次出现时**先问再查**（"查过相似说法，秒回旧结论还是重查？"），
  绝不擅自断言同一谣言。阈值/ shingle 外置 `assistant_rules.json`。待决问句只对紧随的下一轮生效；
  "重查"按旧档案原文新建档案（不自动版本化到旧档案——避免擅自断言同一谣言），用户当轮的新措辞
  可在问句后直接发消息正常核查。
- **档案库页**：左栏档案入口 → 六章节视图（核查结论版本对比、证据批次、言论土壤、热度趋势
  SVG、观点光谱、背景解读），缺章如实标 absent。
- **Markdown 导出**：`GET /api/dossiers/{id}/export?format=md` 六章节+徽章+免责语+as_of 页脚。
- **被动提醒**：档案年龄/热度变化超阈值时，打开会话以一行浅色提示呈现（规则外置），无推送无打扰。
- **change_rate 触发**：同一档案的快照序列环比增幅达阈值即触发深读（单快照不触发）。

## 成本真实计数（2026-10-31，M4）

M4 起 `requests/tokens` 是**真实上游用量**，不再是粗口径估算（§8 成本模型的落地）：

- **计数点**：`src/mylocalai/llm/llm_client.py` 进程级计数器（`threading.Lock`）+
  **线程本地累积器**（`usage_mark()/usage_since()/usage_reset()`，2026-12-06 修复 N10）。
  requests 只在**真实发起并返回的上游调用**时 +1——缓存命中、single-flight 等待、预算耗尽
  未发起都不计；tokens 从响应 `usage.total_tokens` 取，取不到**如实记 0，不估算**。备用链的
  每次成功调用各计一次。
- **接线（2026-12-06，阶段 2.1）**：助手回合按"段"用线程本地累积器计量（route/tool/
  narration/summary），回合结束经 `SessionStore.record_turn_cost()` 写入 `turn_costs`
  表（schema v14，同 session+turn 幂等 upsert）；每轮 `done.cost` 徽章仍是实时的。
  批次分析按**条目**写入 `analysis_runs`（requests/tokens），批次 summary 的成本与条目之和
  对拍（`cost_source="items"`）。并发两回合的计量不再用进程全局快照相减，互不串账。
- **跨线程归集（2026-12-07 回归修复）**：RumorAgent 的 Agent 主线程/组件补算线程、classic judge
  的三路并行组件、以及 **LangGraph ToolNode 的工具执行线程池**都在子线程里调 llm_client，线程
  本地账收不到这些调用（真实体验复现：批次汇总 `cost={0,0}`、聊天核查只算到叙述那一次）。
  现在父线程把 `current_usage_totals()` 交给子线程 `attach_usage_totals()`：Agent 主线程与
  补算线程在入口 attach，judge 的并行组件在 `_run` 包装里 attach，**rumor 工具入口**则从
  `AnalysisState.usage_totals` attach（ToolNode 用 ContextThreadPoolExecutor 只继承 contextvars、
  不继承 threading.local，必须由工具自己挂账）。子线程的调用直接记回**发起回合**的累积器——
  批次逐条成本与工具段成本恢复真实值，并发回合之间仍各记各账（不串账）。
  真实复核（flash + reasoning=off，1 条材料批次）：批次 summary、done.cost 与档案 cost
  三者一致 = **7 requests / 5236 tokens**，修复前为 **0/0**。守护测试：
  `tests.test_cost_attribution_fix`。
- **可见处**：每轮 done.cost 徽章；左栏会话列表的会话累计成本（`/api/sessions` 每项附
  `cost`）；`/api/sessions/{sid}/messages` 与 `/api/dossiers/{id}` 附 `cost` 汇总。
  会话 cost 结构 = `{requests, tokens, complete, turns[], legacy, legacy_tool_runs}`：
  新数据按轮汇总；旧库没有 `turn_costs` 时如实退回 `tool_runs` 旧口径并标
  `legacy=true / complete=false`（前端显示"旧口径/不完整"），**不补造数字**。
- **口径边界（如实声明）**：Agent 的 LangChain 工具轮不经 llm_client，不计数；该轮会以
  `complete=false` 标注计量盲区。只统计真实落库值——缺哪块就少算哪块。守护测试：
  `tests.test_cost_accounting`、`tests.test_assistant_identity_cost_fix`、
  `tests.test_integration_fix`。
- **CI**：`scripts\ci.cmd` 一键（compileall src → 离线套件 → mock 闸门 28 条），用法见"测试"一节。
- **真流式评估（M4 结论）**：收益集中在闲聊车道首字（省约 2-4s），慢查车道几乎不动且
  LongCat SSE 支持未实测——**建议 M5 前不做**，拍板留给作者（详见 `docs/评估-真流式-2026-10-31.md`）。

## 智能助手 MCP 接入（2026-10-31，M2-9）

把助手核心（AssistantLoop）暴露成 MCP 工具，与网页端对话共用同一 loop 核心（同核：同一输入得到同一卡片）：

    .venv/Scripts/python.exe -m mylocalai.assistant.mcp_server    # stdio 传输

需要 mcp 包：`pip install mylocalai[mcp]`。暴露三个工具：

- `assistant_chat(message, session_id?)` —— 与助手对话一回合，同步返回结构化 JSON：
  reply（叙述）/ card（结论卡片载荷，与 web 端卡片事件同形状）/ action / dossier_id /
  degraded / cost / events（事件名序列）。传回返回值里的 session_id 可延续会话上下文。
- `assistant_sessions(limit)` —— 列出会话（id 可回传 assistant_chat）。
- `assistant_dossiers(query?, limit?)` —— 列出核查档案。

口径：助手**不判真假、只述证据**——汇总可核实的证据与来源立场并给出确定性结论卡片，
真伪裁决留给用户；降级时如实说明，不编造。库路径与网页端同库（data/dossier.db，
DOSSIER_DB_PATH 可覆盖）。测试：`tests.test_mcp_assistant`（同核对照、工具清单、守护路径）。

## 用户角色与档案工作区（2026-11-20，schema v6）

把"普通用户 / 专业用户"落成**同一产品内的多个档案工作区（Profile）**，不做账号体系
（本项目明确不做多用户与鉴权，部署口径是单用户本地工具）。顶栏切换器一键换边，
每个工作区有**独立的会话、档案与画像数据**（`profile_id` 分家，跨工作区访问一律按
"不存在"处理，不泄露别的工作区有哪些会话/档案号）。

| 角色 | 面向 | 现状（2026-11-20 阶段 1） |
| --- | --- | --- |
| `layperson` 普通用户 | 只做言论核查：输入一条消息，拿回结论 | 结论卡**简化呈现**（隐去 risk_score 数值、标注 presentation=simple，完整数值仍在档案库）；能力不裁剪 |
| `analyst` 专业用户 · 材料分析 | 分析辨别自行搜集的多条材料 | 批量核查入口建设中（阶段 2） |
| `monitor` 专业用户 · 领域监测 | 按领域自动搜集信息 | 订阅 + 服务内定时线程建设中（阶段 3） |
| `full` 全部能力 | 不按角色裁剪 | v6 迁移给存量数据的默认档，保证旧行为逐位不变 |

- **数据模型**：`profiles` 表（key/display_name/role）+ `app_state` 单行激活态；
  `sessions`/`dossiers` 加 `profile_id`（v6 迁移把存量数据回填到"默认档案"，
  role=full，旧档案可读、行为不变）。
- **接口**：`GET/POST /api/profiles`、`PUT/DELETE /api/profiles/{id}`、
  `POST /api/profiles/{id}/activate`；列表/详情/画像端点一律按激活档案过滤。
  资源路径 ID 无法解析为整数时统一返回 404（资源不存在），避免与会话/批次端点出现 422/404 分裂；正整数的业务校验仍按各端点既有 400/404/409 规则执行。
- **换角色怎么走（2026-11-24 v8，解决"不知道角色在哪切"）**：顶栏按钮常驻
  「档案名 · 角色短名」，点开菜单**顶部就是「切换角色（当前档案）」**——四个角色
  一键换、当前项打勾、每项带一句能力说明；左栏「当前档案」行右侧另有常驻
  「切换角色」按钮，打开同一个菜单并把焦点送到当前角色项。换角色走
  `PUT /api/profiles/{id}` 的 `role` 字段（与弹层「改角色」同一端点），成功后
  菜单就地打勾并给出结果行，同时派发 `mylocalai:profile-changed` 让左栏、
  材料批次/领域监测面板按新角色重判显隐。角色说明的唯一来源是
  `GET /api/profiles` 的 `roles[].description`（后端
  `dossier/profiles.py` 的 `ROLE_DESCRIPTIONS`），前端不自留一份文案。
- **删除保护**：最后一个档案、当前激活档案、仍有会话/档案数据的档案一律拒删（409）；
  2026-12-06 起按计划 0.6/N7 扩展为**关联订阅、关联批次（含批次原文）也一律 409** 并给出处理
  指引（不自动级联删历史，避免静默丢数据）。
- **故障时 fail-closed（2026-12-06，计划 0.7）**：激活档案解析失败 → 相关 Web API 返回
  **503**（detail 中文可诊断，绝不退化成"不过滤 = 全库读取"）；角色解析失败/未知角色 →
  受限写操作 **503**（不再默认按 full 放行）；未知角色的能力白名单为空（受限能力全拒）。
  健康库确实没有激活档案时语义不变（仍按"不过滤"处理）。
- **口径**：角色只改**呈现、数据范围与可用工具**，不改判定语义；`verdict.assess`
  打分、隐私 fail-closed 授权、路由四层防护链均不随角色放宽。
- 测试：`tests.test_profiles`（迁移回填 / CRUD / 分家 / 跨区防护 / layperson 卡片 /
  Web API 全链 + `roles[].description` 对拍）、
  `tests.test_website_chat`（`TestProfilesFrontendConsistency` 锁角色切换入口：
  顶栏角色标签、左栏按钮、菜单角色区、PUT role 调用与说明来源）。
- 四个角色各自的工作流程示意图、通用/专用 skill 的功能与定位、能力 × 角色裁剪矩阵：
  `docs/角色工作流与Skill定位总览-2026-11-23.md`。

### 专业用户 A · 材料批量分析（阶段 2）

`analyst` 档案工作区左栏「材料批次」面板：多行文本（每行一条）/ 文件上传
（txt/md/csv/json，内存解析不落盘）/ URL 列表（受控抓取，未授权记 blocked）三种输入，
一次最多 8 条、双预算（条目 90s + 整批 900s）。逐条走 RumorAgent 全链路并自动建档；
同源材料（指纹 Jaccard ≥ 0.72）分组呈现但**各自判定**；单条失败不阻断，预算用尽或
取消的条目标 `not_run`（不把"没跑"显示成"没发现"）。

- **接口**：`POST /api/batch`（202 + 后台跑）、`GET /api/batch`、`GET /api/batch/{id}`、
  `GET /api/batch/{id}/stream`（SSE 进度）、`POST /api/materials/upload`；
- **汇总卡**（`batch_summary`，零 LLM 纯函数）：状态计数 / 结论分布 / 疑似同源组 /
  逐条结论与档案链接 / 降级清单；
- **隐私（2026-12-06，BUG-01）**：`raw_input` 关闭时，批次文本材料、URL 抓取正文与由材料
  摘要派生的默认标题**不落库**——原文只在本次分析的内存里交给 worker 使用，详情/历史不回显；
  开启时写入 `raw_input_expires_at`，到期由后台维护与清理入口擦除 `batch_items.raw_text`。
  历史数据不追改，靠显式清理/到期清理回收。
- **成本（阶段 2.1）**：每条条目分析写入自己的 `analysis_runs`（requests/tokens），批次
  summary 的成本与条目之和一致（`cost_source="items"`，可对拍）。
- **前端链路（N8，2026-12-06）**：批次进度复用 `cards.js` 的
  `ChatCards.readSseStream(resp, handlers)`（与对话流同一份拆帧实现），
  "创建 → 流式进度 → 卡片 → 完成"链路恢复；上传解析带请求序号与文件名身份，
  乱序/迟到的上传响应不会覆盖当前所选文件。
- **并发槽位（N4）**：`POST /api/batch` 的并发名额在"建批次失败/起线程失败"时立即归还，
  连续失败不会把批次功能整体锁死到进程重启。
- **降级聚合（2026-12-07 第三轮 UX）**：汇总卡 `degraded` 同时聚合条目分析降级信号
  （`degraded_components` / `agent_error` / 未归档原因），与条目 `analysis_runs.degraded`
  同源一致；已完结批次的 SSE 重放改用库内 summary，刷新页面不丢降级与三要素标注。
  批次卡 `as_of` 用批次收尾时间（此前为空串）。
- **schema v7**：`batches` + `batch_items`（group_id 同源分组、status 六态）；
  v14 增 `batch_items.raw_input_expires_at`（原文到期列，见"数据保留"）。
- 测试：`tests.test_batch`（存储 / 分组 / 汇总 / 编排八场景 / Web API / 上传解析）、
  `tests.test_privacy_persistence_fix`（原文策略与到期清理）。

### 专业用户 B · 领域监测订阅（阶段 3）

`monitor` 档案工作区左栏「领域监测」面板：订阅话题（可选关键词与域名限定，
频率下限 300 秒），到点由**服务内调度线程**自动跑检，也可手动"立即运行"。每轮
受控检索（`site:域名` 变体 ≤3 个，引擎不支持时如实标注）、证据落订阅专属监测
档案、关注度快照用本次检索结果现算（零额外联网）；变化摘要只述事实（URL 差集 +
E 分首末差，不外推）。

- **接口**：`GET/POST /api/subscriptions`、`PUT/DELETE /api/subscriptions/{id}`、
  `POST /api/subscriptions/{id}/run-now`（202 + 后台；订阅暂停/已取消/授权撤权时
  **409 且零外发**，不再空跑）、`GET /api/subscriptions/{id}`（详情 + 运行历史 + 最新变化卡）、
  `GET .../runs`；
- **首跑时间（2026-12-06，计划 0.6）**：新建订阅的首次运行时间 = 创建时间 + `frequency_s`，
  不再"创建即到期"；
- **授权闸**：每轮运行前查 public-search 外发授权，未过 → `blocked`、订阅暂停并
  写明原因，**零外发**（fail-closed）；撤权/暂停/删除后 worker 收到**协作取消信号**：
  后续不再发起请求、不再写证据，且陈旧快照不会把用户手动暂停的订阅恢复成启用；
- **证据正文（BUG-02/05/27）**：证据 `snippet` 服从 `external_cache` 保存开关与保留期——
  关闭时只保留 URL/标题/立场等短元数据；订阅主题 `claim_excerpt` 作为必要短元数据保留，
  用于列表与去重，但**不等同于原文正文**；
- **调度**：web lifespan 起 daemon 线程（tick 60s、串行、单 worker 假设 + 启动
  告警）；关服即停，产品口径如实告知；
- **0 结果诊断与触发时刻（2026-12-07 第三轮 UX）**：`run.summary.quality` ∈
  `empty` / `no_sources` / `all_blocked` / `all_failed`（授权闸/检索异常路径为
  `blocked` / `error`）+ `quality_reason`（优先检索层真实原因），`/api/subscriptions/{id}`
  的 runs、变化卡与 monitor.js 运行行显示「本轮 0 条原因」，不再只给 `ok` 与 0；
  同时修复"真实检索结果被整批丢弃"（`SearchResult` 对象兼容）导致的恒 0 条。
  `started_at` 记实际触发时刻（run-now 请求到达 / 调度 tick 开始），`created_at` 才是
  建行时刻，旧 run 不追改；
- **schema v8**：`subscriptions` + `subscription_runs`；
- 测试：`tests.test_monitor`（存储 / due / 变化摘要 / 编排含 blocked 零外发 /
  失败不卡死 / API / 调度 tick / 暂停与首跑时间）、
  `tests.test_web_scope_action_fix`（暂停 run-now 409、协作取消、陈旧快照不恢复启用）。

## 参谋与洞察（2026-10-31，L4）

"越用越聪明"（§2.5）的兑现点：三种积累全部 **SQLite 聚合 + 纯函数离线推导，零 LLM 调用**，
数据只来自你自己的档案库。单页化后不再单独开「参谋」Tab：左栏「**我的画像**」三个按钮
（话术模式库 / 信源画像 / 本周简报）点一下就在对话流里出一张 `insights` 卡，
也可以直接对助手说"看看我的画像"。三个只读端点契约不变，仍可直连：
`GET /api/insights/patterns`、`/api/insights/sources`、`/api/insights/weekly?days=7`
（页面走 `insights` 工具的 `action` 通道，不直连端点——直连会绕开会话史、事件流与取消链）。

- **话术模式库**：核查落库时把初扫 markers（patterns 六类风险特征 + 三类可信度线索）结构化
  沉淀进 `dossier_markers` 表（schema v4，一档案一条幂等）；跨档案聚合出"你查过的档案里
  各话术模式命中多少、最新结论标签分布、常见组合是什么"（`tests.test_insights`）。
- **信源画像反哺抬分**：按域名聚合证据史（域名从 url 现算，与引擎同口径 normalize）——
  某域名在你的档案里反复为**已证伪结论**（高风险谣言/疑似谣言）提供反驳证据，默认 ≥2 次
  （`assistant_rules.json` 的 `source_profile.min_refutes` 可调）即记入个人画像；此后
  verify/recheck 装配引擎时把画像注入 `collect_evidence(source_profile=…)`，该域名当前的
  "反驳"条目并入可靠反驳独立域名集合（官方口径不变），stance_summary 增加
  `profile_refute_domains`/`profile_refute` 标注。**空画像/不传画像时输出与从前逐位不变**（守卫测试锁定）；
  画像只来自档案库 SQL，LLM 输出没有写画像的通道（`tests.test_source_profile_lift`）。
- **个人信息环境周报**：按时间窗（默认 7 天，1-90 可调）聚合新档案 / 结论分布 / 分析运行与
  真实成本（requests/tokens）/ 高频话术 / 辟谣主力域名 / 热度快照 / 指纹沉淀量；无推送无打扰，
  点「本周简报」才算（§2.2 不制造新压力）。
- 三端点全部只读、聚合函数永不抛；库不可用时降级为 503 或合法空结构（均为诚实降级）；
  画像卡数据为空显示"暂无数据"。`insights` 工具的 digest 只把**计数**交给叙述层，
  域名明细只进卡片、不进模型上下文。
  测试：`tests.test_insights_api`（端点 + 前后端自洽）、`tests.test_insights`、
  `tests.test_source_profile_lift`。

## 监测平台（2026-11-20 起；schema v10–v15）

后台按监控词**自动发现**热门信息 → 本地初筛（零 LLM）→ 对过门槛候选联网深查 →
**纯函数推导传播风险** → 平台页分级展示与预警；一轮巡检收尾再生成一份结构化
**巡检报告**。默认关闭（`platform_rules.json` 的 `enabled`，web 不开服务就不巡检；
CLI + 计划任务是另一通道），隐私 fail-closed（外部检索未授权 → 整轮 skipped，
不外发、不落库、不静默）。完整契约见 `docs/监测平台规格-2026-11-20.md`。

2026-12-06「网页端与外发功能修复」批次（计划 0.4 / 0.5 / 1.1）在该节之上补了四条硬约束：

- **调度开关边界 + 单飞**：`enabled=false` 后跨一个 interval 不再周期扫描（每轮扫描前
  重读开关），重新打开后按下次检查恢复；手动巡检在自动开关关闭时仍可用（受实时授权门
  约束）；手动触发在起线程前原子占位，重复/并发触发只有一个 `started=true`。单机单进程
  口径——多 worker 跨进程单飞列为后续改进。
- **试运行授权门**：`POST /api/platform/sources/{id}/test`（含 alias
  `POST /api/platform/sources/{id}`）在发请求前校验 public-search 外部处理授权，未授权
  返回 **403** 中文 detail、**HTTP 调用数为 0**；Runner 每轮刷新偏好并在实际外发前再次
  核验，撤权后停止后续外发（已完成条目保留，状态 `partial`/`skipped` + 原因码）。
- **逐跳 SSRF 校验 + 硬读取上限**：不再自动跟随重定向——每一跳都重校验 scheme 与解析后
  主机必须是公网（拒 loopback / private / link-local / reserved / multicast / `0.0.0.0`
  与 IPv6 等价段），跳数 ≤3；流式分块读取累计到硬上限立即停止（检索/页取 600KB、RSS
  1MB），`Content-Length` 只做提前拒绝，成功/超限/异常/取消所有路径都关闭响应。
  DNS rebinding 的 TOCTOU 窗口与出口代理列为后续改进。
- **偏好现取**：平台与订阅链路的每个外发决策点读 `core.privacy.current_preferences()`
  （按文件签名缓存、PUT 后立即失效），隐私面板保存后下一请求即生效、无需重启。
  守护测试：`tests/test_outbound_guard_fix.py`、`tests/test_privacy_freshness_fix.py`。
- **巡查时限与手动深查豁免**：`platform_rules.json` 的 `scan_deadline_s` 默认 **3600 秒（1 小时）**，设为
  `0` 表示扫描阶段不限时。手动巡查可选“深查/报告不限预算与时限”，只豁免本地深查额度及
  深查/报告 deadline；不保证外部模型、检索服务、网络或供应商自身请求超时/故障成功。自动巡查
  不启用此选项；取消信号、隐私授权、外发安全门和结果保存策略仍照常生效。

信息流 `GET /api/platform/feed` 在原 `status`（发现/深查结论状态）之外透出
`deep_status` 与 `deep_reason`，不改变旧 `status` 的含义。深查状态闭合集合为
`not_triggered` / `budget_exhausted` / `deadline_exhausted` / `failed` / `degraded` /
`completed`；平台页徽章与展开详情依服务端状态和原因码显示，不自行计算触发阈值。
新巡检记录由服务端写入实际原因；v13 迁移不推断旧记录历史，新增字段留空。若旧记录
字段为空或状态未知，平台页保留原徽章并标明“历史原因未知”。具体原因码、触发口径见
`docs/监测平台规格-2026-11-20.md` 的“信息流深查状态字段”章节。v15 起新写条目另透出
`deep_trigger`（进入深查的原因：`marker_triggered` / `heat_threshold_met`，未触发为空串），
与 `deep_reason`（结果原因）分列；同时存储原文发布时间、首次收录/最近命中时间、累计命中
次数与 `verdict_confidence` / `has_factual_claim` / `verdict_basis` / `marker_points` 等
字段（见下文“P0/P1 巡查修复”小节）。

信息流 API 同时保留兼容的扁平 `entries`，并新增按 `query_id` 分组的 `topics` 与每条目的
`query_text`。平台页卡片显示监控话题标签，防止多话题条目在列表中失去归属；旧 API 没有
话题字段时仍显示原信息流内容。信息流按话题分组收拢，默认展开第一组；顶部「巡查范围」可选
全部或一个启用话题，选单话题时信息流只呈现该话题。

深查热度门槛默认 `screen.heat_screen_e=20`（此前为 30、更早为 40），让更多中等热度候选进入深查；
本地话术风险命中仍可独立触发。单轮深查数量与时限仍由 `deep_verify.max_per_scan`（默认 3）和
`deep_verify.deadline_s`（默认 **3600 秒 = 1 小时**）控制，门槛调低不绕过隐私授权、预算、截止时间或模型服务自身限制；
整轮扫描墙钟 `scan_deadline_s` 同为 3600 秒（1 小时）。

平台页 `POST /api/platform/scan` 支持可选 JSON `{ "query_id": <监控词ID> }`：省略请求体或
留空时仍巡查全部启用话题；指定 ID 时只对该启用话题执行本次手动巡查、收集条目并生成报告，
不存在/已停用的话题会被拒绝。该范围是**单次触发级**，不改变自动定时巡检的全量范围。六模块
报告中的摘要、核心事实与洞察继续按话题归组，并以可展开收栏呈现；旧版报告/API payload 兼容。
平台报告卡按状态接口返回的最近巡检 `scan_id` 读取对应报告；该轮没有持久化报告时显示空态，
不回退展示其它轮次的报告内容。

### 巡检报告（2026-11-24，schema v12：scan_reports；当前总 schema v15，报告 schema v2）

巡检收尾（status 定稿后、`scan_runs` 落账前）由 `platform/report` 技能生成一份
结构化六模块报告：代码汇总（计数/分布/环比，零 LLM）+ LLM 一次调用（只做语言组织与
逻辑判断；解析失败/截断/仅思考时在同一 deadline 内最多重试一次）+ 代码校验器（安全闸/截断/白名单）。条目输入按监控话题分块；报告摘要、发现、
事实记录与洞察均按话题归组，来源条目事实和模型观点分别呈现。**四个出口共用同一份 payload**，
各出口只做呈现裁剪、不改写不补造：

| 出口 | 入口 | 说明 |
|---|---|---|
| 平台页 | `#platformReport` 报告卡（按状态中的 `scan_id` 请求 `GET /api/platform/reports/{scan_id}`） | 展示六模块：标题与基本信息、结论先行的执行摘要（核心结论→关键发现→主要建议）、数据来源与范围口径、核心信息总结（关键事实/核心数据/主要变化/事件卡与观点分开）、分析洞察、风险与局限；摘要/发现/事实/观点/洞察按话题收栏。`llm_status≠ok` 时仍展示代码兜底摘要/结论/发现/建议（标“代码兜底”）、来源记录与局限，并注明“叙述总结未生成（原因）；计数与来源事实为代码汇总，仍有效”；新增来源档位徽章与层级分布、发布跨度与首次收录分开、候选漏斗、对比句与范围变化、事件卡、通知/降级提示与深查摘要；旧 payload 回退旧渲染；加载失败与"没有报告"分开呈现 |
| CLI | `python -m mylocalai.platform --once` | 打印六模块和话题分组，执行摘要按核心结论→关键发现→主要建议呈现；事实行带原文摘要、来源档位、发布/首次收录时间、存量命中与深查状态；事件卡按确定性事件聚类输出（阶段、成员 E id、来源、代表条、原文摘要、方法与依据），不再把事件写成按风险/E 排序的条目；非 ok 仍展示代码兜底叙述（标来源）、代码汇总、来源记录与局限，并说明叙述未生成的原因；旧 payload 回退旧输出；`--json` 路径不变 |
| REST | `GET /api/platform/reports?limit=10`（limit 夹取 1–50，空库合法输出）、`GET /api/platform/reports/{scan_id}`（404「巡检报告不存在: {id}」） | 只读 `scan_reports`，本模块不重组、不改写 |
| 对话 | 助手工具 `platform_feed` kind=`report`（零 LLM 只读）+ `cards.js renderPlatformReport` | 轻量卡；空库合法空卡（「暂无巡检报告」）；坏库诚实降级 |

- **LLM 角色三分**：**语言组织与逻辑判断给模型**（把代码算好的数字和条目组织成
  人能读的报告、连起点与点之间的逻辑关系）；**真假判断不给**（命中"是真的/是假的/
  属实"等真假判定词或"证明/无疑是"等过度断言词即整条丢弃）；**打分/分级/计数/选站
  也不给**（E、环比、风险档位、深查结论全部代码算，模型只原样转述，不补数值/URL）。
  模型不可用时，叙述字段改由代码按同一事实口径确定性兜底（`source:"code_fallback"`），
  不改变上述分工。
- **六模块与分话题**：payload 新增可忽略的 `sections` 字段，原 16 个顶层字段保持兼容
  （报告新增字段全部 additive，`report_schema: 2`；旧 payload 缺省按 1）。模块顺序为：
  ①标题与基本信息；②执行摘要（结论先行：总体核心结论、分话题关键发现、主要建议）；
  ③数据来源与范围口径（来源与来源档位、发布跨度/首次收录跨度/时效、业务/样本范围、指标定义、统计口径）；
  ④核心信息总结（代码列关键事实、核心数据、主要变化、确定性事件聚类的事件卡，LLM/代码兜底观点单列）；
  ⑤分析洞察（趋势、对比、原因、影响、问题与机会）；
  ⑥风险与局限（缺口、通知/降级提示、深查摘要、样本偏差、口径限制、不确定性、后续跟踪）。
  数据缺失写“未提供/未统计”，不由模型补造；分话题条目与引用 ID 在代码校验中分别限定。
- **核心数据与主要变化**：第 4 模块 `core_information.topics[]` 按话题展示代码计算的
  话题级热度代理 E（带 `e_scope:"topic"`、`e_basis` 与基准轮 `baseline_e/baseline_scan_id`）、
  环比状态（`no_baseline/flat/up/down/unknown`，有符号增幅，无基准为 `null` 而非 0%）、
  候选漏斗（命中/新增/跨轮已见）、深查执行/有效核查/深查子漏斗、最高话题级传播风险与风险分布；
  跨轮对比由结构化 `comparison` 给出候选新增/深查执行/降级事件三项（含上轮值、差值、方向、
  降级改善/恶化判定与范围变化提示），旧 `changes` 四键仍保留。E 或环比缺乏依据时写“未提供”，
  不把缺失值冒充为 0。
- **enabled 开关**：`platform_rules.json` 的 `report.enabled`（默认 `true`）——
  `false` 时完全不调 LLM，报告只有代码汇总与代码兜底叙述；`llm_status` 七态封闭集
  （ok/disabled/unavailable/budget_exhausted/cancelled/skipped_empty/error）如实记账，
  `narrative`（`status/reason_code/reason_text/impact/attempts`）给出细分原因与影响面；
  每种降级都有中文原因，title/summary 与每个话题的 `topic_reports` 由代码兜底
  （LLM 正常但个别话题缺失时也按话题字段级兜底，标 `source:"code_fallback"`），
  **绝不为有输出而编**。
- **输出预算与时限（2026-12-19 再提升）**：`report.max_tokens` 默认
  **1000000**、合法区间 `[200,5000000]`（历史：默认 1200→16000→100000→1000000，上限
  4000→32000→500000→5000000）；`report.deadline_s` 默认 **3600 秒（1 小时）**、合法区间
  `[10,3600]`（历史 60→180→600→3600）；`report.max_parse_retries` 默认 **1**、合法区间
  `[0,3]`（解析类失败在同一 deadline 内最多重试次数）。`platform_rules.json`、`platform/rules.py`、
  `platform/report/pipeline.py` 与 `runner._build_report` 的兜底默认同值。
  同批把巡查时限一并上调：`scan_deadline_s` 300→**3600**、`deep_verify.deadline_s` 180→**3600**，
  平台 runner 装配 RumorAgent 时把其单条 `deadline_s` 设为 `deep_verify.deadline_s`（不再固定在
  内置默认 150s 提前掐断）。
  **high 推理档的思考过程同样占用输出预算**：实测 1200/4000 时正文被截断或为空
  （`finish_reason=length`），8000/16000 才能完整返回 JSON；默认 100 万给多话题洞察、
  重试与备用链留足余量，调低 `max_tokens` 或 `deadline_s` 前先按所用模型的推理档位
  与报告规模评估。
- **失败归类口径**：`llm_status` 仍为七态封闭集，但不再把"模型有响应、正文不可用"
  误报成"模型不可用"：
  - 模型输出无法解析（如 `chat_json` 返回「模型返回无法解析的JSON」），以及输出被截断
    （`finish_reason=length`、正文不完整）或仅返回思考内容（无正文）→ `llm_status=error`、
    `category=llm_bad_output`、gap「模型输出无法解析」，`narrative.reason_code` 细分
    `llm_parse_error/llm_truncated/llm_reasoning_only`；解析类失败在同一 deadline 内最多
    重试 `max_parse_retries` 次（默认 1），重试耗尽后仍按此口径记 error；
  - 模型输出预算被思考过程耗尽（`finish_reason=length`、content 为空、只返回思考过程，
    `chat_json` 返回「模型输出预算耗尽，仅返回思考过程」）→ 不再把
    `reasoning_content` 当成功正文，归 `budget_exhausted`（`llm_budget`），不重试；
    `finish_reason=stop` 的既有思考兜底保留；
  - 真正的 API/连接/鉴权/未配置类失败（含 HTTP 503）→ `unavailable`（「模型不可用」，
    `category=llm_unavailable`，`narrative.reason_code=llm_http_error`，不重试）；返回形状
    不符/缺全部关键键 → `unavailable`；调用抛异常 → `error`（`llm_exception`）。
- **条目引用兼容**：`analysis` 与 `topic_reports`（含 `key_findings`/`opinions`/六类
  洞察）的 `entry_ids` 接受整数 `79`、数字字符串 `"79"` 与 prompt 标签 `"E79"`
  （大小写不敏感），代码统一归一为整数、按本轮/本话题白名单校验并去重；未知、越界、
  未落库占位 id 仍移除并记 `unknown_entry_id`，跨话题引用仍被拒绝。
- **分析洞察**：六类洞察数组（`trends`/`comparisons`/`causes`/`impacts`/`problems`/
  `opportunities`）元素形状为 `{"text": "...", "entry_ids": [...]}`；`SKILL.md` 与
  机器契约要求只要有传入条目且能给出有依据的观察（包括样本有限、来源单一、未深查等
  局限性问题）就写入对应类别，**不得六类全留空**，确无依据的分类才留空、不得编造；
  模型仍全空但 `llm_status=ok` 时平台页给出一行明确说明（不显示"模型不可用"）。
  空数组本身不视为模型失败。
- **巡查进度（真实后端驱动）**：`PlatformRunner.scan(..., progress_cb=None)` 在真实节点
  上报 `{stage, label, detail, percent, query?, query_index?, query_total?,
  candidate_index?, candidate_total?}`：`preparing`（准备巡查）→ `collecting`
  （采集与初筛，按话题/候选推进，空话题不卡住）→ `verifying`（仅实际进入深查时上报
  当前话题/候选）→ `reporting`（正在生成巡查报告，说明最长约 1 小时）→
  `finishing`（落库/收尾）；`percent` 单调不降 0–100，回调异常不影响巡查，早退/
  取消/报告失败也收口到 100。`PlatformScheduler` 线程安全保存进行中快照并通过
  `GET /api/platform/status` 的 `progress` 暴露（含后端实时 `elapsed_s`）；手动占位与
  自动循环启动即 `preparing 0%`，结束后 `scan_in_progress=false` 时 `progress=null`，
  不暴露陈旧进度；不含 `progress_cb` 的旧 StubRunner 仍兼容。平台页在巡检提示行下方
  显示 `#platformScanProgress` 进度条（`role="progressbar"` + aria 取值/标签）：阶段
  中文标签、百分比、当前详情、已用时（每 2 秒轮询刷新），无进度/结束/失败即隐藏复位；
  刷新页面若巡检仍在进行可从 `/status` 恢复进度并续轮询；`SCAN_POLL_TIMEOUT_MS` 由
  150000 调为 **7500000**（125 分钟），覆盖 1 小时扫描 + 1 小时报告阶段并留 5 分钟余量，避免进度中途停更。
- **报告是增益面**：报告技能不可用 / LLM 失败 / 落库失败都只留 warning，巡检状态与
  返回绝不被拖累；`skipped`（未授权/无监控词）两条早退路径没有可汇总的一轮，不产报告。
- 平台内部技能 `patrol-report`（`platform/report/SKILL.md`）**不占十三项用户能力
  枚举**、不新开对话 action；对话侧只经既有只读工具 `platform_feed` 触达。
- 测试：`tests/test_platform_report.py`（78 例：聚合/分话题隔离/六模块与时间范围/叙述/安全闸/截断/七态降级与错误归类/代码兜底/深查拆分/候选漏斗/comparison/data_quality/notices/时间跨度/`E79` 条目 ID 兼容/六类洞察形状/预算默认 1000000/3600 与 5000001→5000000、3601→3600 边界/解析重试/坏输入/payload 兼容），`tests/test_llm_resilience.py`（15 例，含 `finish_reason=length` 预算耗尽不再把思考草稿当正文、`stop` 兜底保留），`tests/test_platform_scheduler.py`（含手动触发与自动循环进度快照、实时 elapsed_s、结束后 progress=null、旧 StubRunner 兼容），`tests/test_platform_runner.py`（含报告 deadline 兜底 3600s、进度阶段/百分比/话题候选字段/回调异常隔离/早退与报告失败收口），`tests/test_platform_api.py`（含 `/status.progress` 透传、进度条 aria/渲染/隐藏复位/轮询超时静态契约）；事件聚类见 `tests/test_platform_events.py`，URL 去重键见 `tests/test_platform_dedup.py`，v15 时间/存量字段与回填见 `tests/test_platform_time_fields.py`，LLM 完成诊断与默认关闭 reasoning 见 `tests/test_llm_json_diagnostics.py`，报告契约 v2 见 `tests/test_platform_contract_v2.py`；另有 `test_platform_heat` / `test_platform_risk` / `test_platform_rules` / `test_platform_store` / `test_platform_tool` 的既有接线与持久化回归。

### P0/P1 巡查修复（2026-12-18，报告 schema v2；总 schema v15）

针对巡查报告“叙述一挂就空、热度/风险口径含混、候选数与深查数对不上”的问题，本批次把
叙述可靠性、指标口径、事件视图和存储时间字段一起校正。报告仍遵守上面的分工与安全闸：
计数/分级/来源事实由代码汇总，模型只做语言组织；新增 payload 字段全部 additive，
旧客户端按 `report_schema` 缺省 1 兼容。

**LLM 调用、重试与诊断（截断/仅思考不再混成一句解析失败）**

- `report` 默认规则：`max_tokens=1000000`（历史 1200→16000→100000→1000000；合法区间
  `[200,5000000]`，旧上限 4000→32000→500000→5000000）、
  `deadline_s=3600`（历史 60→180→600→3600；合法区间 `[10,3600]`）、`max_parse_retries=1`（夹取
  0–3）；`deep_verify.deadline_s` 默认 120→180→3600（1 小时）；`scan_deadline_s` 默认 300→3600；
  `report.enabled`、`max_llm_calls=1`、
  `max_entries=20`、`max_chars_per_entry=300` 不变。`platform_rules.json`、
  `platform/rules.py`、`pipeline.DEFAULT_REPORT_RULES` 与 `runner._build_report` 的兜底
  默认同值；平台 runner 装配 RumorAgent 时把单条深查 `deadline_s` 对齐为 `deep_verify.deadline_s`。
  **high 推理档的思考过程同样占用输出预算**：实测 1200/4000 时正文被截断或
  为空（`finish_reason=length`），8000/16000 才能完整返回 JSON；调低 `max_tokens` 前先
  按所用模型的推理档位留足预算。
- 报告默认调用 `chat_json(..., extra_params={})`，显式不发送模型注册表的 reasoning 档位；
  `chat_json` 默认 `enable_thinking=False` 且未传 `extra_params` 时同样不应用注册表
  reasoning 参数（传 `{}`），只有 `enable_thinking=True` 或显式 `extra_params` 才按
  调用方/注册表发送。目标是给正文留足输出预算，避免推理把 JSON 挤到截断。
- 解析失败/被截断/仅返回思考内容（无正文）时，在同一报告 deadline 内最多重试
  `max_parse_retries` 次（默认 1，夹取 0–3）：第二次的 user 末尾追加“上次输出无法解析/被截断；请只输出合法 JSON，压缩篇幅确保闭合”，
  `narrative.attempts` 如实记尝试次数；重试耗尽后按输出层失败归类（见下）；预算耗尽、取消、HTTP/异常不重试。
- `chat_json` 解析失败保留前缀“模型返回无法解析的JSON”，并追加完成诊断：
  `finish_reason=length` → “（finish_reason=length，输出疑似被截断，content_len=N）”；
  正文为空、仅返回思考内容 → “（仅返回思考内容，无正文）”。`last_completion_meta()`
  可读线程本地最近一次真实响应的 `finish_reason/content_len/reasoning_only/usage`
  （缓存命中、预算耗尽、HTTP 失败不产生新完成，返回空口径）；pipeline 据此把失败归因为
  `llm_truncated/llm_reasoning_only/llm_parse_error/llm_http_error/...`。

**兜底叙述与 `narrative`**

- 新增顶层 `narrative`：`{status, reason_code, reason_text, impact, attempts}`；`status`
  与 `llm_status` 同七态；`reason_code` 细分 `ok/disabled/skipped_empty/cancelled/llm_budget/
  llm_exception/llm_truncated/llm_reasoning_only/llm_parse_error/llm_http_error/llm_unavailable`；
  `impact` 说明“仅影响 LLM 叙述字段；计数、条目与来源事实仍为代码汇总”。
- 失败归类：解析失败、`finish_reason=length` 正文被截断、仅返回思考内容（无正文）→
  `llm_status=error`、`errors.category=llm_bad_output`、gap「模型输出无法解析」，
  `narrative.reason_code` 细分 `llm_parse_error/llm_truncated/llm_reasoning_only`；
  HTTP/API/连接/鉴权类失败（含 HTTP 503）→ `llm_status=unavailable`、
  `errors.category=llm_unavailable`、`narrative.reason_code=llm_http_error`（不重试）；
  输出预算被思考过程耗尽（`finish_reason=length`、content 为空、只返回思考过程，错误串
  为「模型输出预算耗尽，仅返回思考过程」）→ `llm_status=budget_exhausted`、
  `errors.category=llm_budget`，不重试；调用抛异常 → `error`（`llm_exception`）。
- LLM 非 ok 时，每个话题仍产出确定性 `topic_reports`（条目 `source:"code_fallback"`）：
  `conclusion`、`opinions`、`key_findings`（最多 3 条，`《标题》（来源域名，档位）`，带 entry_ids）、
  `trends/comparisons/problems`（按 `growth_state`、基准轮/范围变化、覆盖率缺口生成），
  其余维度空数组；`followups` 由未深查/降级/失败等缺口生成，名额未满时补“关注下轮热度变化”
  等跟踪建议（最多 3 条）。
- LLM 成功时清洗后的条目带 `source:"llm"`；若整体 ok 但某话题没有 `topic_report`，该话题
  单独用代码兜底，不留空。`narrative_source`（顶层与 `sections.executive_summary`）
  为 `llm` 或 `code_fallback`；`summary` 缺失时仍用确定性代码概述。

**话题级 E；有符号环比与增长五态；风险计分与来源档位**

- `E` 是**话题级热度代理**（不是单条文章热度，也不是内容可信度）：`topic_stats[]` 带
  `e_basis:{x,y,z,quality,estimated}` 与 `baseline_e/baseline_scan_id`；`core_information.topics[].metrics`
  另标 `e_scope:"topic"`（风险为 `risk_scope:"topic"`）并带 `e_basis`、`growth_state` 等
  （runner 的 `queries[]` 另带 `baseline_at`）。
- 环比改用有符号 `signed_change(new, old) = (new−old)/old`（old 缺失/0/非法或 new 非法 →
  `None`，不猜 0）；`growth_state` 为封闭五态 `no_baseline/flat/up/down/unknown`，
  报告按“暂无基准/上升/下降/持平/未知”展示。`queries[].growth` 为百分数（×100、两位小数）
  或 `null`；报告 `growth_percent` 允许 `null`。无基准不再显示成 0%。
- `assess_spread_risk`：`growth` 接受 `None` 或签名小数（下降为负），增速因子
  `max(0, min(1, g))×100`——只有正向增长加分，回落/无基准记 0，不因回落抬高传播风险；
  reasons 对应“热度环比增幅 +x%”“热度较上次回落 x%”“热度较上次持平”“无历史基准（不计增速）”。
- 覆盖面按**去重域名数** `distinct_hosts` 计分（缺失才退回 `total`），
  `risk.breadth_full_sources` 默认 10→8；`official` / `reliable`（官方权威档 + 权威媒体/辟谣平台档计数）
  只进 `reasons` 展示、不进分数。reasons 不再写“独立信源”，改为
  “相关条目 N 条（去重域名 D 个；权威及以上 R 条）”；条目仍保存 `spread_risk_score` 与
  `spread_risk_factors`。
- 来源档位贯穿展示：facts 带 `source_tier/tier_rank`，`scope_methodology.source_details`
  （`domain/tier/tier_rank/entry_count/entry_ids`）与 `source_tier_counts` 给出按档位的来源明细；
  平台页、CLI、对话报告卡以档位徽章/文本展示（官方权威、权威媒体/辟谣平台、一般门户媒体、
  自媒体/UGC、未知来源），仅作来源画像，不参与打分，也不等于“独立信源”。

**候选漏斗、URL 去重与深查口径**

- 候选漏斗（`counts`/`queries[]`/`topic_stats[]`/`sample_scope` 同口径）：
  `candidate_hits`（= `hits`，批内 URL 去重与标题指纹去重后进入本轮处理的候选数）=
  `new_candidates`（新增落库数，旧 `counts.candidates` 保留同值）+ `existing_url_hits`
  （跨轮 URL 已见数，旧 `counts.deduped` 保留同值）。批内 URL 重复计 `batch_url_deduped`、
  标题指纹合并计 `fingerprint_deduped`，两者不计入命中。`topic_stats[].candidates` 改为该话题
  新增落库数，另带 `hits/existing_url_hits`；`counts.queries` 等旧键保留。
- `deduped` **只统计跨轮 URL**（`feed_entries.url` 唯一约束命中），不再拿它充当候选总数或
  批内去重；重复 URL 命中时调用 `touch_feed_entry` 更新 `last_seen_at`、`seen_count+1`、
  `last_scan_id`，不改 `first_seen_at/published_at/discovered_at/created_at`。
- URL 去重键 `url_dedup_key`：去 fragment、host 小写、path 去尾斜杠；query 只剥**跟踪/归因
  白名单**（`utm_*`、`share_*` 前缀，以及 `spm`、`spm_id_from`、`from`、`scene`、`fbclid`、
  `gclid`、`msclkid`、`dclid`、`mc_cid`、`mc_eid`、`igshid` 等），`id/__biz/mid/sn/idx/page`
  等身份参数全部保留并按 (名, 值) 排序重编码。同一文章带不带 utm 仍同键；百家号 `?id=1`
  与 `?id=2`、不同公众号文章不再被误合并。该键只用于批内 URL 去重，跨轮仍按原始 URL 精确串。
- 深查优先级（预算有限时先查更值得的条目）：本地话术 marker 命中优先 → 来源档位更权威
  （`tier_rank` 小）→ 摘要更长 → 原发现顺序（稳定排序）。
- 深查结果与触发分列：`deep_status` 仍为 `not_triggered/budget_exhausted/deadline_exhausted/
  failed/degraded/completed`；`deep_trigger` 记进入深查的原因（`marker_triggered` /
  `heat_threshold_met`，未触发为空串），`deep_reason` 记结果原因，互不覆盖。新条目还落
  `verdict_confidence`、`has_factual_claim`（NULL=未判定/0/1）、`verdict_basis`、`marker_points`、
  `dossier_id`。
- `counts.deep` 拆分深查漏斗：`triggered/attempted/executed/completed/degraded/
  timeout_with_label/failed/not_triggered/no_claim/valid_no_claim/unreliable_no_claim/
  with_claim/risk_hits`。**`counts.verified` 保留旧键但等于 `deep.executed`：深查执行数**
  （状态 `verified`、产出核查结论标签的条目，含降级/超时带标签的结论，`timeout_with_label`
  另计）；`attempted = executed + failed`；`completed` 为无降级完成；**`with_claim` 为有效核查**
  （无降级完成且给出四档风险结论之一：高风险/疑似/存疑/低风险；`no_claim`=“无可核实陈述”另计，
  `valid_no_claim` 为其中完成无降级者）；`risk_hits` 为核查命中风险档的数量。话题
  `metrics.verified` 为深查执行、`metrics.with_claim` 为有效核查并带 `deep` 子漏斗；
  `sections.risks_limitations.deep_summary` 汇总并附中文一句。

**结构化对比、数据质量、通知与事件**

- `comparison`（schema 2）：`available/reason/prev_scan_id/this_scan_id/prev_status/this_status/
  prev_queries/this_queries/scope_changed/comparable/notes/metrics{candidates,verified,degraded}`，
  每项 `{label,this,prev,delta,direction,better,text}`。无上一轮 → `available:false,
  reason:"no_previous_scan"`；上一轮状态非 completed/partial 或话题数为 0 →
  `previous_not_comparable`；缺可比计数 → `previous_missing_counts`；上一轮 partial →
  `comparable:"previous_partial"` 并保留数值（若同时范围变化则 `scope_changed` 优先）；
  `prev_queries != this_queries` →
  `scope_changed:true`、`comparable:"scope_changed"`，数值仍给出但注明范围变化仅供趋势参考。
  降级事件 `delta<0` 为 `better:"good"`、`>0` 为 `bad`、持平 neutral（其余指标 neutral）；
  `text` 为成品中文句（如“候选新增 7（上轮 4，+3；较上轮增加 3 条）”“深查执行 1（上轮 1，持平）”
  “降级事件 2（上轮 6，较上轮减少 4 次，改善）”）。旧 `changes` 四键（含 delta）不变。
- `data_quality`：`{status: ok|degraded|insufficient, degraded_events, by_stage, affected_entries,
  warnings_count, coverage}`；无降级事件 → ok，有降级且有条目 → degraded，有降级但无条目 →
  insufficient。`by_stage` 六键 `provider/deep_degraded/deep_failed/dossier/query/scan` 由
  runner `failures` 映射：`provider`→provider、`verification+analysis_degraded`→deep_degraded、
  其他 `verification`→deep_failed，dossier/query/scan 各归其位；缺 failures 全 0。
  `affected_entries` 为 `deep_status` 属 degraded/deadline_exhausted 或 status=`verify_failed`
  的条目 id（升序）；`coverage` 给候选与深查触发、执行、完成、降级、失败、未触发。
- `notices[]`（顶层与 `sections.risks_limitations.notices`）：`{code,severity,stage,count,
  entry_ids?,message}`；`source_degraded/deep_degraded/deep_failed/dossier_error/query_degraded`
  为 warning（其中 `deep_degraded`/`deep_failed` 带受影响条目 `entry_ids`），
  `deep_coverage_gap` 与 `narrative_unavailable` 为 info
  （叙述未生成不是 warning）。`sections.risks_limitations.data_gaps` 只放纯数据缺口
  （如时间/来源缺失），`notices` 与 `deep_summary` 各自成块；顶层 `gaps` 为兼容旧客户端
  保留旧并集（含覆盖缺口、叙述原因与巡检告警）。
- `events`（确定性事件聚类，`platform/events.py` 的 `cluster_events`，`method:"rule_v1"`）：
  每事件 `{event_id, title, event_stage, time_range, entry_ids, representative_entry_id,
  sources, entry_count, source_count, risk_level, e_score, snippet, method, reasons}`；
  `event_id` 按簇内最小成员 id 升序编号 EV1、EV2…，`entry_ids` 按发现时间升序，
  `representative_entry_id` 优先 `status=="verified"` → 档位更权威 → 摘要更长 → id 小；
  `sources` 为 `{domain, tier, tier_rank, entry_id}`，`source_count` 为去重域名数；
  `risk_level` 取簇内最高档，`e_score` 取簇内最高 E。聚类条件：同一话题、同一阶段
  （pre 选前 / post 选后 / other，按标题锚点词判定，pre 优先）、同一年、日期差 ≤30 天
  （`discovered_at` 前 10 位 YYYY-MM-DD），且标题 2-gram 交集 ≥2 或 `title_similarity` ≥0.72；
  缺日期条目只按标题指纹挂靠到已有簇（不桥接两簇，因此不跨年）。
- 资料页/聚合页不进事件：URL path 含 `/subject/` 或“摘要为空/仅日期且归一化标题 ≤8 字” →
  `topic_hub`；标题归一化后等于查询词，或含“最新相关消息/最新消息/相关消息” → `aggregator`。
  这些条目仍在 facts 中并带 `page_kind`，只是不参与事件聚类。顶层 `events` 与
  `core_information.topics[].events` 同步；旧 `key_events` 在新 payload 中置空（旧 payload 兼容）；
  `counts.event_clusters = len(events)`，`counts.event_merged_entries = Σ(entry_count−1)`。
  聚类模块不可用或失败时记 error 且 `events=[]`，不拖垮报告。

**时间字段、存量与 DB v15**

- `feed_entries` v15 迁移新增：`published_at`（原文发布时间，未知留空串，绝不拿发现时间冒充；
  旧行回填为 `discovered_at`）、`first_seen_at`（本轮首次收录，旧行回填 `created_at`）、
  `last_seen_at`（最近命中，旧行回填 `created_at`）、`seen_count`（跨轮命中次数，旧行按 1）、
  `last_scan_id`（最近命中轮次，旧行 NULL=历史未知）、`deep_trigger`、`verdict_confidence`、
  `has_factual_claim`（NULL=未判定/0/1）、`verdict_basis`、`marker_points`（旧行
  `deep_trigger/verdict_confidence/verdict_basis` 为 `''`、`has_factual_claim` 为 NULL、
  `marker_points` 为 0，表示历史未知或未计分，不补造）。
  迁移随 `SCHEMA_VERSION=15` 顺序入账，回填 UPDATE 只在首次入账执行且带空值守卫，重复 migrate
  不重放、不覆盖新值。`PlatformStore.add_feed_entry/update_feed_entry` 白名单接收新列；
  `touch_feed_entry(url, seen_at, scan_id)` 只更新 `last_seen_at/seen_count/last_scan_id`；
  `latest_e_record_for_query(query_id)` 返回最近一条 e_score 非空记录的
  `{e_score, entry_id, created_at, scan_id}`（旧 `latest_e_for_query` 保留）。
- 报告时间三分：`published_at` 原文发布、`first_seen_at` 本轮首次收录、`discovered_at` 兼容保留。
  `scope_methodology.time_range` 仍为发布跨度别名；`publication_span{basis:"published_at",
  available, covered, total}` 仅在全部条目发布日期可解析且时区口径一致时给出起止，否则写
  “未提供”并进 `data_gaps`；`discovery_span{basis:"first_seen_at", available, new_this_scan}`
  单列本轮首次收录；`freshness{as_of, within_7d, within_30d, older_30d, unknown}` 按发布日期
  距报告生成日分桶（7 天内同时计入 `within_7d` 与 `within_30d`）。facts 带
  `published_at/first_seen_at/discovered_at/recency_bucket/is_new_this_scan/seen_count`，
  平台页把“发布跨度”与“本轮首次收录”分开展示，不把二者混用。

**平台页、CLI 与对话卡**

- 三端（`platform.js`、`platform/__main__.py`、`cards.js`/`assistant/tools_platform.py`）
  共用同一 payload、只做呈现：扫描状态中文映射；叙述未生成时保留“叙述总结未生成（原因）”
  但继续展示代码兜底摘要/结论/发现/建议（标“代码兜底”），不把模型不可用当整卡失败；
  来源按档位徽章/层级分布展示；发布跨度与首次收录分开；候选显示“命中 H / 新增 N / 跨轮已见 K”；
  指标口径显示话题级 E、增长状态、深查执行/完成/降级/有效核查；facts 用原文摘要（缺失明确
  写“未提供/来源未提供摘要”，绝不回退成风险理由）；事件卡展示阶段/成员/来源档位/代表条/可折叠摘要，
  不再重复渲染 `key_events`（旧 payload 才兼容）；风险标“话题级传播风险”；通知与降级提示、
  深查摘要独立成块；观点/洞察逐条标“模型/代码兜底”。旧 payload 缺新字段时回退旧渲染/旧文案，
  报告加载 token 与 `scan_id` 绑定逻辑不变。

## 移动端快捷入口（2026-11-24，PWA 添加到桌面 + 小屏适配）

目标：手机上不输网址、不找书签，点桌面图标直接进对话页；笔记本上装成独立窗口。
三块拼起来才算完整，缺一块就用不了：

1. **可安装（PWA）**：`/manifest.webmanifest`（后端按 `application/manifest+json` 送出）
   + `static/icons/`（192 / 512 / maskable 三张，另有 iOS 用的 `apple-touch-icon`；
   由 `scripts/gen_pwa_icons.py` 纯标准库生成，不新增依赖）
   + `static/sw.js`（从 `/` 提供，带 `Service-Worker-Allowed: /` 才能接管全站）。
   Service Worker **只缓存界面壳，且一律 network-first**：`/api/*` 永不进缓存——
   缓存对话与档案会给出过期结论，比打不开更糟。
2. **入口（页内按钮）**：顶栏「＋ 添加到桌面」，逻辑在 `static/install.js`。
   - 浏览器给了 `beforeinstallprompt`（Chrome/Edge，localhost 或 HTTPS）→ 点一下直接弹系统安装框；
   - 没给（iOS Safari，或手机经局域网 http 打开）→ 弹分平台手动引导：iOS 走「分享 → 添加到主屏幕」，
     Android 走「⋮ → 添加到主屏幕 / 安装应用」，桌面浏览器走地址栏安装图标或菜单「安装 MyLocalAI」；
   - 已是独立窗口（`display-mode: standalone`）或刚装好（`appinstalled`）→ 按钮自动隐藏。
3. **能连上**：服务默认只监听 `127.0.0.1`，手机根本连不上。加 `--lan` 启动
   （`my_website/start.bat --lan` 或 `./start.sh --lan`）改成 `0.0.0.0` 并在控制台打印局域网地址；
   首次运行记得放行 Windows 防火墙。默认值不变（仍只有本机能访问），要开才开。

前端视觉采用独立的 `static/ui-polish.css` 覆盖层，统一对话与监测平台的卷宗纸感证据工作台主题（米纸/暖白画布、墨蓝与深青绿操作色、朱砂风险强调、键盘焦点环与减少动态效果支持）；业务结构与交互契约不变。主题样式纳入 Service Worker 界面壳预缓存，并与 PWA 的主题色保持一致。

小屏适配（`static/mobile.css`，最后引入、只覆盖不改旧规则）：≤900px 单列后把**对话区提到左栏之前**
（否则手机首屏只看到会话列表与档案库）；≤720px 收紧顶栏与面板内边距、输入框字号统一 16px
（低于 16px 时 iOS 聚焦会自动放大整页）、表格改为横向滚动、弹层占满可用高度；≤420px 隐藏顶栏副标题；
独立窗口下补 `env(safe-area-inset-bottom)`，避免 iPhone 底部小横条压住发送按钮。

已知边界：Android 对 `http://192.168.x.x` 这类非安全上下文**不提供完整安装**，只做「添加到主屏幕」的
快捷方式；完整 PWA（离线壳、独立窗口）只在 localhost 或 HTTPS 下成立。本项目本地优先，
不为手机安装去自建自签证书。

测试：`tests/test_mobile_pwa.py`（18 例：manifest 字段与图标实存、两个根路径资源的
Content-Type 与 `Service-Worker-Allowed`、四段前端接线、`mobile.css` 的引入顺序与覆盖点、
启动脚本 `--lan`）。
