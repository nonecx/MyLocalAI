/* ============================================================
   platform.js —— 监测平台视图前端（方案 G：状态摘要条 + 筛选 chips + 卡片流 + 管理抽屉）
   独立文件：只依赖 index.html 的元素，不碰 chat.js 的契约。
   职责：
     - 通栏 Tab 切换：对话视图 ↔ 监测平台视图（默认对话；platform.js 接管）；
     - 拉取 /api/platform/{status,feed,warnings,watch,scan,scans,domains,sources,reports} 渲染：
       状态摘要条（状态点三态 + 诚实话术）、筛选后信息流（风险分级徽章 +
       领域徽章）、监控词管理（右侧抽屉，含领域下拉与行内编辑）、
       信息源管理（rss/page，全局/按词绑定，启停与单源试运行）、巡检时间线、
        巡检报告卡（代码汇总 + LLM 整理；llm_status 非 ok 时叙事四区强制隐藏）；
     - 手动巡检：POST /api/platform/scan → 轮询 status 直到 scan_in_progress
       结束 → 刷新全部（单飞：后端忙时 started=false 如实提示）；
     - 空态双引导：没有监控词 → 引导去抽屉添加；有词无信息 → 引导立即巡检；
     - 未授权引导态：外部检索默认关闭（fail-closed），抽屉里出引导卡链到设置弹层，
       不静默失败、不假装有数据；
     - 加载失败如实降级：状态/信息流/监控词/巡检记录/信息源任一路失败，都在对应
       区域渲染「数据加载失败 + 重试」错误行（.platform-load-error，纯 DOM），
       不把网络故障演成「暂无数据」——错误态与空态分开说，空态引导只在真没数据时出。
   口径：风险分级只描述传播风险、不判定真假；热度是代理/估计值（徽章随行）；
        领域只来自用户手设或后端推断链（user / inferred_*），none 与空一律不画徽章。

   【innerHTML 白名单声明】本文件登记为全站 innerHTML 例外渲染层（白名单成员；
   卡片渲染的唯一事实源在 cards.js，处理用户输入的 settings.js / profiles.js
   一律禁用 innerHTML 且有静态扫描守护）。豁免边界——只许收紧、不许扩大，
   每次改动重审一遍：
     1. 所有插值先过 escapeHtml：唯一实现取自 window.ChatCards 导出（U0 收口），
        本文件不留本地副本；
     2. 所有动态 href 一律过 safeUrl（只接受 http/https，javascript:/data: 等
        伪协议落 "#"）；外部文本截断用 clipped（超长如实缀「…（已截断）」，
        对齐 cards.js 口径）；
     3. 无外部数据插值的 UI（加载失败行/重试按钮等）一律 createElement +
        textContent 纯 DOM 构建，不走 innerHTML；
     4. 新增渲染点能用纯 DOM 就不用 innerHTML；前后端自洽守护在
        tests/test_platform_api.py（API 路径 / 元素 id / platform-* class 三向断言）。
   ============================================================ */
"use strict";

(function () {
  /* file:// 双击打开时 shell.js 已给出启动引导，这里静默退出 */
  if (location.protocol === "file:") return;

  /* escapeHtml 取 U0 收口后的唯一实现（cards.js 先于本文件加载，见 index.html
     脚本顺序）。依赖缺失时与「骨架不完整安静退出」同口径，不另留本地副本。 */
  if (!window.ChatCards || typeof window.ChatCards.escapeHtml !== "function") return;
  const escapeHtml = window.ChatCards.escapeHtml;

  const $ = (sel) => document.querySelector(sel);

  /* 后端接口清单（与 web/platform_api.py 路由表一一对应，测试做前后端自洽断言）。
     reports 是巡检报告卡的契约先行项：端点由接线阶段落库实现，未上线前本路
     fetch 收非 2xx → 落失败行 + 重试（不演成「无报告」），上线后自动恢复。 */
  const PLATFORM_API = {
    status: "/api/platform/status",
    feed: "/api/platform/feed",
    warnings: "/api/platform/warnings",
    watch: "/api/platform/watch",
    scan: "/api/platform/scan",
    scans: "/api/platform/scans",
    domains: "/api/platform/domains",
    sources: "/api/platform/sources",
    reports: "/api/platform/reports",
  };

  /* 风险档位 → 展示名与徽章色（后端 risk.LEVELS/LEVEL_LABELS 同口径；
     notice=关注 / suspect=疑似 / high=高危 / urgent=紧急；urgent 用深红 critical） */
  const RISK_LEVELS = {
    notice: { label: "关注", cls: "gray" },
    suspect: { label: "疑似", cls: "amber" },
    high: { label: "高危", cls: "red" },
    urgent: { label: "紧急", cls: "critical" },
  };

  /* 深查状态 → 徽章和详情文案（deep_status 服务端封闭值；阈值和触发逻辑不在 UI 推断）。 */
  const DEEP_STATUS = {
    not_triggered: { label: "未触发深查", cls: "gray", detail: "服务端未触发深查" },
    budget_exhausted: { label: "深查预算耗尽", cls: "amber", detail: "服务端深查预算已耗尽" },
    deadline_exhausted: { label: "深查时限耗尽", cls: "amber", detail: "服务端深查时限已耗尽" },
    failed: { label: "深查失败", cls: "red", detail: "服务端深查失败" },
    degraded: { label: "深查降级", cls: "amber", detail: "服务端深查降级完成" },
    completed: { label: "已深查", cls: "green", detail: "服务端深查完成" },
  };

  /* 巡检状态 → 中文（与 CLI _STATUS_TEXT 同口径） */
  const SCAN_STATUS = {
    completed: "完成", partial: "部分完成", cancelled: "已取消",
    skipped: "跳过", failed: "失败", running: "进行中",
  };

  /* 巡检报告 LLM 组织状态 → 中文口径（与 platform/store.py REPORT_LLM_STATUSES
     同封闭集；越界值如实显示原值，不猜一个看似正常的状态） */
  const LLM_STATUS_TEXT = {
    ok: "已生成", disabled: "已关闭", unavailable: "模型不可用",
    budget_exhausted: "预算耗尽", cancelled: "已取消",
    skipped_empty: "本轮无新发现", error: "生成异常",
  };

  const SCAN_POLL_MS = 2000;
  /* 报告阶段 deadline 默认 3600s（1 小时），扫描本身还有 scan_deadline_s（默认 3600s）；
     轮询等待上限给 125 分钟（扫描 60 分钟 + 报告 60 分钟 + 5 分钟余量），
     避免进度条在报告阶段中途被前端提前判超时停更。 */
  const SCAN_POLL_TIMEOUT_MS = 7500000;
  /* 进度阶段中文兜底：后端事件自带 label 优先；仅缺 label 时按 stage 映射。 */
  const SCAN_PROGRESS_STAGES = {
    preparing: "准备巡查",
    collecting: "采集与初筛",
    verifying: "深查",
    reporting: "正在生成巡查报告",
    finishing: "收尾",
  };
  const WARN_LIMIT = 200;                // 摘要「高风险 N 条」要如实计数，不截在 20

  let feedRiskFilter = "";                // 当前信息流筛选（"" / "high,urgent" / "suspect" / "notice"）
  let scanPollTimer = null;
  /* BUG-15：等待超时不是终态。scanPollTimedOut=true 只表示「本页不再自动等」，
     后续任何一次刷新/切换视图拿到真实状态且巡检已不在进行时，必须清掉超时文案
     （否则用户会永久看到「仍在进行」的假状态）。 */
  let scanPollTimedOut = false;

  /* BUG-18：请求代号。refreshGeneration = 当前视图/整轮刷新的代号，
     feedLoadSeq = 筛选请求序号；旧筛选、旧视图的响应一律丢弃（不写 DOM、不写缓存）。 */
  let currentView = "chat";               // 当前视图："chat" / "platform"
  let refreshGeneration = 0;
  let feedLoadSeq = 0;
  const FEED_STALE = { stale: true };     // 旧筛选/旧视图的信息流响应哨兵（≠ null 失败、≠ [] 空）
  /* BUG-22：预警请求失败 ≠ 真实 0 条。失败时置真，摘要显示「暂不可用」并给重试 */
  let warningsLoadFailed = false;
  let warningsLoadToken = 0;              // 预警请求序号（只认最新一次，旧响应丢弃）
  let reportLoadToken = 0;                // BUG-18：报告请求序号（空响应/失败只认最新一次）
  let reportTargetScanId = null;          // 当前报告卡绑定的巡检轮次（重试时保持同一轮）
  let emptyKind = "no-watch";             // 空态类型：no-watch（无监控词）/ no-entries（有词无信息）
  let watchEditId = null;                 // 监控词编辑态：null=新增态，否则为被编辑的 query_id
  let lastDomains = [];                   // 领域表（GET /domains）：徽章中文名与下拉的唯一数据源
  let lastSources = [];                   // 信息源清单（GET /sources）
  /* 上一轮加载结果：摘要话术要跨 render 函数取数（状态点/摘要/空态口径都依赖） */
  let lastStatus = null;
  let lastWarnings = [];
  let lastWatch = [];
  let lastFeed = [];
  let lastScans = [];
  let feedLoadFailed = false;             // 信息流加载失败态：失败时不渲染空态引导（那是空态的活）
  let reportLoadFailed = false;           // 报告加载失败态：失败出失败行，「无报告」才隐藏（两者分开说）

  /* 安全外链（对照 cards.js 的 safeUrl 口径）：原文链接来自外部检索内容，必须
     按不可信输入处理——只接受 http/https；javascript:/data: 等伪协议一律落 "#"
     （空值也归 "#"，与旧口径 e.url || "#" 一致）。返回值已转义，直接进 href。 */
  function safeUrl(u) {
    const s = String(u || "").trim();
    if (!s) return "#";
    return /^https?:\/\//i.test(s) ? escapeHtml(s) : "#";
  }

  /* 截断标注统一口径（对齐 cards.js）：超长被截时如实缀「…（已截断）」，
     不让用户把摘要当全文。返回已转义文本，直接进模板插值。 */
  function clipped(s, n) {
    const str = String(s || "");
    const cut = str.length > n;
    return escapeHtml(cut ? str.slice(0, n) : str) + (cut ? "…（已截断）" : "");
  }

  function fmtTime(s) {
    return String(s || "").replace("T", " ").slice(0, 19) || "—";
  }

  /* 取 HH:MM：巡检时间只存在于 /scans 记录里（status.last_scan 只带摘要不带时间），
     取不到就返回空串——摘要里不编时间 */
  function hmOf(s) {
    const t = fmtTime(s);
    return /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(t) ? t.slice(11, 16) : "";
  }

  function eScoreValid(e) {
    return e !== null && e !== undefined && e !== "" && !Number.isNaN(Number(e));
  }

  function fmtE(e) {
    return eScoreValid(e) ? `E=${Number(e).toFixed(1)}` : "E=?";
  }

  /* ---------- 视图切换 ---------- */
  function showView(which) {
    const isPlatform = which === "platform";
    $("#navChat").classList.toggle("active", !isPlatform);
    $("#navPlatform").classList.toggle("active", isPlatform);
    $("#navChat").setAttribute("aria-current", isPlatform ? "false" : "page");
    $("#navPlatform").setAttribute("aria-current", isPlatform ? "page" : "false");
    document.querySelector(".chat-layout").classList.toggle("hidden", isPlatform);
    $("#platformView").classList.toggle("hidden", !isPlatform);
    currentView = isPlatform ? "platform" : "chat";
    /* 切视图即作废旧视图的在途刷新（BUG-18）：旧响应回来时代号已变，不再写 DOM/缓存。
       切回平台必然重新 refreshAll——这也是 BUG-15「切换视图能恢复到真实后端状态」的入口。 */
    refreshGeneration += 1;
    if (isPlatform) refreshAll();
  }

  /* ---------- 数据加载（任一路失败自行降级，不拖垮其余几路） ----------
     失败返回 null（与「真没数据」的 [] 严格区分）：render* 收到 null 就渲染
     失败行 + 重试按钮，收到 [] 才渲染空态——不把网络故障演成"没有数据"。 */
  async function loadStatus() {
    try {
      const resp = await fetch(PLATFORM_API.status);
      if (!resp.ok) return null;      // null = 加载失败（renderStatus 落失败态）
      return resp.json();
    } catch (e) { return null; }
  }

  /* 信息流筛选请求（BUG-18）：请求序号 + 筛选快照双校验，只接纳「当前筛选」的
     「最新一次」响应。旧响应返回 FEED_STALE 哨兵，renderFeed 直接 no-op——
     既不覆盖当前筛选的 DOM，也不写 lastFeed 缓存。 */
  async function loadFeed() {
    const seq = ++feedLoadSeq;
    const filter = feedRiskFilter;
    const url = filter
      ? `${PLATFORM_API.feed}?risk=${encodeURIComponent(filter)}&limit=50`
      : `${PLATFORM_API.feed}?limit=50`;
    try {
      const resp = await fetch(url);
      if (seq !== feedLoadSeq || filter !== feedRiskFilter) return FEED_STALE;
      if (!resp.ok) return null;
      const data = await resp.json();
      if (seq !== feedLoadSeq || filter !== feedRiskFilter) return FEED_STALE;
      const rows = (data && data.entries) || [];
      if (!Array.isArray(rows)) return [];
      /* 新 API 同时提供分组 topics 和兼容的扁平 entries；优先用 item.query_text，
         再按 query_id 从 topics 关联，旧服务端无这些字段时仍可照常显示。 */
      const topicById = new Map();
      (Array.isArray(data && data.topics) ? data.topics : []).forEach((topic) => {
        if (topic && topic.query_id !== undefined && topic.query) {
          topicById.set(String(topic.query_id), String(topic.query));
        }
      });
      const enriched = rows.map((entry) => {
        const row = (entry && typeof entry === "object") ? entry : {};
        return {...row, query_text: row.query_text || row.query_label || row.query
          || topicById.get(String(row.query_id)) || ""};
      });
      const topics = Array.isArray(data && data.topics) ? data.topics.map((topic) => ({
        query_id: topic.query_id,
        query: String(topic.query || `未知话题（监控词 #${topic.query_id}）`),
        entries: Array.isArray(topic.entries) ? topic.entries.map((entry) => {
          const row = (entry && typeof entry === "object") ? entry : {};
          return {...row, query_text: row.query_text || topic.query || ""};
        }) : [],
      })) : [];
      return {entries: enriched, topics};
    } catch (e) {
      return (seq !== feedLoadSeq || filter !== feedRiskFilter) ? FEED_STALE : null;
    }
  }

  /* 预警加载（BUG-22）：失败返回 null（失败态），成功空响应才返回 []。
     摘要据此区分「暂不可用」与「高风险 0 条」。undefined = 旧请求迟到（代号已过期），
     renderWarnings 直接丢弃，不覆盖更新的结果。 */
  async function loadWarnings() {
    const token = ++warningsLoadToken;
    try {
      const resp = await fetch(`${PLATFORM_API.warnings}?limit=${WARN_LIMIT}`);
      if (token !== warningsLoadToken) return undefined;
      if (!resp.ok) return null;
      const data = await resp.json();
      if (token !== warningsLoadToken) return undefined;
      return (data && data.entries) || [];
    } catch (e) {
      return token !== warningsLoadToken ? undefined : null;
    }
  }

  async function loadWatch() {
    try {
      const resp = await fetch(PLATFORM_API.watch);
      if (!resp.ok) return null;
      const data = await resp.json();
      return (data && data.queries) || [];
    } catch (e) { return null; }
  }

  async function loadScans() {
    try {
      const resp = await fetch(`${PLATFORM_API.scans}?limit=10`);
      if (!resp.ok) return null;
      const data = await resp.json();
      return (data && data.scans) || [];
    } catch (e) { return null; }
  }

  async function loadSources() {
    try {
      const resp = await fetch(PLATFORM_API.sources);
      if (!resp.ok) return null;      // null = 加载失败（与"空清单"区分，如实提示）
      const data = await resp.json();
      return (data && data.sources) || [];
    } catch (e) { return null; }
  }

  /* 巡检报告：优先按当前最后一轮 scan_id 精确读取，避免手动单话题巡检后
     误把更早/随后自动全量巡检报告显示为本轮；无运行态 scan_id 时才退最近一份。
     响应形状 {scan_id,title,llm_status,
     status,as_of,counts,created_at,payload(解析后 dict)}。
     分流口径（与其他 load* 同模式，失败返回 null）：
       - 网络失败 / 非 2xx / JSON 解析失败 → null 且置 reportLoadFailed=true
         （renderReport 落失败行 + 重试）；
       - 成功但一份报告都没有 → null 且不置标志（renderReport 隐藏卡区）——
         「加载失败」与「无报告」是两回事，不把故障演成「从没巡检过」。
     BUG-18：报告响应同样只认最新一次（reportLoadToken），旧响应返回 undefined，
     renderReport 收到 undefined 直接 no-op——不拿旧报告覆盖新报告、也不污染失败标志。 */
  async function loadReport(scanId) {
    const token = ++reportLoadToken;
    try {
      const url = (scanId !== null && scanId !== undefined)
        ? `${PLATFORM_API.reports}/${encodeURIComponent(scanId)}`
        : `${PLATFORM_API.reports}?limit=1`;
      const resp = await fetch(url);
      if (token !== reportLoadToken) return undefined;
      /* 当前 scan 没有可持久报告（如保存被隐私门控关闭）是正常空态，不能回退到
         上一轮全量报告，否则会造成“本次单话题报告含其它话题”的错觉。 */
      if (scanId !== null && scanId !== undefined && resp.status === 404) {
        reportLoadFailed = false;
        return null;
      }
      if (!resp.ok) { reportLoadFailed = true; return null; }
      const data = await resp.json();
      if (token !== reportLoadToken) return undefined;
      reportLoadFailed = false;
      return (data && data.report) || (data && data.reports && data.reports[0]) || null;
    } catch (e) {
      if (token !== reportLoadToken) return undefined;
      reportLoadFailed = true;
      return null;
    }
  }

  async function loadDomains() {
    try {
      const resp = await fetch(PLATFORM_API.domains);
      if (!resp.ok) return [];
      const data = await resp.json();
      return (data && data.domains) || [];
    } catch (e) { return []; }
  }

  /* ---------- 领域（GET /api/platform/domains 是唯一数据源） ---------- */
  function domainName(id) {
    const did = String(id || "").trim();
    if (!did) return "";
    const hit = lastDomains.find((d) => d && d.id === did);
    return hit ? (hit.name || did) : did;      // 表里查不到时如实显示 id，不编中文名
  }

  /* 领域来源 → 徽章：user=实色淡底；inferred_text/inferred_history=描边+「推」角标；
     none/空/未知来源 → 不渲染（不画空徽章、不猜领域） */
  function feedDomainBadgeHtml(topicDomain, source) {
    const did = String(topicDomain || "").trim();
    if (!did) return "";
    const src = String(source || "").trim();
    if (src === "user") {
      return `<span class="platform-feed-domain-user">${escapeHtml(domainName(did))}</span>`;
    }
    if (src === "inferred_text" || src === "inferred_history") {
      return `<span class="platform-feed-domain-inferred">${escapeHtml(domainName(did))}`
        + `<em class="platform-feed-domain-infer-mark">推</em></span>`;
    }
    return "";
  }

  /* 监控词行的领域徽章：用户手设=主色淡底；只有推断缓存=虚线描边+「推」角标；都没有=不显示 */
  function watchDomainBadgeHtml(q) {
    const user = String((q || {}).domain || "").trim();
    if (user) {
      return `<span class="platform-watch-domain" title="手设领域">`
        + `${escapeHtml(domainName(user))}</span>`;
    }
    const inferred = String((q || {}).inferred_domain || "").trim();
    if (inferred) {
      return `<span class="platform-watch-domain platform-watch-domain-inferred" `
        + `title="自动推断领域">${escapeHtml(domainName(inferred))}`
        + `<em class="platform-feed-domain-infer-mark">推</em></span>`;
    }
    return "";
  }

  /* 领域数据落两处下拉：监控词领域选择（自动推断 + 12 领域）与信息源绑定多选 */
  function fillDomainSelects() {
    const watchSel = $("#platformWatchDomain");
    if (watchSel) {
      watchSel.innerHTML = '<option value="">自动推断</option>'
        + lastDomains.map((d) => `<option value="${escapeHtml(d.id)}">`
          + `${escapeHtml(d.name || d.id)}</option>`).join("");
      /* 编辑态下回填被编辑行的领域（renderWatch 之后调也要能还原） */
      const row = watchEditId === null ? null
        : lastWatch.find((q) => Number(q.id) === watchEditId);
      watchSel.value = row ? String(row.domain || "") : "";
    }
    const bindSel = $("#platformSourceBindings");
    if (bindSel) {
      bindSel.innerHTML = lastWatch.map((q) =>
        `<option value="${Number(q.id)}">${escapeHtml(q.query || "")}</option>`).join("");
    }
  }

  /* ---------- 渲染：状态摘要条 ---------- */
  function renderSummary() {
    const el = $("#platformSummary");
    if (!el || !lastStatus) return;
    const watchN = lastWatch.length;
    const warnN = lastWarnings.length;
    const last = lastStatus.last_scan || {};
    /* 状态口径优先取 status.last_scan；调度器重启后它为空、但库里有巡检记录时，
       如实退回最新一条记录，不谎称「尚未巡检」 */
    const newest = lastScans[0] || null;
    const rawStatus = last.status || (newest && newest.status) || "";
    let text;
    if (rawStatus) {
      let hm = "";
      if (newest) {
        const hit = (last.scan_id !== null && last.scan_id !== undefined)
          ? lastScans.find((s) => Number(s.id) === Number(last.scan_id))
          : null;
        hm = hmOf((hit || newest).started_at || (hit || newest).finished_at);
      }
      const statusText = SCAN_STATUS[rawStatus] || String(rawStatus);
      const timePart = hm ? ` ${hm}` : "";
      text = `监测中 · ${watchN} 个话题 · 最近巡检${timePart}（${statusText}）`;
    } else {
      text = `尚未巡检 · ${watchN} 个话题`;
    }
    /* BUG-22：只有「成功且空响应」才说 0 条；请求失败说「暂不可用」并给重试。
       失败不能演成 0 条——那会把故障说成「没有高风险」，是安全相关的误导。 */
    text += warningsLoadFailed
      ? " · 高风险 暂不可用（加载失败，可重试）"
      : ` · 高风险 ${warnN} 条`;
    if (!lastStatus.external_authorized) text += " · 外部检索未授权";
    el.textContent = text;
  }

  /* 预警失败态的重试入口：挂在状态条的按钮区（纯 DOM，无插值）。
     成功/失败都走 renderWarnings 重绘——成功即移除重试钮，失败保持可见可再点。
     只认最新一次请求：旧响应回来时代号已变则丢弃（BUG-18 同款纪律）。 */
  function renderWarningsRetry() {
    const bar = $("#platformStatusBar");
    if (!bar) return;
    const actions = bar.querySelector(".platform-statusbar-actions");
    if (!actions) return;
    const existing = actions.querySelector('.platform-load-retry[data-retry="warnings"]');
    if (!warningsLoadFailed) {
      if (existing) existing.remove();
      return;
    }
    if (existing) return;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "platform-load-retry";
    btn.setAttribute("data-retry", "warnings");
    btn.textContent = "重试预警";
    btn.addEventListener("click", retryWarnings);
    actions.appendChild(btn);
  }

  function retryWarnings() {
    const gen = refreshGeneration;
    loadWarnings().then((entries) => {
      if (gen !== refreshGeneration) return;   // 视图已切换：旧响应不写 DOM/缓存
      renderWarnings(entries);
    });
  }

  /* 状态加载失败：摘要条如实报错 + 重试按钮，不再死在骨架的初始「加载中…」。
     重试按区调对应加载函数（loadStatus）；成功后 renderStatus 会清掉失败钮。 */
  function renderStatusLoadError() {
    const bar = $("#platformStatusBar");
    if (!bar) return;
    const summary = $("#platformSummary");
    if (summary) summary.textContent = "状态获取失败";
    const dot = $("#platformStatusDot");
    if (dot) dot.classList.remove("platform-statusdot-run", "platform-statusdot-warn");
    const actions = bar.querySelector(".platform-statusbar-actions");
    if (actions && !actions.querySelector('.platform-load-retry[data-retry="status"]')) {
      const btn = document.createElement("button");   // 纯 DOM：无插值，不进 innerHTML
      btn.type = "button";
      btn.className = "platform-load-retry";
      btn.setAttribute("data-retry", "status");
      btn.textContent = "重试";
      btn.addEventListener("click", () => loadStatus().then(renderStatus));
      actions.appendChild(btn);
    }
  }

  function formatProgressElapsed(elapsedS) {
    const total = Math.max(0, Math.floor(Number(elapsedS) || 0));
    const minutes = Math.floor(total / 60);
    const seconds = total % 60;
    if (!minutes) return `已用时 ${seconds} 秒`;
    return `已用时 ${minutes} 分 ${String(seconds).padStart(2, "0")} 秒`;
  }

  /* 真实巡查进度条：只渲染后端 /status.progress（阶段/详情/百分比/已用时均来自后端，
     已用时由后端按单调钟实时算，每轮轮询刷新）。无进度或巡检非 busy 时隐藏并复位。 */
  function renderScanProgress(progress) {
    const box = $("#platformScanProgress");
    if (!box) return;
    const stage = (progress && typeof progress === "object" && typeof progress.stage === "string")
      ? progress.stage.trim() : "";
    const pctValue = (progress && typeof progress === "object") ? Number(progress.percent) : NaN;
    if (!stage || !Number.isFinite(pctValue)) {
      box.classList.add("hidden");
      box.setAttribute("aria-valuenow", "0");
      box.setAttribute("aria-valuetext", "尚未开始");
      const bar = $("#platformScanProgressBar");
      if (bar) bar.style.width = "0%";
      ["#platformScanProgressLabel", "#platformScanProgressPercent",
        "#platformScanProgressElapsed", "#platformScanProgressDetail"].forEach((sel) => {
        const el = $(sel);
        if (el) el.textContent = "";
      });
      return;
    }
    const pct = Math.max(0, Math.min(100, Math.round(pctValue)));
    const label = String(progress.label || SCAN_PROGRESS_STAGES[stage] || stage);
    const detail = String(progress.detail || "");
    box.classList.remove("hidden");
    box.setAttribute("aria-valuenow", String(pct));
    box.setAttribute("aria-valuetext", `${label} ${pct}%`);
    const labelEl = $("#platformScanProgressLabel");
    if (labelEl) labelEl.textContent = label;
    const pctEl = $("#platformScanProgressPercent");
    if (pctEl) pctEl.textContent = `${pct}%`;
    const elapsedEl = $("#platformScanProgressElapsed");
    if (elapsedEl) elapsedEl.textContent = formatProgressElapsed(progress.elapsed_s);
    const bar = $("#platformScanProgressBar");
    if (bar) bar.style.width = `${pct}%`;
    const detailEl = $("#platformScanProgressDetail");
    if (detailEl) detailEl.textContent = detail;
  }

  function renderStatus(status) {
    const bar = $("#platformStatusBar");
    if (!bar) return;
    if (!status) { renderStatusLoadError(); return; }   // null = 拉取失败（见 loadStatus）
    lastStatus = status;
    /* 成功即清掉上一次失败留下的重试钮（若有）；只清状态自己的那一个，
       别把预警失败态的重试钮一起抹掉 */
    const staleRetry = bar.querySelector(
      '.platform-statusbar-actions .platform-load-retry[data-retry="status"]');
    if (staleRetry) staleRetry.remove();
    const authorized = !!status.external_authorized;
    const running = !!status.running;
    const busy = running || !!status.scan_in_progress;

    /* 状态点三态：未授权（warn）> 调度器运行（run）> 默认灰（基色，不加类） */
    const dot = $("#platformStatusDot");
    if (dot) {
      dot.classList.toggle("platform-statusdot-warn", !authorized);
      dot.classList.toggle("platform-statusdot-run", authorized && running);
    }
    /* 巡检按钮 busy 态：调度器在跑或巡检锁占用即禁用（轮询中也走这里刷新） */
    const scanBtn = $("#platformScanBtn");
    if (scanBtn) {
      scanBtn.disabled = busy;
      scanBtn.textContent = busy ? "巡检中…" : "立即巡检";
    }
    /* BUG-15：超时提示不是终态——只要后端真实状态已不在巡检，立刻清掉超时文案
       （之后刷新/切换视图走到这里即恢复；按钮 busy 态同一条路径一起归位） */
    if (!busy) clearScanTimeoutHint();
    /* 进度条同样只认后端真实状态：完成/失败/取消后立即隐藏复位；busy 且无 progress 也隐藏。 */
    renderScanProgress(busy ? status.progress : null);
    /* 抽屉授权引导卡：授权后收起（fail-closed 的反面是不画蛇添足） */
    $("#platformDrawerAuth").classList.toggle("hidden", authorized);
    renderSummary();
  }

  /* ---------- 渲染：预警（只并入摘要计数；新骨架无独立横幅） ----------
     BUG-22：entries=null 是「请求失败」而不是「0 条」——失败态在摘要里写「暂不可用」
     并挂重试按钮；成功后（哪怕 [] 空数组）清掉失败态与重试钮。 */
  function renderWarnings(entries) {
    if (entries === undefined) return;   // 旧预警请求迟到：不覆盖更新结果
    warningsLoadFailed = entries === null;
    lastWarnings = Array.isArray(entries) ? entries : [];
    renderSummary();
    renderWarningsRetry();
  }

  /* ---------- 加载失败行（信息流/监控词/巡检记录/信息源四区共用） ----------
     纯 DOM 构建（无插值、不进 innerHTML），文案脱敏（不带原始异常细节）；
     「重试」按区调对应加载函数。样式 .platform-load-error / .platform-load-retry
     在 platform.css（引用 :root 令牌）。 */
  function renderLoadErrorRow(list, retry) {
    if (!list) return;
    const li = document.createElement("li");
    li.className = "platform-load-error";
    const text = document.createElement("span");
    text.textContent = "数据加载失败（网络或服务未就绪）";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "platform-load-retry";
    btn.textContent = "重试";
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      retry();
    });
    li.appendChild(text);
    li.appendChild(btn);
    list.replaceChildren(li);
  }

  /* ---------- 渲染：监控词（抽屉） ---------- */
  function renderWatch(queries) {
    lastWatch = Array.isArray(queries) ? queries : [];
    renderScanTopicOptions();
    renderSummary();
    const list = $("#platformWatchList");
    if (!list) return;
    if (queries === null) {
      /* 加载失败与"空清单"分开说：不把故障演成"你没有监控词"（口径同信息源区）。
         编辑行已不可见：先退编辑态，避免卡在只读输入框上等一个看不见的保存对象 */
      cancelWatchEdit();
      renderLoadErrorRow(list, () => reloadWatch());
      return;
    }
    if (!lastWatch.length) {
      list.innerHTML = '<li class="empty">暂无监控词；添加后按调度间隔自动巡检</li>';
      watchEditId = null;               // 列表空了：编辑态失去对象，回到新增态
      syncWatchEditUi();
      return;
    }
    list.innerHTML = lastWatch.map((q) => `
      <li data-qid="${Number(q.id)}" tabindex="0" role="button"
        aria-label="编辑监控词 ${escapeHtml(q.query || "")} 的领域" class="${
        Number(q.id) === watchEditId ? "platform-watch-editing" : ""}">
        <span class="platform-watch-query">${escapeHtml(q.query || "")}</span>
        ${watchDomainBadgeHtml(q)}
        ${q.note ? `<span class="platform-watch-note">${escapeHtml(q.note)}</span>` : ""}
        <button class="platform-watch-del" type="button" title="删除监控词">删除</button>
      </li>`).join("");
    list.querySelectorAll("li[data-qid]").forEach((li) => {
      const qid = Number(li.dataset.qid);
      li.querySelector(".platform-watch-del")
        .addEventListener("click", (ev) => {
          ev.stopPropagation();         // 删除不顺带进入编辑态
          deleteWatch(qid);
        });
      /* 行点击（非删除按钮）→ 编辑态：回填 input + 领域下拉，保存走 PUT watch/{id} */
      li.addEventListener("click", () => startWatchEdit(qid));
      /* 键盘同权：行聚焦后 Enter/Space 进编辑态（target 限定行本身，
         避免行内删除按钮的按键冒泡误触编辑） */
      li.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        if (ev.target !== li) return;
        ev.preventDefault();
        startWatchEdit(qid);
      });
    });
    syncWatchEditUi();
  }

  /* 巡查范围由启用中的监控话题提供；保留仍有效的选择，删除/停用后安全回退到全部。 */
  function renderScanTopicOptions() {
    const select = $("#platformScanTopic");
    if (!select) return;
    const previous = select.value;
    const enabled = lastWatch.filter((q) => q && q.enabled !== false && q.is_enabled !== false);
    select.replaceChildren(new Option("全部启用话题", ""));
    enabled.forEach((q) => {
      const option = new Option(String(q.query || "未命名话题"), String(q.id));
      select.appendChild(option);
    });
    if (previous && enabled.some((q) => String(q.id) === previous)) select.value = previous;
    else select.value = "";
    select.disabled = enabled.length === 0;
  }

  /* 编辑态三按钮显隐 + 表单回填（watchEditId=null 即新增态）。
     监控词名在编辑态置只读：本契约只改领域（PUT watch/{id} {domain}），
     不给人"改了名字却存不下去"的假象。 */
  function syncWatchEditUi() {
    const input = $("#platformWatchInput");
    const sel = $("#platformWatchDomain");
    const addBtn = $("#platformWatchAddBtn");
    const saveBtn = $("#platformWatchSaveBtn");
    const cancelBtn = $("#platformWatchCancelEditBtn");
    if (!input || !addBtn || !saveBtn || !cancelBtn) return;
    const row = watchEditId === null ? null
      : lastWatch.find((q) => Number(q.id) === watchEditId);
    addBtn.classList.toggle("hidden", watchEditId !== null);
    saveBtn.classList.toggle("hidden", watchEditId === null);
    cancelBtn.classList.toggle("hidden", watchEditId === null);
    if (watchEditId === null) {
      input.readOnly = false;
      input.title = "";
      if (sel) sel.value = "";
      return;
    }
    input.readOnly = true;
    input.title = "监控词名称不可改；这里改的是它的领域";
    if (row) input.value = row.query || "";
    if (sel) sel.value = row ? String(row.domain || "") : "";
  }

  function startWatchEdit(qid) {
    watchEditId = qid;
    const list = $("#platformWatchList");
    if (list) {
      list.querySelectorAll("li[data-qid]").forEach((li) => {
        li.classList.toggle("platform-watch-editing", Number(li.dataset.qid) === qid);
      });
    }
    const input = $("#platformWatchInput");
    if (input) input.focus();
    syncWatchEditUi();
  }

  function cancelWatchEdit() {
    watchEditId = null;
    const input = $("#platformWatchInput");
    if (input) {
      input.value = "";
      input.readOnly = false;
      input.title = "";
    }
    const list = $("#platformWatchList");
    if (list) {
      list.querySelectorAll("li[data-qid]").forEach((li) => {
        li.classList.remove("platform-watch-editing");
      });
    }
    syncWatchEditUi();
  }

  async function saveWatchEdit() {
    if (watchEditId === null) return;
    const sel = $("#platformWatchDomain");
    const domain = sel ? String(sel.value || "") : "";
    try {
      const resp = await fetch(`${PLATFORM_API.watch}/${watchEditId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ domain }),
      });
      if (resp.status === 400) {
        const data = await resp.json().catch(() => ({}));
        scanHint(`保存失败：${data.detail || resp.status}`, true);
        return;
      }
      if (!resp.ok && resp.status !== 404) {
        scanHint(`保存失败：HTTP ${resp.status}`, true);
        return;
      }
      /* 404 = 监控词已被删（多半在别处删的）：视为保存对象消失，刷新列表即可 */
      scanHint("", false);
      watchEditId = null;
      await reloadWatch();
    } catch (e) {
      scanHint(`保存失败：${(e && e.message) || e}`, true);
    }
  }

  /* ---------- 渲染：信息流 ---------- */
  const DEEP_REASON = {
    below_threshold: "未达到服务端深查触发条件",
    heat_threshold_met: "达到服务端热度触发条件",
    marker_triggered: "命中服务端初筛标记",
    completed: "深查成功（兼容/兜底原因）",
    verification_budget_exhausted: "深查预算耗尽",
    deadline_exhausted: "深查时限耗尽",
    analysis_exception: "深查分析异常",
    agent_error: "深查引擎异常或无可用结论",
    analysis_degraded: "深查结果包含降级组件",
  };

  /* 历史兼容：旧记录未存 deep_status 时沿用 status 徽章，明确标注原因未知；
     新状态只读服务端 deep_status/deep_reason，不按热度、标记或本地阈值推断。 */
  function deepStatusView(e) {
    const state = String(e.deep_status || "").trim();
    const known = DEEP_STATUS[state];
    if (known) {
      const reason = String(e.deep_reason || "").trim();
      const reasonText = reason
        ? `${DEEP_REASON[reason] || "服务端原因码"}（${escapeHtml(reason)}）`
        : "历史记录未提供原因";
      return {
        badge: `<span class="badge ${known.cls}">${escapeHtml(known.label)}</span>`,
        detail: `${known.detail}；${reasonText}`,
      };
    }
    const legacyBadge = e.status === "verified"
      ? '<span class="badge green">已深查</span>'
      : e.status === "verify_failed"
        ? '<span class="badge amber">深查失败</span>'
        : '<span class="badge gray">未深查</span>';
    const oldState = state ? `（未知状态：${escapeHtml(state)}）` : "";
    return {
      badge: legacyBadge,
      detail: `历史记录${oldState}；深查原因未知（旧数据未记录该字段）`,
    };
  }

  function feedEntryHtml(e, showTopicLabel = true) {
    const level = RISK_LEVELS[e.risk_level] || RISK_LEVELS.notice;
    const riskCls = e.risk_level === "high" ? " platform-risk-high"
      : e.risk_level === "urgent" ? " platform-risk-urgent" : "";
    const deepView = deepStatusView(e);
    const statusBadge = deepView.badge;
    const hasScore = e.risk_score !== null && e.risk_score !== undefined
      && !Number.isNaN(Number(e.risk_score));
    const verdict = e.verdict_label
      ? `${escapeHtml(e.verdict_label)}${hasScore ? `（${Number(e.risk_score)}）` : ""}`
      : "未深查";
    const eOk = eScoreValid(e.e_score);
    const reasons = Array.isArray(e.risk_reasons) ? e.risk_reasons : [];
    const hasDossier = e.dossier_id !== null && e.dossier_id !== undefined
      && e.dossier_id !== "";
    const dossierId = hasDossier ? Number(e.dossier_id) : 0;
    const queryText = String(e.query_text || e.query_label || e.query || "").trim();
    return `<li class="platform-feed-item${riskCls}" data-eid="${Number(e.id)}"
      tabindex="0" role="button" aria-expanded="false">
      <div class="platform-feed-head">
        <span class="badge ${level.cls}">${escapeHtml(level.label)}</span>
        ${showTopicLabel && queryText ? `<span class="patrol-feed-query">${escapeHtml(queryText)}</span>` : ""}
        ${feedDomainBadgeHtml(e.topic_domain, e.topic_domain_source)}
        <span class="platform-feed-title">${clipped(e.title, 60)}</span>
        ${statusBadge}
      </div>
      <div class="platform-feed-summary">${clipped(e.snippet, 120)}</div>
      <div class="platform-feed-meta">
        <span>${escapeHtml(e.domain || "")}</span>
        <span>${escapeHtml(fmtTime(e.discovered_at || e.created_at))}</span>
        <span>${fmtE(e.e_score)}${eOk ? '<span class="badge gray">代理/估计</span>' : ""}</span>
        <span>结论：${verdict}</span>
        ${hasDossier ? `<span class="platform-feed-dossier">档案 #${dossierId}</span>` : ""}
      </div>
      <div class="platform-feed-detail hidden">
        <div>深查状态：${deepView.detail}</div>
        <div class="platform-feed-reasons">传播风险理由：${
          reasons.length
            ? `<ol>${reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join("")}</ol>`
            : "—"}</div>
        <a class="platform-feed-url" href="${safeUrl(e.url)}" target="_blank"
          rel="noopener noreferrer">${clipped(e.url, 90)}</a>
        ${hasDossier ? `<p class="platform-feed-dossier">档案 #${dossierId} 已在档案库，`
          + `可到对话页档案库查看</p>` : ""}
      </div>
    </li>`;
  }

  /* 空态双引导：无监控词 → 文案「还没有监控词，添加后自动巡检」+ 按钮「去添加」；
     有词无信息 → 文案「还没有发现信息」+ 按钮「立即巡检一次」 */
  function renderFeedEmpty() {
    const box = $("#platformEmpty");
    const btn = $("#platformEmptyBtn");
    if (!box || !btn) return;
    emptyKind = lastWatch.length ? "no-entries" : "no-watch";
    const textEl = box.querySelector(".platform-empty-text");
    if (textEl) {
      textEl.textContent = emptyKind === "no-watch"
        ? "还没有监控词，添加后自动巡检" : "还没有发现信息";
    }
    btn.textContent = emptyKind === "no-watch" ? "去添加" : "立即巡检一次";
    box.classList.remove("hidden");
  }

  function renderFeed(entries) {
    /* BUG-18：旧筛选/旧视图的响应（哨兵）直接丢弃——不写 lastFeed、不动 DOM、不出空态。
       必须在任何缓存赋值之前判断，否则迟到的旧筛选仍会覆盖当前筛选。 */
    if (entries === FEED_STALE) return;
    const feedData = Array.isArray(entries) ? {entries, topics: []}
      : ((entries && typeof entries === "object") ? entries : {entries: [], topics: []});
    lastFeed = Array.isArray(feedData.entries) ? feedData.entries : [];
    const list = $("#platformFeed");
    if (!list) return;
    if (entries === null) {
      /* 加载失败要落在信息流区域（覆盖骨架的「加载中…」占位），且不出空态引导——
         「去添加/立即巡检」是空态的活，故障时引导反而误导 */
      feedLoadFailed = true;
      const box = $("#platformEmpty");
      if (box) box.classList.add("hidden");
      renderLoadErrorRow(list, () => loadFeed().then(renderFeed));
      return;
    }
    feedLoadFailed = false;
    if (!lastFeed.length) {
      list.innerHTML = '<li class="empty">暂无信息</li>';
      renderFeedEmpty();
      return;
    }
    const box = $("#platformEmpty");
    if (box) box.classList.add("hidden");
    let groups = Array.isArray(feedData.topics) ? feedData.topics.filter((group) =>
      group && Array.isArray(group.entries) && group.entries.length) : [];
    if (!groups.length) {
      const grouped = new Map();
      lastFeed.forEach((entry) => {
        const key = entry.query_id == null ? `query:${entry.query_text || "未归类"}`
          : `id:${entry.query_id}`;
        if (!grouped.has(key)) grouped.set(key, {query_id: entry.query_id,
          query: entry.query_text || "未归类", entries: []});
        grouped.get(key).entries.push(entry);
      });
      groups = [...grouped.values()];
    }
    const selectedTopic = $("#platformScanTopic")?.value || "";
    if (selectedTopic) {
      groups = groups.filter((group) => String(group.query_id) === selectedTopic);
    }
    if (!groups.length) {
      list.innerHTML = '<li class="empty">该话题暂无信息</li>';
      const emptyBox = $("#platformEmpty");
      if (emptyBox) emptyBox.classList.add("hidden");
      return;
    }
    list.innerHTML = groups.map((group) => {
      const title = String(group.query || "未归类");
      return `<li class="patrol-feed-topic-group"><details class="patrol-topic-accordion"${groups.indexOf(group) === 0 ? " open" : ""}>`
        + `<summary class="patrol-feed-topic-heading"><strong>${escapeHtml(title)}</strong>`
        + `<span>${group.entries.length} 条</span></summary>`
        + `<ul>${group.entries.map((entry) => feedEntryHtml(entry, false)).join("")}</ul>`
        + `</details></li>`;
    }).join("");
    /* 点击卡片展开/收起详情（点原文链接放行：照常开新窗口，不误切详情）；
       键盘同权：条目 tabindex=0 role=button，Enter/Space 展开/收起（Space
       拦掉默认滚动），aria-expanded 跟随，读屏器能感知展开态 */
    list.querySelectorAll("li[data-eid]").forEach((li) => {
      const toggle = () => {
        const detail = li.querySelector(".platform-feed-detail");
        if (!detail) return;
        const nowOpen = !detail.classList.toggle("hidden");
        li.setAttribute("aria-expanded", nowOpen ? "true" : "false");
      };
      li.addEventListener("click", (ev) => {
        if (ev.target.closest("a")) return;
        toggle();
      });
      li.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        if (ev.target.closest("a")) return;
        ev.preventDefault();
        toggle();
      });
    });
  }

  /* 筛选切换（BUG-18）：写入当前筛选后只认这一次请求的结果；视图切走/新刷新时代号
     已变就丢弃，旧筛选的慢响应不会覆盖当前筛选的 DOM 与缓存。 */
  function applyFeedFilter(risk) {
    feedRiskFilter = String(risk || "");
    const gen = refreshGeneration;
    loadFeed().then((entries) => {
      if (gen !== refreshGeneration || currentView !== "platform") return;
      renderFeed(entries);
    });
  }

  /* ---------- 渲染：信息源（抽屉） ---------- */
  function renderSources(sources) {
    lastSources = Array.isArray(sources) ? sources : [];
    const list = $("#platformSourceList");
    if (!list) return;
    if (sources === null) {
      /* 加载失败与"空清单"分开说：不把故障演成"你没有信息源"；重试不用再切视图 */
      renderLoadErrorRow(list, () => loadSources().then(renderSources));
      return;
    }
    if (!lastSources.length) {
      list.innerHTML = '<li class="empty">暂无自建信息源；默认用平台规则里的 RSS 源与搜索引擎</li>';
      return;
    }
    list.innerHTML = lastSources.map((s) => {
      const sid = Number(s.id);
      const kind = String(s.kind || "") === "page" ? "page" : "rss";
      const kindLabel = kind === "page" ? "网页" : "RSS";
      const binds = Array.isArray(s.query_ids) ? s.query_ids : [];
      const bindLabel = binds.length ? `绑定: ${binds.length} 个词` : "全局";
      const on = !!s.enabled;
      return `<li data-sid="${sid}" class="${on ? "" : "platform-source-off"}">
        <span class="platform-source-name">${escapeHtml(s.name || s.url || "未命名源")}</span>
        <span class="badge gray">${kindLabel}</span>
        <span class="badge gray">${bindLabel}</span>
        <span class="platform-source-url">${clipped(s.url, 120)}</span>
        <div class="platform-source-op">
          <button type="button" data-op="toggle">${on ? "停用" : "启用"}</button>
          <button type="button" data-op="test" title="对该源单独试跑一次发现">试一下</button>
          <button type="button" data-op="del" title="删除信息源">删除</button>
        </div>
      </li>`;
    }).join("");
    list.querySelectorAll("li[data-sid]").forEach((li) => {
      const sid = Number(li.dataset.sid);
      li.querySelector('[data-op="toggle"]').addEventListener("click", () => toggleSource(sid));
      li.querySelector('[data-op="test"]').addEventListener("click", () => testSource(sid));
      li.querySelector('[data-op="del"]').addEventListener("click", () => deleteSource(sid));
    });
  }

  /* 信息源区提示行：添加/启停/删除/试运行的反馈都走这里（不弹窗） */
  function sourceHint(text, isError) {
    const box = $("#platformSourceHint");
    if (!box) return;
    box.textContent = text || "";
    box.classList.toggle("platform-source-hint-error", !!isError);
  }

  async function addSource() {
    const nameEl = $("#platformSourceName");
    const urlEl = $("#platformSourceUrl");
    const kindEl = $("#platformSourceKind");
    const bindEl = $("#platformSourceBindings");
    if (!nameEl || !urlEl || !kindEl) return;
    const name = nameEl.value.trim();
    const url = urlEl.value.trim();
    if (!name || !url) {
      sourceHint("来源名称与 URL 都要填", true);
      return;
    }
    const query_ids = bindEl
      ? Array.from(bindEl.selectedOptions).map((o) => Number(o.value))
        .filter((n) => !Number.isNaN(n))
      : [];                              // 不选 = 全局源（对所有监控词生效）
    try {
      const resp = await fetch(PLATFORM_API.sources, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, url, kind: kindEl.value, note: "", query_ids }),
      });
      if (resp.status === 409) {
        sourceHint("该来源 URL 已存在（同一 URL 只收一个源）", true);
        return;
      }
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}));
        sourceHint(`添加失败：${data.detail || resp.status}`, true);
        return;
      }
      nameEl.value = "";
      urlEl.value = "";
      sourceHint("", false);
      await Promise.all([loadSources(), loadWatch()]).then(([sources, watch]) => {
        renderSources(sources);
        renderWatch(watch);              // 绑定多选选项跟着监控词清单走
      });
      fillDomainSelects();
    } catch (e) {
      sourceHint(`添加失败：${(e && e.message) || e}`, true);
    }
  }

  /* 改信息源（PUT /sources/{id}）：启停/备注/绑定都走这一个入口，返回原始 resp
     供调用方分别处理 404/4xx。当前 UI 只有启停用它（备注与绑定在添加时定）。 */
  async function updateSource(sid, payload) {
    return fetch(`${PLATFORM_API.sources}/${sid}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }

  async function toggleSource(sid) {
    const row = lastSources.find((s) => Number(s.id) === sid);
    const next = row ? !row.enabled : true;
    try {
      const resp = await updateSource(sid, { enabled: next });
      if (resp.status === 404) {
        sourceHint("信息源已不存在，列表已刷新", true);
        await loadSources().then(renderSources);
        return;
      }
      if (!resp.ok) {
        sourceHint(`操作失败：HTTP ${resp.status}`, true);
        return;
      }
      sourceHint(next ? "已启用" : "已停用（绑定保留，巡检时对该词不可见）", false);
      await loadSources().then(renderSources);
    } catch (e) {
      sourceHint(`操作失败：${(e && e.message) || e}`, true);
    }
  }

  async function deleteSource(sid) {
    try {
      const resp = await fetch(`${PLATFORM_API.sources}/${sid}`, { method: "DELETE" });
      if (!resp.ok && resp.status !== 404) {
        sourceHint(`删除失败：HTTP ${resp.status}`, true);
        return;
      }
      sourceHint("已删除", false);
      await loadSources().then(renderSources);
    } catch (e) {
      sourceHint(`删除失败：${(e && e.message) || e}`, true);
    }
  }

  async function testSource(sid) {
    const row = lastSources.find((s) => Number(s.id) === sid);
    const query = row ? String(row.name || row.note || "") : "";
    sourceHint("试运行中（同步抓取，稍候）…", false);
    try {
      const resp = await fetch(`${PLATFORM_API.sources}/${sid}/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        sourceHint(`试运行失败：${data.detail || resp.status}`, true);
        return;
      }
      const titles = Array.isArray(data.sample_titles) ? data.sample_titles : [];
      const sample = titles.length
        ? `（如：${titles.map((t) => String(t).slice(0, 24)).join("；")}）` : "";
      sourceHint(data.ok
        ? `试运行成功：${data.item_count} 条匹配${sample}`
        : `试运行未取到结果：${data.error || "未知原因"}`, !data.ok);
    } catch (e) {
      sourceHint(`试运行失败：${(e && e.message) || e}`, true);
    }
  }

  /* ---------- 渲染：巡检时间线（抽屉） ---------- */
  function renderScans(scans) {
    lastScans = Array.isArray(scans) ? scans : [];
    renderSummary();   // 摘要的「最近巡检 HH:MM」取自这里的时间戳
    const list = $("#platformScans");
    if (!list) return;
    if (scans === null) {
      /* 加载失败与"空清单"分开说：不把故障演成"从没巡检过" */
      renderLoadErrorRow(list, () => loadScans().then(renderScans));
      return;
    }
    if (!lastScans.length) {
      list.innerHTML = '<li class="empty">暂无巡检记录</li>';
      return;
    }
    list.innerHTML = lastScans.map((s) => {
      const raw = String(s.status || "");
      const text = SCAN_STATUS[raw] || raw || "—";
      const cls = raw === "failed" ? "red"
        : raw === "partial" || raw === "skipped" ? "amber" : "gray";
      return `<li>
        <span class="badge ${cls}">${escapeHtml(text)}</span>
        <span class="platform-scan-time">${escapeHtml(fmtTime(s.started_at))}</span>
        <span class="platform-scan-counters">候选 ${Number(s.candidates) || 0}`
          + ` · 深查 ${Number(s.verified) || 0} · 降级 ${Number(s.degraded) || 0}</span>
        ${s.error ? `<div class="platform-scan-error">${escapeHtml(s.error)}</div>` : ""}
      </li>`;
    }).join("");
  }

  /* ---------- 渲染：巡检报告卡 ---------- */
  /* 报告口径：巡检结束时代码汇总（计数/档位/as_of，全部由后端代码算）+ LLM
     叙事整理（话题要点/分析/风险/跟进）。本卡只陈列，不做真假判定。
     llm_status 非 ok 时叙事四区强制隐藏，只留代码兜底的标题/摘要/口径行——
     「本轮没生成叙述」不演成「生成了但内容为空」。
     「加载失败」与「无报告」分开说：无报告 → 整卡隐藏；加载失败 → 卡内出
     .platform-load-error 失败行 + 重试（renderLoadErrorRow 同款纯 DOM）。
     全部文本走 textContent 赋值，无 innerHTML 插值（见文件头白名单声明）。 */

  /* 静态骨架补全：失败行 replaceChildren 会抹掉 index.html 里的骨架，重试
     成功要先按同结构同 id 重建（纯 DOM），renderReport 再照常按 id 填充——
     不摆一张内容被抹空的卡给用户。 */
  function ensureReportSkeleton() {
    const sec = $("#platformReport");
    if (!sec) return;
    if ($("#platformReportTitle")) {
      if (!$("#platformReportSections")) {
        const sections = document.createElement("div");
        sections.id = "platformReportSections";
        sections.className = "patrol-report-sections";
        sec.appendChild(sections);
      }
      return;
    }
    const head = document.createElement("div");
    head.className = "platform-report-head";
    const badge = document.createElement("span");
    badge.className = "platform-report-badge";
    badge.textContent = "巡检报告";
    const title = document.createElement("h2");
    title.className = "platform-report-title";
    title.id = "platformReportTitle";
    head.append(badge, title);
    const summary = document.createElement("p");
    summary.className = "platform-report-summary";
    summary.id = "platformReportSummary";
    const topics = document.createElement("div");
    topics.className = "platform-report-topics";
    topics.id = "platformReportTopics";
    const analysis = document.createElement("ul");
    analysis.className = "platform-report-analysis";
    analysis.id = "platformReportAnalysis";
    const risks = document.createElement("p");
    risks.className = "platform-report-risks";
    risks.id = "platformReportRisks";
    const followups = document.createElement("ul");
    followups.className = "platform-report-followups";
    followups.id = "platformReportFollowups";
    const meta = document.createElement("div");
    meta.className = "platform-report-meta";
    meta.id = "platformReportMeta";
    const sections = document.createElement("div");
    sections.id = "platformReportSections";
    sections.className = "patrol-report-sections";
    sec.replaceChildren(head, summary, topics, analysis, risks, followups, meta, sections);
  }

  function reportSection(root, title) {
    const section = document.createElement("section");
    section.className = "patrol-report-section";
    const heading = document.createElement("h3");
    heading.textContent = title;
    section.appendChild(heading);
    root.appendChild(section);
    return section;
  }

  function reportLine(parent, label, value) {
    const p = document.createElement("p");
    const strong = document.createElement("strong");
    strong.textContent = `${label}：`;
    const missing = value === null || value === undefined || value === "";
    p.append(strong, document.createTextNode(missing ? "未提供" : String(value)));
    parent.appendChild(p);
  }

  function reportList(parent, label, items, formatter) {
    const heading = document.createElement("h4");
    heading.textContent = label;
    parent.appendChild(heading);
    const ul = document.createElement("ul");
    (Array.isArray(items) ? items : []).forEach((item) => {
      const li = document.createElement("li");
      li.textContent = formatter ? formatter(item) : String(item || "");
      if (li.textContent) ul.appendChild(li);
    });
    if (ul.childElementCount) parent.appendChild(ul);
  }

  /* ---------- 报告渲染辅助（对比/来源层级/深查/事件/来源标识） ----------
     全部纯 DOM textContent 构建；徽章复用全站 .badge 样式。 */
  const GROWTH_STATE_TEXT = {
    no_baseline: "暂无基准", flat: "持平", up: "上升", down: "下降", unknown: "未知",
  };
  const RECENCY_TEXT = {
    within_7d: "7 天内", within_30d: "30 天内", older_30d: "超过 30 天", unknown: "时效未知",
  };
  const EVENT_STAGE_TEXT = { pre: "事前", post: "事后", other: "其他" };
  const PAGE_KIND_TEXT = { aggregator: "聚合页", topic_hub: "话题页" };
  const NOTICE_SEVERITY = {
    info: { label: "提示", cls: "gray" },
    warning: { label: "警告", cls: "amber" },
    error: { label: "错误", cls: "red" },
  };
  const COMPARISON_ORDER = ["candidates", "verified", "degraded"];
  const COMPARISON_LABELS = { candidates: "候选新增", verified: "深查执行", degraded: "降级事件" };

  function makeBadge(text, cls) {
    const span = document.createElement("span");
    span.className = `badge ${cls || "gray"}`;
    span.textContent = String(text || "");
    return span;
  }

  function entryTag(id) {
    const s = String(id == null ? "" : id);
    return /^E/i.test(s) ? s : `E${s}`;
  }

  function riskBadge(level) {
    const key = String(level || "");
    const row = RISK_LEVELS[key];
    return makeBadge(row ? row.label : (key || "未提供"), row ? row.cls : "gray");
  }

  function riskLabel(level) {
    const key = String(level || "");
    return (RISK_LEVELS[key] && RISK_LEVELS[key].label) || key || "未提供";
  }

  function riskDistText(dist) {
    const d = (dist && typeof dist === "object") ? dist : {};
    const keys = Object.keys(d);
    if (!keys.length) return "未提供";
    return keys.map((k) => `${riskLabel(k)} ${d[k]}`).join("；");
  }

  function tierBadgeClass(tier, rank) {
    const r = (rank === null || rank === undefined || rank === "") ? NaN : Number(rank);
    if (!Number.isNaN(r)) {
      if (r <= 1) return "green";
      if (r === 3) return "amber";
      return "gray";
    }
    const t = String(tier || "");
    if (/官方|权威/.test(t)) return "green";
    if (/自媒体|UGC/.test(t)) return "amber";
    return "gray";
  }

  function tierBadge(tier, rank) {
    return makeBadge(String(tier || "未知来源"), tierBadgeClass(tier, rank));
  }

  /* 来源标识：新 payload 每条带 source（llm / code_fallback）；旧 payload 无 source，
     llm_status=ok 时按模型生成标注，非 ok 时不臆测。 */
  function sourceLabelOf(item, narrativeOk) {
    const it = (item && typeof item === "object") ? item : {};
    const src = String(it.source || "").trim();
    if (src === "code_fallback") return "代码兜底";
    if (src === "llm") return "模型";
    if (src) return src;
    return narrativeOk ? "模型" : "";
  }

  function fmtGrowthText(metrics) {
    const m = (metrics && typeof metrics === "object") ? metrics : {};
    const state = String(m.growth_state || "");
    let text = GROWTH_STATE_TEXT[state] || "";
    const gp = m.growth_percent;
    const numeric = !(gp === null || gp === undefined || gp === "" || gp === "未提供"
      || Number.isNaN(Number(gp)));
    if (!text) {
      if (numeric) {
        const n = Number(gp);
        text = n > 0 ? "上升" : (n < 0 ? "下降" : "持平");
      } else {
        text = state === "unknown" ? "未知" : "暂无基准";
      }
    }
    if (numeric && (text === "上升" || text === "下降" || text === "持平")) {
      const n = Number(gp);
      return `${text}（${n > 0 ? "+" : ""}${n}%）`;
    }
    return text;
  }

  /* 单项对比：新 payload 的 text 是成品中文句，直接展示；缺 text 时按
     this/prev/delta/direction/better 兜底拼；旧 payload 由 legacyComparison 反推。 */
  function fmtComparisonMetric(m, key) {
    if (!m || typeof m !== "object") return "";
    if (m.text) return String(m.text);
    const label = String(m.label || COMPARISON_LABELS[key] || key);
    const curText = (m.this === null || m.this === undefined) ? "未统计" : String(m.this);
    const prevText = (m.prev === null || m.prev === undefined) ? "上轮未提供" : `上轮 ${m.prev}`;
    const d = (m.delta === null || m.delta === undefined || m.delta === "") ? NaN : Number(m.delta);
    const better = String(m.better || "");
    let deltaText;
    if (Number.isNaN(d)) deltaText = "差值未统计";
    else if (d === 0) deltaText = "持平";
    else if (d > 0) {
      deltaText = better === "bad" ? `+${d}，变差` : (better === "good" ? `+${d}，改善` : `+${d}`);
    } else {
      const amount = `减少 ${Math.abs(d)} 次`;
      deltaText = better === "good" ? `${amount}，改善` : (better === "bad" ? `${amount}，变差` : amount);
    }
    return `${label} ${curText}（${prevText}，${deltaText}）`;
  }

  /* 轮次对比文案：优先新 comparison；旧 payload 用 changes + counts 反推上轮值，
     套用同一套中文 delta 口径（不裸展示 "降级 -4"）。返回 {text, scope}。 */
  function buildComparisonText(core, payload, counts, legacyChanges) {
    const cmp = (core.comparison && typeof core.comparison === "object") ? core.comparison
      : ((payload && payload.comparison && typeof payload.comparison === "object") ? payload.comparison : null);
    if (cmp) {
      if (cmp.available === false) {
        const reason = String(cmp.reason || "");
        const reasonText = {
          no_previous_scan: "未提供上一轮基准",
          previous_not_comparable: "上一轮基准不可比（上一轮状态非完成/部分完成）",
        }[reason] || reason || "未提供上一轮基准";
        return { text: reasonText, scope: "" };
      }
      const metrics = (cmp.metrics && typeof cmp.metrics === "object") ? cmp.metrics : {};
      const parts = [];
      COMPARISON_ORDER.forEach((key) => {
        const row = metrics[key];
        if (row && typeof row === "object") {
          const t = fmtComparisonMetric(row, key);
          if (t) parts.push(t);
        }
      });
      const prevId = (cmp.prev_scan_id === null || cmp.prev_scan_id === undefined) ? "未提供" : cmp.prev_scan_id;
      const base = parts.length ? parts.join("；") : "本轮未提供可对比的计数";
      const scopeChanged = !!cmp.scope_changed || cmp.comparable === false;
      let scope = "";
      if (scopeChanged) {
        const pq = Array.isArray(cmp.prev_queries) ? cmp.prev_queries.join("、") : "";
        const tq = Array.isArray(cmp.this_queries) ? cmp.this_queries.join("、") : "";
        scope = `范围已变化（上轮话题：${pq || "未提供"}；本轮话题：${tq || "未提供"}），数值对比仅供参考`;
      }
      return { text: `基准轮次 ${prevId}；${base}`, scope };
    }
    const changes = legacyChanges || ((core.changes && typeof core.changes === "object") ? core.changes : {});
    if (Object.keys(changes).length) {
      const num = (v) => (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) ? null : Number(v);
      const cnt = (counts && typeof counts === "object") ? counts : {};
      const legacy = {};
      [["candidates", "candidates", "candidates_delta"],
        ["verified", "verified", "verified_delta"],
        ["degraded", "degraded", "degraded_delta"]].forEach(([key, countKey, deltaKey]) => {
        const d = num(changes[deltaKey]);
        const cur = num(cnt[countKey]);
        if (d === null && cur === null) return;
        legacy[key] = {
          label: COMPARISON_LABELS[key], this: cur,
          prev: (cur !== null && d !== null) ? cur - d : null, delta: d,
          better: key === "degraded" && d !== null ? (d < 0 ? "good" : (d > 0 ? "bad" : "neutral")) : "neutral",
        };
      });
      const parts = COMPARISON_ORDER.map((key) => (legacy[key] ? fmtComparisonMetric(legacy[key], key) : "")).filter(Boolean);
      return { text: `基准轮次 ${changes.prev_scan_id ?? "未提供"}；${parts.join("；")}`, scope: "" };
    }
    return { text: "未提供上一轮基准", scope: "" };
  }

  /* s3：信息来源带 tier 徽章与层级分布（source_details / source_tier_counts）。 */
  function reportSourceDetails(parent, scope) {
    const details = Array.isArray(scope.source_details) ? scope.source_details : [];
    if (!details.length) {
      reportLine(parent, "信息来源（域名）", (scope.sources || []).join("、") || "未提供");
      return;
    }
    const p = document.createElement("p");
    const strong = document.createElement("strong");
    strong.textContent = "信息来源（域名与来源层级）：";
    p.appendChild(strong);
    details.forEach((raw, idx) => {
      const d = (raw && typeof raw === "object") ? raw : {};
      if (idx) p.appendChild(document.createTextNode("、"));
      const domain = String(d.domain || "未提供");
      p.appendChild(document.createTextNode(domain));
      p.appendChild(document.createTextNode(" "));
      p.appendChild(tierBadge(d.tier || "未知来源", d.tier_rank));
      if (d.entry_count !== undefined && d.entry_count !== null) {
        p.appendChild(document.createTextNode(`（${d.entry_count} 条）`));
      }
    });
    parent.appendChild(p);
    const tierCounts = scope.source_tier_counts;
    if (tierCounts && typeof tierCounts === "object" && Object.keys(tierCounts).length) {
      const text = Object.keys(tierCounts).map((k) => {
        const v = tierCounts[k];
        const n = (v && typeof v === "object") ? (v.count ?? v.entry_count ?? "未统计") : v;
        return `${k} ${n}`;
      }).join("；");
      reportLine(parent, "来源层级分布", text);
    }
  }

  function fmtSpan(span) {
    if (!span || typeof span !== "object") return "未提供";
    const start = span.start || "未提供";
    const end = span.end || "未提供";
    if (start === "未提供" && end === "未提供") return "未提供";
    return `${start} 至 ${end}`;
  }

  /* s3：发布跨度（published_at）与本轮首次收录（first_seen_at）分开说；
     旧 payload 无 span 时退回旧 time_range 行。 */
  function reportTimeScope(parent, scope) {
    const pub = scope.publication_span;
    const disc = scope.discovery_span;
    if (pub || disc) {
      if (pub && typeof pub === "object") {
        let pubText = pub.available === false ? "未提供" : fmtSpan(pub);
        if (pub.covered !== undefined && pub.covered !== null && pub.total !== undefined && pub.total !== null) {
          pubText += `（基于有发布时间的 ${pub.covered}/${pub.total} 条；口径 ${pub.basis || "published_at"}）`;
        } else if (pub.basis) {
          pubText += `（口径 ${pub.basis}）`;
        }
        reportLine(parent, "发布跨度", pubText);
      }
      if (disc && typeof disc === "object") {
        let discText = disc.available === false ? "未提供" : fmtSpan(disc);
        if (disc.new_this_scan !== undefined && disc.new_this_scan !== null) {
          discText += `（本轮首次收录 ${disc.new_this_scan} 条；口径 ${disc.basis || "first_seen_at"}）`;
        } else if (disc.basis) {
          discText += `（口径 ${disc.basis}）`;
        }
        reportLine(parent, "本轮首次收录", discText);
      }
    } else {
      const timeRange = scope.time_range || {};
      reportLine(parent, "时间范围", `${timeRange.start || "未提供"} 至 ${timeRange.end || "未提供"}`);
    }
    const fresh = scope.freshness;
    if (fresh && typeof fresh === "object") {
      const bits = [];
      if (fresh.as_of) bits.push(`截至 ${fmtTime(fresh.as_of)}`);
      if (fresh.within_7d !== undefined) bits.push(`7 天内 ${fresh.within_7d}`);
      if (fresh.within_30d !== undefined) bits.push(`8–30 天 ${fresh.within_30d}`);
      if (fresh.older_30d !== undefined) bits.push(`超过 30 天 ${fresh.older_30d}`);
      if (fresh.unknown !== undefined) bits.push(`未知 ${fresh.unknown}`);
      if (bits.length) reportLine(parent, "发布时效分布", bits.join("；"));
    }
  }

  function sampleScopeText(sample) {
    const s = (sample && typeof sample === "object") ? sample : {};
    const hasFunnel = s.candidate_hits !== undefined || s.new_candidates !== undefined
      || s.existing_url_hits !== undefined;
    if (hasFunnel) {
      const bits = [`命中 ${s.candidate_hits ?? "未统计"} / 新增 ${s.new_candidates ?? "未统计"}`
        + ` / 跨轮已见 ${s.existing_url_hits ?? "未统计"}`];
      if (s.verified !== undefined && s.verified !== null) bits.push(`深查执行 ${s.verified}`);
      if (s.degraded !== undefined && s.degraded !== null) bits.push(`降级 ${s.degraded}`);
      return bits.join("；");
    }
    return `候选条目 ${s.candidate_rows ?? "未统计"}；深查 ${s.verified ?? "未统计"}；`
      + `去重 ${s.deduped ?? "未统计"}；降级 ${s.degraded ?? "未统计"}`;
  }

  /* facts：原文摘要 + 来源 tier 徽章 + 风险档 + 深查状态（降级/时限耗尽/失败用不同徽章）。 */
  function reportFactList(parent, label, items) {
    const list = Array.isArray(items) ? items : [];
    if (!list.length) return;
    const heading = document.createElement("h4");
    heading.textContent = label;
    parent.appendChild(heading);
    const ul = document.createElement("ul");
    list.forEach((raw) => {
      const f = (raw && typeof raw === "object") ? raw : {};
      const li = document.createElement("li");
      const newShape = Object.prototype.hasOwnProperty.call(f, "source_tier")
        || Object.prototype.hasOwnProperty.call(f, "is_new_this_scan")
        || Object.prototype.hasOwnProperty.call(f, "deep_status");
      const idText = (f.entry_id === null || f.entry_id === undefined) ? "未落库条目" : entryTag(f.entry_id);
      const head = document.createElement("div");
      head.appendChild(document.createTextNode(`${idText}｜${String(f.title || "未提供")} `));
      if (f.risk_level || f.risk) head.appendChild(riskBadge(f.risk_level || f.risk));
      if (f.source_tier || f.tier_rank !== undefined) {
        head.appendChild(document.createTextNode(" "));
        head.appendChild(tierBadge(f.source_tier || "未知来源", f.tier_rank));
      }
      const dsRow = DEEP_STATUS[String(f.deep_status || "")];
      if (dsRow) {
        head.appendChild(document.createTextNode(" "));
        head.appendChild(makeBadge(dsRow.label, dsRow.cls));
      }
      li.appendChild(head);

      const metaParts = [];
      if (f.source_domain) metaParts.push(`来源 ${f.source_domain}`);
      if (f.published_at) metaParts.push(`发布 ${fmtTime(f.published_at)}`);
      if (f.first_seen_at) metaParts.push(`本轮首次收录 ${fmtTime(f.first_seen_at)}`);
      if (!f.published_at && !f.first_seen_at && f.discovered_at) metaParts.push(`发现 ${fmtTime(f.discovered_at)}`);
      if (f.is_new_this_scan === true) metaParts.push("本轮新增");
      if (f.seen_count !== undefined && f.seen_count !== null && Number(f.seen_count) > 1) {
        metaParts.push(`跨轮已见 ${f.seen_count} 次`);
      }
      if (f.recency_bucket) metaParts.push(RECENCY_TEXT[f.recency_bucket] || String(f.recency_bucket));
      if (f.page_kind) metaParts.push(`页面类型：${PAGE_KIND_TEXT[f.page_kind] || String(f.page_kind)}`);
      if (f.deep_status) {
        metaParts.push(`深查状态：${dsRow ? dsRow.label : String(f.deep_status)}`);
        metaParts.push(`核查结论：${f.verdict_label || "未提供"}`);
        if (f.risk_score !== undefined && f.risk_score !== null) metaParts.push(`风险分 ${f.risk_score}`);
      } else if (f.deep_check_label) {
        metaParts.push(`深查：${f.deep_check_label}`);
      }
      if (metaParts.length) {
        const meta = document.createElement("div");
        meta.className = "platform-report-note";
        meta.textContent = metaParts.join("｜");
        li.appendChild(meta);
      }
      const snip = document.createElement("div");
      snip.className = "platform-report-note";
      snip.textContent = `${newShape ? "原文摘要" : "摘要（旧口径）"}：${String(f.snippet || "").trim() || "未提供"}`;
      li.appendChild(snip);
      if (f.spread_risk_score !== undefined && f.spread_risk_score !== null) {
        const riskLine = document.createElement("div");
        riskLine.className = "platform-report-note";
        riskLine.textContent = `传播风险分：${f.spread_risk_score}`;
        li.appendChild(riskLine);
      }
      ul.appendChild(li);
    });
    if (ul.childElementCount) parent.appendChild(ul);
  }

  /* 事件卡：标题、阶段、成员 E id、来源按 tier、代表条、成员原文摘要可折叠。
     成员详情只靠 entry_ids 从 facts 关联，不在事件里重复存全文。 */
  function reportEventList(parent, events, facts, tierLookup) {
    if (!Array.isArray(events) || !events.length) return;
    const heading = document.createElement("h4");
    heading.textContent = "事件卡（按事件聚合，非事实核验）";
    parent.appendChild(heading);
    const factById = {};
    (Array.isArray(facts) ? facts : []).forEach((f) => {
      if (f && f.entry_id !== null && f.entry_id !== undefined) factById[String(f.entry_id)] = f;
    });
    const wrap = document.createElement("div");
    events.forEach((raw) => {
      const ev = (raw && typeof raw === "object") ? raw : {};
      const card = document.createElement("div");
      card.className = "platform-report-topic";
      const title = document.createElement("strong");
      title.textContent = `${ev.event_id ? `【${ev.event_id}】` : ""}${String(ev.title || "未提供")}`;
      card.appendChild(title);

      const meta = document.createElement("div");
      meta.className = "platform-report-note";
      const countBits = [];
      if (ev.entry_count !== undefined && ev.entry_count !== null) countBits.push(`${ev.entry_count} 条`);
      if (ev.source_count !== undefined && ev.source_count !== null) countBits.push(`${ev.source_count} 个来源`);
      meta.appendChild(document.createTextNode(`阶段：${EVENT_STAGE_TEXT[String(ev.event_stage || "")] || String(ev.event_stage || "未提供")}｜时间：${fmtSpan(ev.time_range)}｜`));
      if (ev.risk_level) meta.appendChild(riskBadge(ev.risk_level));
      const eVal = ev.e_score;
      if (eVal !== undefined && eVal !== null && eVal !== "" && !Number.isNaN(Number(eVal))) {
        meta.appendChild(document.createTextNode(` E=${Number(eVal).toFixed(1)}`));
      }
      if (countBits.length) meta.appendChild(document.createTextNode(`｜${countBits.join(" / ")}`));
      if (ev.representative_entry_id !== null && ev.representative_entry_id !== undefined) {
        meta.appendChild(document.createTextNode(`｜代表条 ${entryTag(ev.representative_entry_id)}`));
      }
      card.appendChild(meta);

      const ids = Array.isArray(ev.entry_ids) ? ev.entry_ids : [];
      const memberLine = document.createElement("div");
      memberLine.className = "platform-report-note";
      memberLine.textContent = `成员：${ids.length ? ids.map(entryTag).join("、") : "未提供"}`;
      card.appendChild(memberLine);

      const srcLine = document.createElement("div");
      srcLine.className = "platform-report-note";
      srcLine.appendChild(document.createTextNode("来源："));
      const srcs = Array.isArray(ev.sources) ? ev.sources : [];
      if (srcs.length) {
        srcs.forEach((s, idx) => {
          if (idx) srcLine.appendChild(document.createTextNode("、"));
          if (s && typeof s === "object") {
            const domain = String(s.domain || s.source_domain || s.name || "来源未提供");
            srcLine.appendChild(document.createTextNode(`${domain} `));
            const info = (s.tier || s.source_tier)
              ? { tier: s.tier || s.source_tier, rank: s.tier_rank }
              : (tierLookup[domain] || {});
            if (info.tier) srcLine.appendChild(tierBadge(info.tier, info.rank));
            if (s.entry_id !== undefined && s.entry_id !== null) {
              srcLine.appendChild(document.createTextNode(`（${entryTag(s.entry_id)}）`));
            }
          } else {
            const domain = String(s || "来源未提供");
            srcLine.appendChild(document.createTextNode(`${domain} `));
            const info = tierLookup[domain] || {};
            if (info.tier) srcLine.appendChild(tierBadge(info.tier, info.tier_rank));
          }
        });
      } else {
        srcLine.appendChild(document.createTextNode("未提供"));
      }
      card.appendChild(srcLine);

      const repSnippet = document.createElement("div");
      repSnippet.className = "platform-report-note";
      repSnippet.textContent = `代表条原文摘要：${String(ev.snippet || "").trim() || "未提供"}`;
      card.appendChild(repSnippet);

      const members = ids.map((id) => ({ id, fact: factById[String(id)] })).filter((m) => m.fact);
      if (members.length) {
        const details = document.createElement("details");
        details.className = "patrol-report-topic-accordion";
        const sum = document.createElement("summary");
        sum.textContent = `成员条目与原文摘要（${members.length} 条，点击展开）`;
        details.appendChild(sum);
        members.forEach((m) => {
          const row = document.createElement("div");
          row.className = "platform-report-note";
          const f = m.fact;
          const tierText = f.source_tier ? `｜${f.source_tier}` : "";
          row.textContent = `${entryTag(m.id)}｜${f.title || "未提供"}｜${f.source_domain || "来源未提供"}${tierText}｜${String(f.snippet || "").trim() || "原文摘要未提供"}`;
          details.appendChild(row);
        });
        card.appendChild(details);
      }
      if (ev.method) {
        const methodLine = document.createElement("div");
        methodLine.className = "platform-report-note";
        methodLine.textContent = `聚类方法：${ev.method}`;
        card.appendChild(methodLine);
      }
      wrap.appendChild(card);
    });
    parent.appendChild(wrap);
  }

  function buildTierLookup(scope, topic) {
    const lookup = {};
    (Array.isArray(scope.source_details) ? scope.source_details : []).forEach((d) => {
      if (d && d.domain) lookup[String(d.domain)] = { tier: d.tier, tier_rank: d.tier_rank };
    });
    (Array.isArray(topic && topic.facts) ? topic.facts : []).forEach((f) => {
      if (f && f.source_domain && f.source_tier && !lookup[String(f.source_domain)]) {
        lookup[String(f.source_domain)] = { tier: f.source_tier, tier_rank: f.tier_rank };
      }
    });
    return lookup;
  }

  /* 观点/洞察条目：逐条标「模型」或「代码兜底」来源，不再按 llm_status 整块隐藏。 */
  function reportSourceItems(parent, label, items, narrativeOk) {
    const list = Array.isArray(items) ? items : [];
    if (!list.length) return;
    const heading = document.createElement("h4");
    heading.textContent = label;
    parent.appendChild(heading);
    const ul = document.createElement("ul");
    list.forEach((raw) => {
      const item = (raw && typeof raw === "object") ? raw : { text: String(raw || "") };
      const text = String(item.text || item.note || item.point || "").trim();
      const ids = Array.isArray(item.entry_ids) ? item.entry_ids : [];
      if (!text && !ids.length) return;
      const li = document.createElement("li");
      const srcText = sourceLabelOf(item, narrativeOk);
      if (srcText) {
        li.appendChild(makeBadge(srcText, srcText === "代码兜底" ? "amber" : "gray"));
        li.appendChild(document.createTextNode(" "));
      }
      li.appendChild(document.createTextNode(text));
      if (ids.length) {
        const suffix = document.createElement("span");
        suffix.className = "platform-report-note";
        suffix.textContent = `（条目 ${ids.map(entryTag).join("、")}）`;
        li.appendChild(suffix);
      }
      ul.appendChild(li);
    });
    if (ul.childElementCount) parent.appendChild(ul);
  }

  /* s6：notices 独立块；severity 徽章 + 成品 message + 可选的阶段/计数/条目。 */
  function reportNoticeList(parent, label, items) {
    const list = Array.isArray(items) ? items : [];
    if (!list.length) return;
    const heading = document.createElement("h4");
    heading.textContent = label;
    parent.appendChild(heading);
    const ul = document.createElement("ul");
    list.forEach((raw) => {
      const n = (raw && typeof raw === "object") ? raw : {};
      const li = document.createElement("li");
      const sevKey = String(n.severity || "info");
      const sev = NOTICE_SEVERITY[sevKey] || { label: sevKey, cls: "gray" };
      li.appendChild(makeBadge(sev.label, sev.cls));
      li.appendChild(document.createTextNode(` ${String(n.message || n.code || "未提供")}`));
      const meta = [];
      if (n.stage) meta.push(`阶段 ${n.stage}`);
      if (Array.isArray(n.entry_ids) && n.entry_ids.length) {
        meta.push(`条目 ${n.entry_ids.map(entryTag).join("、")}`);
      }
      if (meta.length) {
        const span = document.createElement("span");
        span.className = "platform-report-note";
        span.textContent = `（${meta.join("；")}）`;
        li.appendChild(span);
      }
      ul.appendChild(li);
    });
    if (ul.childElementCount) parent.appendChild(ul);
  }

  /* s6：deep_summary（W2 形状 = counts.deep 镜像 + text + coverage）。 */
  function renderDeepSummary(parent, limits, counts) {
    const ds = limits.deep_summary;
    const deep = (counts && counts.deep && typeof counts.deep === "object") ? counts.deep : null;
    if (!ds && !deep) return;
    if (typeof ds === "string") {
      reportLine(parent, "深查摘要", ds);
      return;
    }
    if (Array.isArray(ds)) {
      reportList(parent, "深查摘要", ds, (x) => (typeof x === "string" ? x : String((x && (x.text || x.message)) || "")));
      return;
    }
    const obj = (ds && typeof ds === "object") ? ds : {};
    const text = String(obj.text || obj.summary || "").trim();
    const d = deep || obj;
    if (text) reportLine(parent, "深查执行摘要", text);
    const cov = (obj.coverage && typeof obj.coverage === "object") ? obj.coverage : null;
    const bits = [];
    if (cov) {
      [["candidates", "候选"], ["deep_triggered", "触发"], ["deep_executed", "执行"],
        ["deep_completed", "完成"], ["deep_degraded", "降级"], ["deep_failed", "失败"],
        ["not_triggered", "未触发"]].forEach(([k, label]) => {
        if (cov[k] !== undefined && cov[k] !== null) bits.push(`${label} ${cov[k]}`);
      });
    } else if (d && typeof d === "object") {
      [["triggered", "触发"], ["executed", "执行"], ["completed", "完成"], ["degraded", "降级"],
        ["failed", "失败"], ["with_claim", "有效核查"], ["not_triggered", "未触发"]].forEach(([k, label]) => {
        if (d[k] !== undefined && d[k] !== null) bits.push(`${label} ${d[k]}`);
      });
    }
    if (bits.length) reportLine(parent, "深查覆盖", bits.join("；"));
    if (!text && d && typeof d === "object") {
      const detail = [];
      [["triggered", "触发"], ["attempted", "尝试"], ["executed", "执行"], ["completed", "完成"],
        ["degraded", "降级"], ["timeout_with_label", "超时带标签"], ["failed", "失败"],
        ["with_claim", "有效核查"], ["not_triggered", "未触发"]].forEach(([k, label]) => {
        if (d[k] !== undefined && d[k] !== null) detail.push(`${label} ${d[k]}`);
      });
      if (detail.length) reportLine(parent, "深查摘要", detail.join("；"));
    }
  }

  function renderReportSections(payload, llmStatus, statusText) {
    const root = $("#platformReportSections");
    if (!root) return false;
    const sections = payload.sections;
    if (!sections || typeof sections !== "object") return false;
    root.replaceChildren();
    const basic = sections.basic_info || {};
    const exec = sections.executive_summary || {};
    const scope = sections.scope_methodology || {};
    const core = sections.core_information || {};
    const insight = sections.insights || {};
    const limits = sections.risks_limitations || {};
    const counts = (payload.counts && typeof payload.counts === "object") ? payload.counts : {};
    const narrative = (payload.narrative && typeof payload.narrative === "object") ? payload.narrative : {};
    const narrativeOk = llmStatus === "ok";
    const narrativeReason = String(narrative.reason_text || narrative.reason_code || "").trim() || statusText;
    const narrativeSource = String(exec.narrative_source || payload.narrative_source || "").trim();

    const s1 = reportSection(root, "1. 标题与基本信息");
    reportLine(s1, "标题", basic.title || payload.title);
    reportLine(s1, "轮次", basic.scan_id);
    reportLine(s1, "生成时间", basic.as_of || payload.as_of);
    const rawScanStatus = String(basic.scan_status || payload.scan_status || "").trim();
    reportLine(s1, "巡检状态", SCAN_STATUS[rawScanStatus] || rawScanStatus || "未提供");
    reportLine(s1, "话题", (basic.topics || []).join("、") || "未提供");

    const s2 = reportSection(root, "2. 执行摘要：核心结论、关键发现与主要建议");
    const conclusions = Array.isArray(exec.core_conclusions) ? exec.core_conclusions : [];
    const findings = Array.isArray(exec.key_findings) ? exec.key_findings : [];
    const recommendations = exec.main_recommendations || payload.followups;
    const summaryValue = exec.summary || payload.summary;
    reportLine(s2, "核心结论（总体）", summaryValue);
    if (llmStatus !== "ok") {
      const hasFallbackContent = !!String(summaryValue || "").trim() || conclusions.length > 0
        || findings.length > 0 || (Array.isArray(recommendations) && recommendations.length > 0);
      reportLine(s2, "叙述状态", `叙述总结未生成（${narrativeReason}）`
        + (hasFallbackContent ? "；以下摘要、结论、发现与建议为代码兜底摘要" : ""));
    } else if (narrativeSource === "code_fallback") {
      reportLine(s2, "摘要来源", "代码兜底摘要");
    } else if (narrativeSource === "llm") {
      reportLine(s2, "摘要来源", "模型");
    }
    /* 无论 llm 是否 ok：只要后端给出（LLM 或代码兜底）结论/发现/建议就渲染。 */
    [...new Set([...conclusions, ...findings].map((x) => String((x && x.query) || "")))].forEach((query) => {
      const block = document.createElement("details");
      block.className = "patrol-report-topic-accordion";
      if (s2.querySelectorAll(".patrol-report-topic-accordion").length === 0) block.open = true;
      const h = document.createElement("summary"); h.textContent = query || "未命名话题";
      block.appendChild(h);
      [["关键结论", conclusions], ["关键发现", findings]].forEach(([label, rows]) => {
        rows.filter((x) => String((x && x.query) || "") === query).forEach((raw) => {
          const x = (raw && typeof raw === "object") ? raw : { text: String(raw || "") };
          const p = document.createElement("p");
          const ids = Array.isArray(x.entry_ids) && x.entry_ids.length
            ? `（条目 ${x.entry_ids.map(entryTag).join("、")}）` : "";
          const src = String(x.source || "").trim();
          const srcTag = src ? `〔${sourceLabelOf(x, narrativeOk)}〕` : "";
          p.textContent = `${label}${srcTag}：${x.text || ""}${ids}`;
          block.appendChild(p);
        });
      });
      s2.appendChild(block);
    });
    reportList(s2, "主要建议", recommendations);

    const s3 = reportSection(root, "3. 数据来源与范围口径");
    reportSourceDetails(s3, scope);
    reportTimeScope(s3, scope);
    reportLine(s3, "业务范围", (scope.business_scope || []).join("、") || "未提供");
    const sample = scope.sample_scope || {};
    reportLine(s3, "样本范围", sampleScopeText(sample));
    const defs = scope.indicator_definitions || {};
    Object.keys(defs).forEach((key) => reportLine(s3, `指标 ${key}`, defs[key]));
    reportLine(s3, "统计口径", scope.statistics_scope);

    const s4 = reportSection(root, "4. 核心信息总结：事实与观点分开");
    reportLine(s4, "事实说明", core.fact_opinion_note);
    const changes = core.changes && typeof core.changes === "object" ? core.changes : {};
    const comparisonInfo = buildComparisonText(core, payload, counts, changes);
    reportLine(s4, "与上一轮主要变化", comparisonInfo.text);
    if (comparisonInfo.scope) reportLine(s4, "对比范围", comparisonInfo.scope);
    (Array.isArray(core.topics) ? core.topics : []).forEach((topic) => {
      if (!topic || typeof topic !== "object") return;
      const block = document.createElement("details");
      block.className = "patrol-report-topic-accordion";
      if (s4.querySelectorAll(".patrol-report-topic-accordion").length === 0) block.open = true;
      const h = document.createElement("summary"); h.textContent = topic.query || "未命名话题";
      block.appendChild(h);
      const metrics = topic.metrics && typeof topic.metrics === "object" ? topic.metrics : {};
      const risk = riskLabel(metrics.max_risk_level);
      const eText = eScoreValid(metrics.e) ? Number(metrics.e).toFixed(1) : (metrics.e ?? "未提供");
      const growthText = fmtGrowthText(metrics);
      const hasNewMetrics = metrics.e_scope === "topic" || metrics.hits !== undefined
        || metrics.existing_url_hits !== undefined || metrics.growth_state !== undefined;
      const funnelText = hasNewMetrics
        ? `命中 ${metrics.hits ?? "未统计"} / 新增 ${metrics.candidates ?? "未统计"} / 跨轮已见 ${metrics.existing_url_hits ?? "未统计"}`
        : `候选 ${metrics.candidates ?? "未统计"} 条`;
      const deepObj = (metrics.deep && typeof metrics.deep === "object") ? metrics.deep
        : ((counts.deep && typeof counts.deep === "object") ? counts.deep : null);
      const deepText = deepObj
        ? `深查执行 ${deepObj.executed ?? "未统计"} / 完成 ${deepObj.completed ?? "未统计"} / 降级 ${deepObj.degraded ?? "未统计"} / 有效核查 ${deepObj.with_claim ?? "未统计"}`
        : `深查 ${metrics.verified ?? "未统计"} 条（旧口径：完成深查数）`;
      reportLine(block, "核心数据",
        `E=${eText}（话题级）；环比=${growthText}；${funnelText}；${deepText}；`
        + `最高话题级传播风险 ${risk}；风险分布 ${riskDistText(metrics.risk_distribution)}`);
      reportFactList(block, "来源记录（非独立核验）", topic.facts);
      const tierLookup = buildTierLookup(scope, topic);
      const hasEventsField = Array.isArray(topic.events);
      if (hasEventsField) {
        /* 新 payload：只渲染事件卡；key_events 仅旧 payload 兼容。 */
        reportEventList(block, topic.events, topic.facts, tierLookup);
      } else {
        reportList(block, "重点事件/条目（按风险与 E 排序，非事件聚类）", topic.key_events,
          (event) => {
            const e = event || {};
            return `${e.entry_id == null ? "未落库条目" : entryTag(e.entry_id)}｜${e.title || "未提供"}`
              + `｜来源 ${e.source_domain || "未提供"}｜风险 ${e.risk_level || "未提供"}`
              + `｜E=${e.e_score ?? "未提供"}｜${e.snippet || "未提供"}`
              + `｜深查：${e.deep_check_label || "未提供"}`;
          });
      }
      reportSourceItems(block, "观点/解释", topic.opinions, narrativeOk);
      if (!(Array.isArray(topic.opinions) && topic.opinions.length) && !narrativeOk) {
        reportLine(block, "观点/解释", `本轮未生成叙述性内容（${narrativeReason}）`);
      }
      s4.appendChild(block);
    });
    /* 顶层 events 是镜像：只有在没有任何话题带话题级 events 字段时才兜底渲染，
       不与 topics[].events 重复展示。 */
    const topicEventsPresent = (Array.isArray(core.topics) ? core.topics : [])
      .some((t) => t && Array.isArray(t.events));
    if (!topicEventsPresent && Array.isArray(core.events) && core.events.length) {
      const allFacts = [];
      (Array.isArray(core.topics) ? core.topics : []).forEach((t) => {
        if (t && Array.isArray(t.facts)) allFacts.push(...t.facts);
      });
      reportEventList(s4, core.events, allFacts, buildTierLookup(scope, {}));
    }

    const s5 = reportSection(root, "5. 分析洞察");
    (Array.isArray(insight.topics) ? insight.topics : []).forEach((topic) => {
      const tp = (topic && typeof topic === "object") ? topic : {};
      const block = document.createElement("details");
      block.className = "patrol-report-topic-accordion";
      if (s5.querySelectorAll(".patrol-report-topic-accordion").length === 0) block.open = true;
      const h = document.createElement("summary"); h.textContent = tp.query || "未命名话题";
      block.appendChild(h);
      let shownAny = false;
      [["趋势", "trends"], ["对比", "comparisons"], ["原因", "causes"],
        ["影响", "impacts"], ["问题", "problems"], ["机会", "opportunities"]]
        .forEach(([label, key]) => {
          const rows = Array.isArray(tp[key]) ? tp[key] : [];
          if (rows.length) shownAny = true;
          reportSourceItems(block, label, rows, narrativeOk);
        });
      const insightKeys = ["trends", "comparisons", "causes", "impacts", "problems", "opportunities"];
      const hasInsight = shownAny
        || insightKeys.some((key) => Array.isArray(tp[key]) && tp[key].length);
      if (!hasInsight) {
        if (narrativeOk) {
          /* llm_status=ok 只代表模型调用成功；六类洞察全空是“没有给出有依据的条目”，
             不是模型不可用，也不冒充已生成分析。 */
          reportLine(block, "说明", "本轮模型调用成功，但该话题六类洞察均未给出有依据的条目（不代表模型不可用）；可参考核心信息总结与风险局限。");
        } else {
          reportLine(block, "分析状态", `本轮未生成叙述性内容（${narrativeReason}）`);
        }
      }
      s5.appendChild(block);
    });

    const s6 = reportSection(root, "6. 风险与局限");
    reportLine(s6, "风险分布（话题级传播风险）", riskDistText(limits.risk_distribution || counts.risk || {}));
    reportNoticeList(s6, "通知与降级提示", limits.notices);
    renderDeepSummary(s6, limits, counts);
    reportList(s6, "数据缺口", Array.isArray(limits.data_gaps) ? limits.data_gaps : payload.gaps);
    reportLine(s6, "样本偏差", limits.sample_bias);
    reportList(s6, "口径限制", limits.scope_limitations);
    reportLine(s6, "不确定性", limits.uncertainty);
    reportList(s6, "后续跟踪事项", limits.followups || payload.followups);
    return true;
  }

  /* 报告加载失败：在 #platformReport 位置出失败行（renderLoadErrorRow 同款，
     纯 DOM 无插值），重试回调与筛选切信息流同模式。失败行会替换卡内内容，
     重试成功由 renderReport → ensureReportSkeleton 补回骨架再重填。 */
  function renderReportLoadError() {
    const sec = $("#platformReport");
    if (!sec) return;
    renderLoadErrorRow(sec, () => loadReport(reportTargetScanId).then(renderReport));
    sec.classList.remove("hidden");
  }

  function renderReport(report) {
    /* undefined = 旧视图/旧刷新的迟到响应（loadReport 代号已过期）：直接丢弃，
       不覆盖最新报告，也不改动失败标志（BUG-18） */
    if (report === undefined) return;
    const sec = $("#platformReport");
    if (!sec) return;
    if (report === null) {
      /* null = 加载失败或真没报告：靠 reportLoadFailed 分流（loadReport 置位） */
      if (reportLoadFailed) renderReportLoadError();
      else sec.classList.add("hidden");
      return;
    }
    reportLoadFailed = false;
    ensureReportSkeleton();           // 失败行抹过骨架的话先补回（重试成功路径）
    sec.classList.remove("hidden");
    const payload = (report.payload && typeof report.payload === "object")
      ? report.payload : {};
    const narrative = (payload.narrative && typeof payload.narrative === "object") ? payload.narrative : {};
    const llmStatus = String(report.llm_status || narrative.status || "");
    const narrativeOk = llmStatus === "ok";
    const statusText = LLM_STATUS_TEXT[llmStatus] || llmStatus || "状态未知";
    const narrativeReason = String(narrative.reason_text || narrative.reason_code || "").trim() || statusText;
    const hasSections = renderReportSections(payload, llmStatus, statusText);

    /* 标题 / 摘要：代码兜底字段，llm_status 非 ok 也照显 */
    const titleEl = $("#platformReportTitle");
    if (titleEl) titleEl.textContent = String(report.title || "").trim() || "巡检报告";
    const summaryEl = $("#platformReportSummary");
    const summaryText = String(payload.summary || "").trim();
    if (summaryEl) {
      summaryEl.textContent = summaryText;
      summaryEl.classList.toggle("hidden", hasSections || !summaryText);
    }
    /* 旧的平铺字段保留兼容；若有六模块 sections，则以话题分组的新结构为主，
       隐藏旧平铺渲染，避免把不同话题的分析重新混在一起。 */
    ["#platformReportTopics", "#platformReportAnalysis", "#platformReportRisks",
      "#platformReportFollowups"].forEach((selector) => {
      const el = $(selector);
      if (el) el.classList.toggle("hidden", hasSections);
    });

    /* 话题要点：每个监控词一条 LLM 整理note；旧 flat payload 兼容：
       只要 payload 里仍有内容就展示（新 payload 走六模块 sections，本区隐藏）。 */
    const topicsBox = $("#platformReportTopics");
    if (topicsBox) {
      const notes = Array.isArray(payload.topic_notes) ? payload.topic_notes : [];
      topicsBox.replaceChildren();
      notes.forEach((item) => {
        const it = (item && typeof item === "object") ? item : {};
        const row = document.createElement("div");
        row.className = "platform-report-topic";
        const query = document.createElement("strong");
        query.textContent = String(it.query || "");
        row.appendChild(query);
        const note = String(it.note || "").trim();
        if (note) {
          const noteEl = document.createElement("span");
          noteEl.className = "platform-report-note";
          noteEl.textContent = note;
          row.appendChild(noteEl);
        }
        topicsBox.appendChild(row);
      });
      topicsBox.classList.toggle("hidden", hasSections || !notes.length);
    }

    /* 分析：每条 = 观点文本 + 「条目 {entry_ids}」纯文本后缀（ids 以、连接；
        entry_ids 为空则不显示后缀；point 与 ids 都空的条目不渲染） */
    const analysisBox = $("#platformReportAnalysis");
    if (analysisBox) {
      const items = Array.isArray(payload.analysis) ? payload.analysis : [];
      analysisBox.replaceChildren();
      items.forEach((item) => {
        const it = (item && typeof item === "object") ? item : {};
        const ids = Array.isArray(it.entry_ids) ? it.entry_ids : [];
        const point = String(it.point || "").trim();
        if (!point && !ids.length) return;   // 空条目不摆空 bullet
        const li = document.createElement("li");
        li.textContent = point;
        if (ids.length) {
          const suffix = document.createElement("span");
          suffix.textContent = `条目 ${ids.map(String).join("、")}`;
          li.appendChild(suffix);
        }
        analysisBox.appendChild(li);
      });
      analysisBox.classList.toggle("hidden", hasSections || !items.length);
    }

    /* 风险：LLM 整理的传播风险叙述（数组按；连接成段）；空 → 隐藏 */
    const risksEl = $("#platformReportRisks");
    if (risksEl) {
      const raw = payload.risks;
      const risksText = Array.isArray(raw)
        ? raw.map((r) => String(r || "").trim()).filter(Boolean).join("；")
        : String(raw || "").trim();
      risksEl.textContent = risksText;
      risksEl.classList.toggle("hidden", hasSections || !risksText);
    }

    /* 跟进建议：逐条 li；空 → 隐藏 */
    const followupsBox = $("#platformReportFollowups");
    if (followupsBox) {
      const items = Array.isArray(payload.followups) ? payload.followups : [];
      followupsBox.replaceChildren();
      let shown = 0;
      items.forEach((item) => {
        const text = typeof item === "string" ? item.trim()
          : String((item && (item.text || item.note || item.point)) || "").trim();
        if (!text) return;
        const li = document.createElement("li");
        li.textContent = text;
        followupsBox.appendChild(li);
        shown += 1;
      });
      followupsBox.classList.toggle("hidden", hasSections || !shown);
    }

    /* 口径行：代码汇总计数 + 证据截至 + 叙述报告状态（计数由后端代码算，
       前端只陈列，不重算不判定） */
    const metaBox = $("#platformReportMeta");
    if (metaBox) {
      const counts = (report.counts && typeof report.counts === "object")
        ? report.counts
        : ((payload.counts && typeof payload.counts === "object") ? payload.counts : {});
      const riskCounts = (counts.risk && typeof counts.risk === "object") ? counts.risk : {};
      const n = (v) => Number(v) || 0;
      const highUrgent = n(riskCounts.high) + n(riskCounts.urgent);
      const countsLine = document.createElement("p");
      const hasFunnel = counts.candidate_hits !== undefined || counts.new_candidates !== undefined
        || counts.existing_url_hits !== undefined;
      const deep = (counts.deep && typeof counts.deep === "object") ? counts.deep : null;
      let countsText = `${n(counts.queries)} 个话题 · `;
      if (hasFunnel) {
        countsText += `命中 ${n(counts.candidate_hits)} / 新增 ${n(counts.new_candidates)}`
          + ` / 跨轮已见 ${n(counts.existing_url_hits)}`;
      } else {
        countsText += `${n(counts.candidates)} 条发现`;
      }
      if (deep) {
        countsText += ` · 深查执行 ${n(deep.executed)} / 完成 ${n(deep.completed)}`
          + ` / 降级 ${n(deep.degraded)} / 有效核查 ${n(deep.with_claim)}`;
      } else {
        countsText += ` · 深查 ${n(counts.verified)}`;
      }
      countsText += ` · 高危+紧急 ${highUrgent} 条`;
      countsLine.textContent = countsText;
      const asOfLine = document.createElement("p");
      /* as_of 口径：store 行没有顶层 as_of（payload 里才有），created_at 是
         落库时刻——三级回退，取不到就如实说缺失，不摆空时间 */
      const asOf = report.as_of || payload.as_of || report.created_at || "";
      asOfLine.textContent = asOf ? `证据截至 ${fmtTime(asOf)}` : "证据截至时间缺失";
      const note = document.createElement("p");
      note.className = "platform-report-note";
      note.textContent = narrativeOk
        ? `叙述总结：${statusText}`
        : `叙述总结未生成（${narrativeReason}）；计数与来源事实为代码汇总，摘要、结论、发现与建议为代码兜底`;
      metaBox.replaceChildren(countsLine, asOfLine, note);
      metaBox.classList.remove("hidden");
    }
  }

  /* ---------- 动作 ---------- */
  /* 监控词清单重取 + 重画 + 绑定多选同步（新增/删除/保存领域后都走这里） */
  async function reloadWatch() {
    const watch = await loadWatch();
    renderWatch(watch);
    fillDomainSelects();
  }

  async function refreshAll() {
    /* BUG-18：每次整轮刷新领一个代号。并行响应回来时若代号已变（又刷新了一次 /
       切走了视图），整轮丢弃——旧响应不得写 DOM 与缓存。 */
    const gen = ++refreshGeneration;
    try {
      /* 领域表先取：徽章中文名与领域下拉都吃它；失败只退成"显示原始 id + 只有自动推断项" */
      /* 状态先取以便报告绑定到同一 scan_id；其余数据并行，随后按 scan_id 精确取报告。
         单路失败自行降级成对应区域的失败行（render* 收 null 落错误态），不再演成空数据 */
      const [domains, status, warnings, watch, feed, scans, sources] = await Promise.all(
        [loadDomains(), loadStatus(), loadWarnings(), loadWatch(), loadFeed(), loadScans(),
         loadSources()]);
      const scanId = status && status.last_scan && status.last_scan.scan_id;
      reportTargetScanId = scanId ?? null;
      const report = await loadReport(scanId);
      if (gen !== refreshGeneration || currentView !== "platform") return;
      lastDomains = domains;
      renderStatus(status);
      renderWarnings(warnings);
      renderWatch(watch);
      renderFeed(feed);
      renderScans(scans);
      renderSources(sources);
      renderReport(report);
      fillDomainSelects();     // 绑定多选选项来自刚拿到的监控词清单
      /* 刷新页面/切回平台时若后端巡检仍在进行：恢复进度轮询，直到真实结束。
         超时（scanPollTimedOut）后不自动重启，避免无限轮询。 */
      if (status && status.scan_in_progress && !scanPollTimer && !scanPollTimedOut) {
        pollScanDone();
      }
    } catch (e) { /* 平台数据加载失败不弹窗；切走再切回本视图再试 */
    }
  }

  async function addWatch() {
    const input = $("#platformWatchInput");
    if (!input) return;
    const query = input.value.trim();
    if (!query) return;
    try {
      const resp = await fetch(PLATFORM_API.watch, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query }),
      });
      if (resp.status === 409) {
        scanHint("该监控词已存在", false);
        return;
      }
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}));
        scanHint(`添加失败：${data.detail || resp.status}`, true);
        return;
      }
      input.value = "";
      scanHint("", false);
      await reloadWatch();
      /* 刚补上第一个监控词会改变空态口径（无词 → 有词无信息）：空态跟着重画；
         信息流正处失败态时不出空态引导（故障与空数据分开说） */
      if (!lastFeed.length && !feedLoadFailed) renderFeedEmpty();
    } catch (e) {
      scanHint(`添加失败：${(e && e.message) || e}`, true);
    }
  }

  async function deleteWatch(qid) {
    if (watchEditId === qid) cancelWatchEdit();   // 删的正是编辑行：先退编辑态
    try {
      const resp = await fetch(`${PLATFORM_API.watch}/${qid}`, { method: "DELETE" });
      if (!resp.ok && resp.status !== 404) {
        scanHint(`删除失败：HTTP ${resp.status}`, true);
        return;
      }
      scanHint("", false);
      /* 404 视为已删；删除会级联清掉该词下的信息流条目，信息流一起刷新，不摆陈旧数据 */
      await Promise.all([reloadWatch(), loadFeed()]).then(([, feed]) => {
        renderFeed(feed);
      });
    } catch (e) {
      scanHint(`删除失败：${(e && e.message) || e}`, true);
    }
  }

  function scanHint(text, isError) {
    const box = $("#platformScanHint");
    if (!box) return;
    if (!text) {
      box.classList.add("hidden");
      box.classList.remove("platform-scan-hint-error");
      box.textContent = "";
      return;
    }
    box.textContent = text;
    box.classList.remove("hidden");
    box.classList.toggle("platform-scan-hint-error", !!isError);
  }

  /* BUG-15：清掉「等待超时」文案。只在后端真实状态已不在巡检时调用（renderStatus），
     或在重新触发巡检时调用——超时不是终态，不能永久挂在提示行上。 */
  function clearScanTimeoutHint() {
    if (!scanPollTimedOut) return;
    scanPollTimedOut = false;
    scanHint("", false);
  }

  async function triggerScan() {
    const unlimitedDeepVerify = !!$("#platformUnlimitedDeepVerify")?.checked;
    let resp;
    const selectedTopic = $("#platformScanTopic")?.value || "";
    const scanOptions = { method: "POST" };
    const payload = { unlimited_deep_verify: unlimitedDeepVerify };
    if (selectedTopic) payload.query_id = Number(selectedTopic);
    if (selectedTopic || unlimitedDeepVerify) {
      scanOptions.headers = { "Content-Type": "application/json" };
      scanOptions.body = (selectedTopic && !unlimitedDeepVerify)
        ? JSON.stringify({ query_id: Number(selectedTopic) })
        : JSON.stringify(payload);
    }
    try {
      resp = await fetch(PLATFORM_API.scan, scanOptions);
    } catch (e) {
      scanHint(`触发失败：${(e && e.message) || e}`, true);
      return;
    }
    if (!resp.ok) {
      scanHint(`触发失败：HTTP ${resp.status}`, true);
      return;
    }
    const data = await resp.json().catch(() => ({}));
    if (!data.started) {
      scanHint("已有巡检在进行中（单飞，不叠加）", false);
      return;
    }
    /* 新的巡检开始：上一轮的「等待超时」不再是当前事实，先清掉再显示本轮提示 */
    scanPollTimedOut = false;
    const selectedLabel = selectedTopic
      ? $("#platformScanTopic")?.selectedOptions?.[0]?.textContent : "";
    scanHint(selectedLabel ? `已启动单话题巡检：${selectedLabel}…` : "全量巡检已启动…", false);
    const scanBtn = $("#platformScanBtn");
    if (scanBtn) {                       // 立即进入 busy 态，避免慢接口前的重复触发
      scanBtn.disabled = true;
      scanBtn.textContent = "巡检中…";
    }
    /* 后端 trigger_async 已在起线程前发布 preparing 0% 占位；先显示初始态，下一次轮询接真值。 */
    renderScanProgress({ stage: "preparing", label: SCAN_PROGRESS_STAGES.preparing,
      detail: "已启动巡检，正在读取后端进度…", percent: 0, elapsed_s: 0 });
    pollScanDone();
  }

  function pollScanDone() {
    if (scanPollTimer) clearTimeout(scanPollTimer);
    /* 哨兵：已进入轮询（等待首个 tick 或下一次定时器），防止 refreshAll 再次启动并行轮询。 */
    scanPollTimer = -1;
    const startedAt = Date.now();
    const tick = async () => {
      let status = null;
      try {
        status = await loadStatus();
      } catch (e) { /* 轮询失败：下次继续 */ }
      /* 轮询中也刷新状态（按钮 busy 态/摘要）；切走了就不再写隐藏视图的 DOM，
         完成判据仍照常推进（收尾的 refreshAll 会因代号/视图变化被丢弃） */
      if (status && currentView === "platform") renderStatus(status);
      const done = status && !status.scan_in_progress;
      const timedOut = Date.now() - startedAt > SCAN_POLL_TIMEOUT_MS;
      if (done || timedOut) {
        scanPollTimer = null;
        if (timedOut && !done) {
          /* BUG-15：超时只结束「本页自动等待」，不是终态——保留提示等后续刷新/
             切换视图拿到真实状态后由 renderStatus → clearScanTimeoutHint 清掉 */
          scanPollTimedOut = true;
          scanHint("巡检仍在进行（已超过等待上限）；稍后刷新或切换视图会同步真实状态", false);
        } else {
          scanHint("巡检结束", false);
        }
        /* 完成（或超时）都拉一轮全量：状态 / 扫描记录 / 报告 一起对齐后端，
           按钮 busy 态由 renderStatus 按真实状态复位 */
        await refreshAll();
        return;
      }
      scanPollTimer = setTimeout(tick, SCAN_POLL_MS);
    };
    tick();
  }

  /* ---------- 管理抽屉 ---------- */
  /* 抽屉内可聚焦元素（可见且未禁用）：开抽屉的 focus 落点与 Tab 循环共用；
     offsetParent 过滤掉 .hidden 区块（如授权后收起的引导卡）里的死焦点 */
  function drawerFocusables() {
    const drawer = $("#platformDrawer");
    if (!drawer) return [];
    return Array.from(drawer.querySelectorAll(
      "button, input, select, textarea, a[href], [tabindex]"))
      .filter((el) => !el.disabled && el.offsetParent !== null
        && el.getAttribute("tabindex") !== "-1");
  }

  function openDrawer() {
    const drawer = $("#platformDrawer");
    if (!drawer) return;
    drawer.classList.remove("hidden");
    $("#platformDrawerMask").classList.remove("hidden");
    const closeBtn = $("#platformDrawerClose");
    if (closeBtn) closeBtn.focus();       // 焦点进抽屉，键盘/读屏用户不被留在背景页
  }

  function closeDrawer() {
    const drawer = $("#platformDrawer");
    if (!drawer || drawer.classList.contains("hidden")) return;   // 已关：不重复动作、不抢焦点
    drawer.classList.add("hidden");
    $("#platformDrawerMask").classList.add("hidden");
    const manage = $("#platformManageBtn");
    if (manage) manage.focus();           // 焦点还给「管理」按钮（打开它的入口）
  }

  function toggleDrawer() {
    const drawer = $("#platformDrawer");
    if (drawer.classList.contains("hidden")) openDrawer();
    else closeDrawer();
  }

  /* ---------- 绑定 ---------- */
  function bind() {
    const tabs = $("#mainTabs");
    if (!tabs) return;   // 骨架不完整（导航缺失）时安静退出，不抛错
    $("#navChat").addEventListener("click", () => showView("chat"));
    $("#navPlatform").addEventListener("click", () => showView("platform"));
    $("#platformScanBtn").addEventListener("click", triggerScan);
    $("#platformScanTopic").addEventListener("change", () => renderFeed(lastFeed));
    $("#platformManageBtn").addEventListener("click", toggleDrawer);
    $("#platformWatchAddBtn").addEventListener("click", addWatch);
    $("#platformWatchInput").addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter") return;
      /* 编辑态（输入框只读、只改领域）Enter=保存；新增态 Enter=添加 */
      if (watchEditId !== null) saveWatchEdit();
      else addWatch();
    });
    /* 监控词编辑态：保存 / 取消（保存走 PUT watch/{id} {domain}） */
    $("#platformWatchSaveBtn").addEventListener("click", saveWatchEdit);
    $("#platformWatchCancelEditBtn").addEventListener("click", cancelWatchEdit);
    /* 信息源：添加 / 试一下都在表单里回车即可触发 */
    $("#platformSourceAddBtn").addEventListener("click", addSource);
    $("#platformSourceName").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") addSource();
    });
    $("#platformSourceUrl").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") addSource();
    });
    $("#platformAuthSettingsBtn").addEventListener("click", () => {
      /* 设置弹层由 shell.js/settings.js 管理；点它的入口按钮即可打开 */
      const btn = document.getElementById("settingsBtn");
      if (btn) btn.click();
    });
    $("#platformDrawerMask").addEventListener("click", closeDrawer);
    $("#platformDrawerClose").addEventListener("click", closeDrawer);
    $("#platformEmptyBtn").addEventListener("click", () => {
      /* 按当前空态类型动作：无监控词 → 开抽屉并聚焦输入框；否则触发一次巡检 */
      if (emptyKind === "no-watch") {
        openDrawer();
        const input = $("#platformWatchInput");
        if (input) input.focus();
      } else {
        triggerScan();
      }
    });
    /* 筛选 chips：行内委托（属性选择器对空 data-risk 同样命中）；
       aria-pressed 与 active 类同步切（读屏器靠它感知当前档位） */
    const filterRow = $("#platformFilterRow");
    if (filterRow) {
      filterRow.addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-risk]");
        if (!btn || !filterRow.contains(btn)) return;
        filterRow.querySelectorAll("button[data-risk]")
          .forEach((b) => {
            b.classList.remove("active");
            b.setAttribute("aria-pressed", "false");
          });
        btn.classList.add("active");
        btn.setAttribute("aria-pressed", "true");
        applyFeedFilter(btn.dataset.risk || "");
      });
    }
    /* 焦点陷阱：抽屉开着时 Tab/Shift+Tab 在抽屉内循环，不漏到背景页 */
    document.addEventListener("keydown", (ev) => {
      if (ev.key !== "Tab") return;
      const drawer = $("#platformDrawer");
      if (!drawer || drawer.classList.contains("hidden")) return;
      const items = drawerFocusables();
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      const inside = drawer.contains(active);
      if (ev.shiftKey) {
        if (!inside || active === first) { ev.preventDefault(); last.focus(); }
      } else if (!inside || active === last) {
        ev.preventDefault(); first.focus();
      }
    });
    /* Esc 关抽屉（仅开着时） */
    document.addEventListener("keydown", (ev) => {
      if (ev.key !== "Escape") return;
      const drawer = $("#platformDrawer");
      if (drawer && !drawer.classList.contains("hidden")) closeDrawer();
    });
    showView("chat");   // 初始默认对话视图（HTML 已是该态，这里归一化 active/aria-current）
  }

  bind();
})();
