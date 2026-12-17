/* ============================================================
   chat.js —— 对话页前端（M2 起步，单页化后接管原「工具模式 / 参谋」入口）
   独立文件：只依赖 index.html 的元素与 cards.js 的 window.ChatCards。
   职责：
     - fetch POST /api/chat + ReadableStream 手工解析 SSE 帧
       （EventSource 不支持 POST，必须手工拆帧）；
     - AbortController 取消：abort 即断开连接，后端据此走协作取消链；
     - 渲染 §5.3 全部事件：meta/status/tool_start/scan/progress/card/
       narrative/tool_end/done/error（集合 ⊆ events.py EVENT_NAMES，测试锁定）；
     - 会话列表加载/切换/新建（左侧栏）+ 档案库视图（列表 → 详情六章节区块
       + Markdown 导出）+ 被动提醒一行呈现（不制造新压力）；
     - 结构化只读入口：左栏「我的画像」三按钮、composer 上方快捷 chips 与
       「算热度」小面板——都走 POST /api/chat 的可选 action 字段，不新开 Tab；
     - 档案工作区（v6）：监听 profiles.js 派发的 mylocalai:profile-changed
       重载左栏，并转发给 batch.js 的「材料批次」面板（role=analyst 才显示）
       与 monitor.js 的「领域监测」面板（role=monitor 才显示）。
   ============================================================ */
"use strict";

(function () {
  /* file:// 双击打开时 shell.js 已给出启动引导，这里静默退出 */
  if (location.protocol === "file:") return;

  const $ = (sel) => document.querySelector(sel);

  /* 后端接口清单（与 web/app.py 路由表一一对应，测试做前后端自洽断言） */
  const CHAT_API = {
    chat: "/api/chat",
    sessions: "/api/sessions",
    sessionMessages: "/api/sessions/{sid}/messages",
    sessionReminders: "/api/sessions/{sid}/reminders",
    sessionTitle: "/api/sessions/{sid}/title",
    dossiers: "/api/dossiers",
    dossierDetail: "/api/dossiers/{id}",
    dossierExport: "/api/dossiers/{id}/export",
  };

  /* SSE 事件名封闭枚举的客户端子集（来源 mylocalai.assistant.events.EVENT_NAMES，
     只监听不新增；新增事件名必须先改协议，再改这里） */
  const SSE_EVENTS = ["meta", "status", "tool_start", "scan", "progress",
                      "card", "narrative", "tool_end", "done", "error"];

  const MAX_MESSAGE_LENGTH = 8000;   // 与后端 /api/chat 校验一致

  /* 档案工作区切换事件（v6 多 Profile 分家）：profiles.js 切换/改名成功后派发，
     这里重载左栏并清空当前会话视图——会话与档案都归属各自的工作区，切换后
     当前打开的那个会话可能已不属于激活档案（继续往它发消息会 404），
     所以如实换边：清空消息流、丢掉 currentSessionId、重载两个列表。
     事件名与 profiles.js 的 window.ProfilesPanel.CHANGED_EVENT 一致。 */
  const PROFILE_CHANGED_EVENT = "mylocalai:profile-changed";
  /* 档案列表首载完成（轻量）：profiles.js 的 fetch 晚于本文件的首屏渲染，
     "当前档案"行在 DOMContentLoaded 时必然拿不到数据（会空着）。收到这条只重画
     那一行，不碰会话视图。事件名与 profiles.js 的 READY_EVENT 一致。 */
  const PROFILES_READY_EVENT = "mylocalai:profiles-ready";

  let currentSessionId = null;   // 当前会话；null = 下一条消息自动新建
  let activeController = null;   // 本轮请求的取消句柄
  let currentTurnEl = null;      // 本轮助手回复的容器（事件往里追加）
  let sessionGeneration = 0;     // 会话切换代次：丢弃同档案内旧会话的迟到消息/提醒
  /* 档案工作区代次（BUG-17）：每次切换/改名/换角色自增。旧的会话/提醒/列表/
     详情请求在 await 之后比对代次，代次变了就丢弃迟到响应——不把 A 区的数据
     写进 B 区的视图，也不让旧轮次的中止/失败在新档案里弹提示。 */
  let profileGeneration = 0;

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function apiPath(tpl, id) {
    return String(tpl).replace(/\{sid\}|\{id\}/g, encodeURIComponent(String(id)));
  }

  /* ---------- 错误与提示 ---------- */
  function chatError(msg) {
    const box = $("#chatError");
    box.textContent = msg;
    box.classList.remove("hidden");
  }

  function chatClearError() {
    $("#chatError").classList.add("hidden");
  }

  function scrollBottom() {
    const box = $("#chatMessages");
    box.scrollTop = box.scrollHeight;
  }

  function updateWelcome() {
    const box = $("#chatMessages");
    const welcome = box.querySelector(".chat-welcome");
    if (welcome) welcome.classList.toggle("hidden", box.querySelectorAll(".msg").length > 0);
  }

  function clearConversation() {
    $("#chatMessages").querySelectorAll(".msg").forEach((n) => n.remove());
    $("#chatMessages").querySelectorAll(".chat-reminder").forEach((n) => n.remove());
    currentTurnEl = null;
    updateWelcome();
    chatClearError();
  }

  /* ---------- 消息容器 ---------- */
  function appendUserMessage(text) {
    const wrap = document.createElement("div");
    wrap.className = "msg msg-user";
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = text;
    wrap.appendChild(bubble);
    $("#chatMessages").appendChild(wrap);
    updateWelcome();
    scrollBottom();
  }

  function turnEl() {
    if (!currentTurnEl || !document.body.contains(currentTurnEl)) {
      const wrap = document.createElement("div");
      wrap.className = "msg msg-assistant";
      wrap.innerHTML = `
        <div class="bubble chat-turn">
          <div class="chat-status"></div>
          <div class="chat-scan hidden"></div>
          <div class="chat-progress hidden"></div>
          <div class="chat-card-slot"></div>
          <div class="chat-narrative"></div>
          <div class="chat-notes"></div>
        </div>`;
      $("#chatMessages").appendChild(wrap);
      currentTurnEl = wrap.querySelector(".chat-turn");
      updateWelcome();
    }
    return currentTurnEl;
  }

  function partEl(cls) {
    return turnEl().querySelector(cls);
  }

  function appendNote(html, cls) {
    const p = document.createElement("div");
    p.className = "chat-note" + (cls ? " " + cls : "");
    p.innerHTML = html;
    partEl(".chat-notes").appendChild(p);
    scrollBottom();
  }

  /* ---------- SSE 事件处理器（键集合 = SSE_EVENTS，测试锁定 ⊆ EVENT_NAMES） ---------- */
  const SSE_HANDLERS = {
    meta: onMeta,
    status: onStatus,
    tool_start: onToolStart,
    scan: onScan,
    progress: onProgress,
    card: onCard,
    narrative: onNarrative,
    tool_end: onToolEnd,
    done: onDone,
    error: onError,
  };

  function onMeta(d) {
    /* 自动新建的会话 id 在这里绑定；此后本轮与后续消息都落到该会话 */
    if (d && Number.isFinite(Number(d.session_id)) && Number(d.session_id) > 0) {
      currentSessionId = Number(d.session_id);
      loadSessions();
    }
  }

  function onStatus(d) {
    partEl(".chat-status").textContent = `正在判断如何处理…（${(d && d.stage) || "routing"}）`;
  }

  function onToolStart(d) {
    d = d || {};
    const est = Number(d.est_s);
    const estTxt = Number.isFinite(est) && est > 0 ? `预估 ${Math.round(est)}s` : "预估耗时未知";
    const tool = String(d.tool || "");
    const label = /verify|recheck|search/.test(tool) ? "取证" : (tool || "处理");
    partEl(".chat-status").textContent = `🛰️ 已开始${label}…${estTxt}`;
    scrollBottom();
  }

  function onScan(d) {
    const markers = Array.isArray(d && d.markers) ? d.markers : [];
    const box = partEl(".chat-scan");
    box.innerHTML = `
      <div class="chat-scan-title">本地初扫（零成本，结果以下方联网核查为准）</div>
      <div class="chat-chips">${markers.length
        ? markers.map((m) => `<span class="kw">${escapeHtml(String(m))}</span>`).join("")
        : '<span class="kw">未命中已知话术特征</span>'}</div>`;
    box.classList.remove("hidden");
    scrollBottom();
  }

  function onProgress(d) {
    d = d || {};
    const done = Math.max(0, Number(d.done) || 0);
    const total = Math.max(1, Number(d.total) || 0);
    const box = partEl(".chat-progress");
    box.innerHTML = `
      <div class="chat-progress-row">
        <span>${escapeHtml(String(d.component || "组件"))} ${done}/${total}</span>
        <div class="chat-progress-bar"><i style="width: ${Math.min(100, Math.round(done / total * 100))}%"></i></div>
      </div>`;
    box.classList.remove("hidden");
    scrollBottom();
  }

  function onCard(d) {
    /* New answer contract takes precedence over legacy risk cards. */
    if (d && typeof d === "object" && d.claim_answer) {
      partEl(".chat-card-slot").innerHTML = window.ChatCards.renderClaimAnswer(d.claim_answer);
      scrollBottom();
      return;
    }
    /* 卡片永远在叙述前（协议保证）；载荷可能是卡片本体或 {card: {...}} 包装 */
    const card = (d && typeof d === "object" && d.card && typeof d.card === "object") ? d.card : d;
    partEl(".chat-card-slot").innerHTML = window.ChatCards.renderCard(card);
    scrollBottom();
  }

  function onNarrative(d) {
    /* 逐句追加；用 textNode 防注入，不解析 HTML */
    partEl(".chat-narrative").appendChild(document.createTextNode(String((d && d.delta) || "")));
    scrollBottom();
  }

  function onToolEnd(d) {
    d = d || {};
    const bits = [`✔ ${escapeHtml(String(d.tool || "工具"))} 完成 · ${Number(d.duration_s) || 0}s`];
    if (d.degraded) bits.push('<span class="badge amber">降级</span>');
    if (d.dossier_id) bits.push(`档案 #${escapeHtml(String(d.dossier_id))}`);
    appendNote(bits.join(" "));
  }

  function onDone(d) {
    const cost = (d && d.cost) || {};
    appendNote(`<span class="badge gray">本轮成本：API 调用 ${Number(cost.requests) || 0} 次 · ${Number(cost.tokens) || 0} tokens</span>`, "chat-cost");
    const status = partEl(".chat-status");
    if (status.textContent.startsWith("正在判断") || status.textContent.startsWith("🛰️")) {
      status.textContent = "";
    }
  }

  function onError(d) {
    const msg = (d && d.message) ? String(d.message) : "发生未知错误";
    const retry = d && d.recoverable ? "（可重试）" : "";
    chatError(`出错了${retry}：${msg}`);
    appendNote(`<span class="badge red">错误${retry}</span> ${escapeHtml(msg)}`, "chat-note-error");
  }

  /* ---------- SSE 读流（N8：共用实现收口到 cards.js） ----------
     POST /api/chat 的响应由 cards.js 导出的 readSseStream(resp, handlers) 统一
     拆帧与分发（帧解析/跨 chunk 缓冲/CRLF/异常终止都在那一份实现里）；本文件
     只保留 SSE_HANDLERS 映射（事件名 → onXxx）作为 dispatcher，不再维护第二份
     parseFrame / 读流代码。 */

  /* ---------- 发送 / 取消 ---------- */
  function setSending(sending) {
    $("#chatSendBtn").disabled = sending;
    $("#chatSendBtn").textContent = sending ? "回答中…" : "发送";
    $("#chatCancelBtn").classList.toggle("hidden", !sending);
  }

  /* 我的画像三块的默认话术（与左栏按钮一一对应；kind 是后端封闭枚举） */
  const INSIGHTS_MESSAGES = {
    patterns: "查看我的画像：话术模式库（只读聚合，零 LLM）",
    sources: "查看我的画像：信源画像（只读聚合，零 LLM）",
    weekly: "查看我的画像：本周简报（只读聚合，零 LLM）",
  };

  /* 结构化 action → 人类可读 message。
     message 在 /api/chat 上仍然必填（同一条 8000 字校验路径），所以只读工具入口
     也要自己写一句说明；这句话同时会进会话史，用户回看时能看懂这一轮在做什么。 */
  function describeAction(action) {
    if (!action || typeof action !== "object") return "";
    const args = (action.args && typeof action.args === "object") ? action.args : {};
    if (action.name === "insights") {
      return INSIGHTS_MESSAGES[String(args.kind || "")] || "查看我的画像（只读聚合，零 LLM）";
    }
    if (action.name === "compute_heat") {
      /* 原样保留用户填的数字（不加千分位），让这句话和 args 能一一对上 */
      return `计算关注度：x=${args.x}, y=${args.y}, z=${args.z}`;
    }
    return `执行只读工具：${String(action.name || "")}`;
  }

  /* 发一轮对话。action 可选（{name, args} 结构化只读工具）；
     有 action 时 message 由 describeAction 生成、不消费输入框内容，
     但事件流 / 取消 / 错误处理与普通消息走完全同一条路径（SSE 处理器一个不改）。 */
  async function sendMessage(action) {
    if (activeController) return;   // 一轮未结束时不叠加请求
    const input = $("#chatInput");
    const text = action ? describeAction(action) : input.value.trim();
    if (!text) { chatError("请先输入要核查的消息。"); return; }
    if (text.length > MAX_MESSAGE_LENGTH) {
      chatError(`消息过长（最多 ${MAX_MESSAGE_LENGTH} 字）。`);
      return;
    }
    chatClearError();
    appendUserMessage(text);
    if (!action) { input.value = ""; updateCharCount(); }
    currentTurnEl = null;   // 新起一轮容器
    turnEl();

    const body = { message: text };
    if (currentSessionId) body.session_id = currentSessionId;
    /* 有 action 时走后端结构化通道：跳过路由大模型，直接执行该只读工具 */
    if (action) body.action = action;

    /* 代次快照：切换档案后本轮的中止/失败/收尾都不许写进新视图（BUG-17） */
    const gen = profileGeneration;
    const controller = new AbortController();
    activeController = controller;
    setSending(true);
    try {
      const resp = await fetch(CHAT_API.chat, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      if (!resp.ok) {
        let detail = `HTTP ${resp.status}`;
        try {
          const j = await resp.json();
          if (j && j.detail) detail = j.detail;
        } catch (e) { /* 非 JSON 错误体 */ }
        throw new Error(detail);
      }
      /* N8：流解析只剩 cards.js 这一份实现；本文件传 SSE_HANDLERS 做分发 */
      if (!window.ChatCards || typeof window.ChatCards.readSseStream !== "function") {
        throw new Error("SSE 读流组件未就绪（cards.js 未加载或版本过旧）");
      }
      await window.ChatCards.readSseStream(resp, SSE_HANDLERS);
    } catch (err) {
      if (gen !== profileGeneration) {
        /* 切走档案后旧轮次的中止/失败：不在新档案里弹提示、不建新回合容器 */
      } else if (err && err.name === "AbortError") {
        /* abort 已断开连接：后端检测到断开即置 cancelled，协作取消 */
        appendNote("已停止本轮回答（后端已收到取消信号）。");
      } else {
        chatError(`发送失败：${(err && err.message) || err}。请确认服务已启动。`);
      }
    } finally {
      setSending(false);
      if (activeController === controller) activeController = null;
      currentTurnEl = null;
      if (gen === profileGeneration) loadSessions();   // 会话 updated_at 变了，刷新排序
    }
  }

  /* ---------- 快捷只读入口（左栏「我的画像」+ composer 上方快捷 chips） ----------
     两类入口都只是"发一轮 action 对话"，卡片落在消息流里：
     不新开 Tab、不弹抽屉、不额外维护一份状态——能力合并但入口不增加心智负担。 */

  /* 我的画像三块：kind 只允许三个封闭值，非法值直接忽略（不猜、不发请求） */
  function sendInsights(kind) {
    if (!INSIGHTS_MESSAGES[kind]) return;
    sendMessage({ name: "insights", args: { kind } });
  }

  /* 「算热度」小面板：x/y/z 三个数字 → 结构化 action compute_heat（纯公式零 API）。
     前端先校验一次（非负有限数），后端仍会再校验并可能回 400，两边都不放水。 */
  const HEAT_DEFAULTS = { x: 100, y: 100000, z: 1000 };

  function setHeatPanelOpen(open) {
    const panel = $("#chatHeatPanel");
    const chip = $("#chatHeatChip");
    if (!panel) return;
    panel.classList.toggle("hidden", !open);
    if (chip) {
      chip.setAttribute("aria-expanded", open ? "true" : "false");
      chip.classList.toggle("active", open);
    }
    if (open) {
      const first = $("#chatHeatX");
      if (first) first.focus();
    }
  }

  function toggleHeatPanel() {
    const panel = $("#chatHeatPanel");
    if (panel) setHeatPanelOpen(panel.classList.contains("hidden"));
  }

  function resetHeatInputs() {
    if ($("#chatHeatX")) $("#chatHeatX").value = HEAT_DEFAULTS.x;
    if ($("#chatHeatY")) $("#chatHeatY").value = HEAT_DEFAULTS.y;
    if ($("#chatHeatZ")) $("#chatHeatZ").value = HEAT_DEFAULTS.z;
    chatClearError();
  }

  function submitHeat() {
    const x = Number($("#chatHeatX").value);
    const y = Number($("#chatHeatY").value);
    const z = Number($("#chatHeatZ").value);
    if (![x, y, z].every((v) => Number.isFinite(v) && v >= 0)) {
      chatError("x / y / z 都必须是非负数字，请检查输入。");
      return;
    }
    chatClearError();
    setHeatPanelOpen(false);
    sendMessage({ name: "compute_heat", args: { x, y, z } });
  }

  /* 「核查真伪 / 言论土壤」只把提示词填进输入框：待核查原文必须由用户提供，
     前端不代写、不猜测（口径：不显示未经证实的结论，更不编造输入文本）。 */
  function seedComposer(prefix) {
    const inp = $("#chatInput");
    if (!inp) return;
    if (!inp.value.trim()) inp.value = prefix;
    inp.focus();
    const len = inp.value.length;
    try { inp.setSelectionRange(len, len); } catch (e) { /* 老浏览器不支持也不影响发送 */ }
    updateCharCount();
  }

  /* 快捷 chips 分发：一个 data-quick 值对应一个动作（新增 chip 只加一行） */
  const QUICK_ACTIONS = {
    verify: () => seedComposer("请核查这条消息的真伪："),
    speech: () => seedComposer("帮我分析这段话的言论土壤："),
    heat: () => toggleHeatPanel(),
    insights: () => sendInsights("patterns"),
  };

  /* ---------- 当前档案工作区行（v6 多 Profile 分家） ---------- */
  function renderProfileLine() {
    const line = $("#chatProfileLine");
    if (!line) return;
    const panel = window.ProfilesPanel;
    const snap = (panel && typeof panel.snapshot === "function") ? panel.snapshot() : null;
    const active = (snap && snap.active) || null;
    if (!active) {
      line.textContent = "";
      return;
    }
    const meta = (panel && typeof panel.roleMeta === "function")
      ? panel.roleMeta(active.role) : { label: active.role || "" };
    line.textContent = "";
    const prefix = document.createTextNode("当前档案：");
    const name = document.createElement("b");
    name.textContent = active.display_name || "默认档案";
    const suffix = document.createTextNode(`（${meta.label || "全部能力"}）`);
    line.appendChild(prefix);
    line.appendChild(name);
    line.appendChild(suffix);
  }

  /* BUG-16：切换工作区时 composer 草稿（文本、算热度面板的临时输入）不属于
     任何档案，必须清掉——否则在 A 区写了一半的内容会跟着到 B 区。 */
  function resetComposerDraft() {
    const input = $("#chatInput");
    if (input) input.value = "";
    updateCharCount();
    resetHeatInputs();
    setHeatPanelOpen(false);
  }

  function onProfileChanged() {
    /* 切换/改名/换角色后：左栏换边。旧档案的一切在途请求与草稿全部作废：
       - BUG-17：代次自增，旧的会话/提醒/列表/详情响应回来时比对代次即丢弃；
       - 旧轮次的流立即 abort（后端据此协作取消），不继续往新视图追加事件；
       - BUG-16：当前会话视图、composer 草稿一并清空（归属可能已变）。 */
    profileGeneration += 1;
    sessionGeneration += 1;
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
    currentSessionId = null;
    clearConversation();
    resetComposerDraft();
    renderProfileLine();
    loadSessions();
    loadDossiers();
    /* 材料批次面板跟着换边：输入草稿/解析结果清空、在途上传与流断开、
       旧工作区列表响应丢弃（batch.js 自管） */
    window.BatchPanel?.onProfileChanged();
    /* 领域监测面板跟着换边：run-now 轮询与选择属于旧工作区，monitor.js 自行清理 */
    window.MonitorPanel?.onProfileChanged();
  }

  /* ---------- 会话列表 ---------- */
  function highlightActiveSession() {    document.querySelectorAll("#chatSessionList li[data-sid]").forEach((li) => {
      li.classList.toggle("active", Number(li.dataset.sid) === currentSessionId);
    });
  }

  async function loadSessions() {
    const gen = profileGeneration;   // BUG-17：旧档案的迟到列表响应不得写进新视图
    try {
      const resp = await fetch(CHAT_API.sessions);
      if (!resp.ok) return;
      const data = await resp.json();
      if (gen !== profileGeneration) return;
      const list = $("#chatSessionList");
      const sessions = (data && data.sessions) || [];
      if (!sessions.length) {
        list.innerHTML = '<li class="empty">暂无会话，发消息即可自动创建</li>';
        return;
      }
      list.innerHTML = sessions.map((s) => {
        /* M4 会话级累计成本徽章：/api/sessions 每项带 cost 汇总（tool_runs 真实落库值） */
        const cost = (s && s.cost) || {};
        const costTxt = `成本 ${Number(cost.requests) || 0} 次 · ${Number(cost.tokens) || 0} tokens`;
        return `
        <li data-sid="${Number(s.id)}" data-title="${escapeHtml(s.title || "")}">
          <div class="chat-session-title">${escapeHtml(s.title || "（未命名会话）")}</div>
          <button class="chat-session-rename" type="button" data-rename-sid="${Number(s.id)}" title="修改这个会话的标题">改名</button>
          <div class="chat-session-meta">${escapeHtml(String(s.updated_at || "").replace("T", " "))}</div>
          <div class="chat-session-meta">${escapeHtml(costTxt)}</div>
        </li>`;
      }).join("");
      list.querySelectorAll("li[data-sid]").forEach((li) => {
        li.addEventListener("click", (e) => {
          /* 「改名」小按钮有自己的处理（见 renameSession）：点到它就别顺手把会话
             也切换了——提前 return，不串选中（按钮 click 会冒泡到 li）。 */
          if (e.target.closest(".chat-session-rename")) {
            renameSession(Number(li.dataset.sid), li.dataset.title || "");
            return;
          }
          selectSession(Number(li.dataset.sid));
        });
      });
      highlightActiveSession();
    } catch (e) { /* 会话列表加载失败不阻塞主流程 */ }
  }

  async function selectSession(sid) {
    if (activeController) return;   // 一轮进行中不切换，避免事件串流
    const profileGen = profileGeneration;  // BUG-17：旧档案的消息/提醒响应丢弃
    const sessionGen = ++sessionGeneration; // 同档案内快速切换也让旧响应失效
    currentSessionId = sid;
    clearConversation();
    highlightActiveSession();
    try {
      const resp = await fetch(apiPath(CHAT_API.sessionMessages, sid));
      if (!isCurrentSessionRequest(sid, profileGen, sessionGen)) return;
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (!isCurrentSessionRequest(sid, profileGen, sessionGen)) return;
      ((data && data.messages) || []).forEach(renderHistoryMessage);
    } catch (e) {
      if (!isCurrentSessionRequest(sid, profileGen, sessionGen)) return;
      showSessionLoadError(sid, (e && e.message) || e);
      return;
    }
    /* 被动提醒（M3-7）：打开会话/加载消息时取一次，消息流顶部一行浅色呈现；
       取不到就不显示——不弹窗、不打断（§2.2 不制造新压力） */
    if (isCurrentSessionRequest(sid, profileGen, sessionGen)) {
      loadSessionReminders(sid, profileGen, sessionGen);
    }
  }

  function isCurrentSessionRequest(sid, profileGen, sessionGen) {
    return profileGen === profileGeneration
      && sessionGen === sessionGeneration
      && Number(sid) === Number(currentSessionId);
  }

  function showSessionLoadError(sid, message) {
    const box = $("#chatError");
    box.replaceChildren();
    box.appendChild(document.createTextNode(
      `历史会话加载失败：${String(message || "请求失败")}。可重试加载。 `));
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "chat-session-load-retry";
    retry.textContent = "重试";
    retry.addEventListener("click", () => selectSession(Number(sid)));
    box.appendChild(retry);
    box.classList.remove("hidden");
  }

  /* ---------- 被动提醒（M3-7，§2.2"不制造新压力"） ---------- */
  function renderReminderLine(lines) {
    const box = $("#chatMessages");
    if (!box) return;
    const old = box.querySelector(".chat-reminder");
    if (old) old.remove();
    if (!Array.isArray(lines) || !lines.length) return;
    const el = document.createElement("div");
    el.className = "chat-reminder";
    el.textContent = "⏰ " + lines.join("　");
    box.insertBefore(el, box.firstChild);
  }

  async function loadSessionReminders(sid, profileGen, sessionGen) {
    const isCurrent = () => isCurrentSessionRequest(sid, profileGen, sessionGen);
    try {
      const resp = await fetch(apiPath(CHAT_API.sessionReminders, sid));
      if (!isCurrent()) return;
      if (!resp.ok) { renderReminderLine([]); return; }
      const data = await resp.json();
      if (!isCurrent()) return;
      renderReminderLine((data && data.lines) || []);
    } catch (e) { /* 提醒加载失败静默：不提示、不重试、不打断会话 */ }
  }

  function renderHistoryMessage(m) {
    if (!m) return;
    if (m.role === "user") { appendUserMessage(m.content || ""); return; }
    if (m.role === "system_note") return;
    if (m.kind === "card" && window.ChatCards) {
      let payload = null;
      try { payload = JSON.parse(m.content || ""); } catch (e) { payload = null; }
      if (payload && typeof payload === "object") {
        currentTurnEl = null;
        turnEl().querySelector(".chat-card-slot").innerHTML = window.ChatCards.renderCard(payload);
        return;
      }
    }
    currentTurnEl = null;
    turnEl().querySelector(".chat-narrative").textContent = m.content || "";
  }

  async function newSession() {
    if (activeController) return;
    sessionGeneration += 1;   // 使此前所选会话的消息/提醒响应失效
    const gen = profileGeneration;   // BUG-17：旧档案的建会话响应不得绑定到新档案
    try {
      const resp = await fetch(CHAT_API.sessions, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: "" }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const s = await resp.json();
      if (gen !== profileGeneration) return;
      currentSessionId = Number(s.id);
      clearConversation();
      await loadSessions();
    } catch (e) {
      if (gen !== profileGeneration) return;
      chatError(`新建会话失败：${(e && e.message) || e}`);
    }
  }

  /* ---------- 会话改名（PUT /api/sessions/{sid}/title） ----------
     乱码/误建标题的自助修复入口（2026-11-19 数据事故后的补口）：用户自己把标题
     改成能读的人话。空串 = 清空为「（未命名会话）」，与后端同口径；取消（null）
     = 什么都不做。成功后必须重载列表——后端 rename 会刷新 updated_at，排序会变。 */
  async function renameSession(sid, currentTitle) {
    const next = window.prompt("新的会话标题：", currentTitle || "");
    if (next === null) return;   // 用户取消：标题不动，也不发请求
    const gen = profileGeneration;   // BUG-17：旧档案的迟到改名响应不写新视图
    try {
      const resp = await fetch(apiPath(CHAT_API.sessionTitle, sid), {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: next }),
      });
      if (!resp.ok) {
        let detail = `HTTP ${resp.status}`;
        try {
          const j = await resp.json();
          if (j && j.detail) detail = j.detail;   // 后端 400/404 的中文 detail 优先
        } catch (e) { /* 非 JSON 错误体 */ }
        throw new Error(detail);
      }
      if (gen !== profileGeneration) return;
      chatClearError();
      await loadSessions();   // 标题变了 + updated_at 刷新会换排序
    } catch (e) {
      if (gen !== profileGeneration) return;
      chatError(`改名失败：${(e && e.message) || e}`);
    }
  }

  /* ---------- 档案库视图（M3：列表 → 详情六章节区块） ----------
     数据来自 GET /api/dossiers/{id} 的 chapters 字段（service.chapters() 聚合），
     缺章如实显示"本节暂无数据"，不编造（§2.2 口径诚实）。 */

  async function loadDossiers() {
    const gen = profileGeneration;   // BUG-17：旧档案的迟到列表响应丢弃
    try {
      const resp = await fetch(CHAT_API.dossiers + "?limit=20");
      if (!resp.ok) return;
      const data = await resp.json();
      if (gen !== profileGeneration) return;
      const items = (data && data.dossiers) || [];
      $("#chatDossierCount").textContent = String(items.length);
      const list = $("#chatDossierList");
      if (!items.length) {
        list.innerHTML = '<li class="empty">暂无档案；完成一次核查后自动沉淀</li>';
        return;
      }
      list.innerHTML = items.map((d) => `
        <li data-did="${Number(d.id)}">
          <button class="chat-dossier-item-toggle" type="button" aria-expanded="false"
            aria-controls="chatDossierDetail-${Number(d.id)}">
            <span class="chat-dossier-title">${escapeHtml(d.title || "未命名核查")}</span>
            <span class="chat-session-meta">${escapeHtml(String(d.updated_at || "").replace("T", " "))}</span>
          </button>
          <div id="chatDossierDetail-${Number(d.id)}" class="chat-dossier-detail hidden"></div>
        </li>`).join("");
      list.querySelectorAll("li[data-did]").forEach((li) => {
        const button = li.querySelector(".chat-dossier-item-toggle");
        button.addEventListener("click", () => toggleDossierDetail(Number(li.dataset.did), li, button));
      });
    } catch (e) { /* 档案列表加载失败不阻塞主流程 */ }
  }

  function chapterBlock(title, body) {
    return `<div class="chat-dossier-chapter">
      <div class="chat-dossier-chapter-title">${title}</div>${body}</div>`;
  }

  function chapterAbsent(note) {
    return `<p class="chat-dossier-absent">${escapeHtml(
      note || "本节暂无数据（章节按需生成，不预生成、不编造）")}</p>`;
  }

  /* 1. 结论版本对比表（界面去数值）：只展示版本号 + 结论标签 + as_of，
     读作 v1(误导) → vN(谣言) 的演进；判定用的 risk_score 数值不在表里渲染
     （载荷/档案里仍留档，前端不消费，字段缺不缺都不崩）。
     行高亮只看"看得见的变化"：结论标签或 as_of 相对上一版变了才标，
     不再拿隐藏列的分数差异去高亮一行没有可见变化的行。 */
  function renderConclusionChapter(c) {
    c = c || {};
    const compare = c.compare || {};
    const versions = compare.versions || [];
    if (!versions.length) return chapterAbsent("尚无结论版本（还没有跑过核查）");
    const rows = versions.map((v, i) => {
      const prev = i > 0 ? versions[i - 1] : null;
      const changed = prev && (String(prev.label || "") !== String(v.label || "")
        || String(prev.as_of || "") !== String(v.as_of || ""));
      return `<tr${changed ? ' class="chat-version-changed"' : ""}>
        <td>v${escapeHtml(String(v.version))}</td>
        <td>${escapeHtml(v.label || "—")}</td>
        <td>${escapeHtml(String(v.as_of || "未知").replace("T", " "))}</td></tr>`;
    }).join("");
    const badges = compare.changed ? ' <span class="badge amber">标签有变化</span>' : "";
    const degraded = c.degraded ? ' <span class="badge amber">含降级运行</span>' : "";
    return `<table class="chat-versions-table">
        <thead><tr><th>版本</th><th>结论标签</th><th>as_of</th></tr></thead>
        <tbody>${rows}</tbody></table>
      <div class="chat-badges">${badges}${degraded}</div>`;
  }

  /* 2. 证据批次折叠列表（details 原生折叠） */
  function renderEvidenceChapter(e) {
    e = e || {};
    const batches = e.batches || [];
    if (!batches.length) return chapterAbsent("证据本还没有条目（尚未联网取证）");
    const folds = batches.map((b) => {
      const items = (b.entries || []).map((en) => `
        <li><span class="chat-ev-stance">${escapeHtml(en.stance || "无关")}</span>${escapeHtml(en.title || en.url || "（无标题）")}${en.url ? `<div class="chat-ev-url">${escapeHtml(String(en.url))}</div>` : ""}</li>`).join("");
      return `<details class="chat-evidence-fold">
        <summary>批次 ${escapeHtml(String(b.batch))}（${Number(b.count) || 0} 条）</summary>
        <ul class="chat-ev-list">${items || "<li>（无条目）</li>"}</ul></details>`;
    }).join("");
    return `<div class="muted">共 ${Number(e.total) || 0} 条证据</div>${folds}`;
  }

  /* 3. 言论土壤四档卡：形状与 cards.js renderSpeech 的载荷一致，直接复用 */
  function renderSpeechChapter(s) {
    if (!s || s.chapter_status === "absent") return chapterAbsent();
    if (window.ChatCards && window.ChatCards.renderSpeech) {
      return window.ChatCards.renderSpeech({
        label: s.conclusion || s.label || "",
        emotion: s.emotion, attack: s.attack, logic: s.logic, as_of: s.as_of,
      });
    }
    return chapterAbsent("言论土壤渲染组件未就绪");
  }

  /* 4. 热度趋势：最新 E 分 + 代理徽章 + 趋势 SVG 内嵌（组件未收口时占位） */
  function renderHeatChapter(h) {
    h = h || {};
    const snaps = h.snapshots || [];
    if (!snaps.length) return chapterAbsent("还没有热度快照（查过热度才有）");
    const last = snaps[snaps.length - 1];
    const eVal = Number(last.e_score);
    const flags = Array.isArray(last.proxy_flags) ? last.proxy_flags : [];
    const trend = h.trend || {};
    let trendHtml = "";
    if (trend.svg && String(trend.svg).trim().toLowerCase().startsWith("<svg")) {
      trendHtml = `<div class="chat-trend-box">${trend.svg}</div>`;
    } else if (trend.trend_status === "pending") {
      trendHtml = '<div class="chat-trend-pending">⏳ 趋势组件加载中（组件收口后此处自动出趋势图）</div>';
    }
    const summary = (trend.summary && typeof trend.summary === "object")
      ? Object.entries(trend.summary).map(([k, v]) => `${k} ${v}`).join(" · ") : "";
    return `<div class="chat-dims">
        <div class="dim-row"><span class="k">快照次数</span><span class="v">${snaps.length}</span></div>
        <div class="dim-row"><span class="k">最新 E 分</span><span class="v">${Number.isFinite(eVal) ? eVal.toFixed(2) : "—"}（${escapeHtml(String(last.taken_at || "").replace("T", " "))}）</span></div>
      </div>
      ${flags.length ? `<div class="chat-badges"><span class="badge amber">代理值：${escapeHtml(flags.join("、"))}</span></div>` : ""}
      ${trendHtml}
      ${summary ? `<div class="chat-spectrum-legend muted">${escapeHtml(summary)}</div>` : ""}`;
  }

  /* 5. 观点光谱分布条（颜色取自固定表，分布数据只决定宽度） */
  const SPECTRUM_COLORS = ["#34d399", "#fbbf24", "#60a5fa", "#9ca3af", "#f97316"];

  function renderOpinionsChapter(o) {
    if (!o || o.chapter_status === "absent") return chapterAbsent();
    const latest = (o.rows && o.rows.length) ? o.rows[o.rows.length - 1] : {};
    const dist = (latest.distribution && typeof latest.distribution === "object")
      ? latest.distribution : {};
    const entries = Object.entries(dist);
    const total = entries.reduce((s, [, v]) => s + (Number(v) || 0), 0);
    const segs = entries.map(([k, v], i) => {
      const n = Number(v) || 0;
      const pct = total > 0 ? Math.round(n / total * 100) : 0;
      return `<span class="chat-spectrum-seg" style="width:${pct}%;background:${SPECTRUM_COLORS[i % SPECTRUM_COLORS.length]}" title="${escapeHtml(k)} ${n}"></span>`;
    }).join("");
    const legend = entries.map(([k, v]) => `${k} ${Number(v) || 0}`).join(" · ");
    return `<div class="chat-spectrum-bar">${segs || '<span class="muted">（无分布数据）</span>'}</div>
      <div class="chat-spectrum-legend muted">${escapeHtml(legend || "—")}</div>
      ${latest.summary ? `<div class="chat-deepread-text">${escapeHtml(String(latest.summary))}</div>` : ""}
      ${latest.degraded ? '<div class="chat-badges"><span class="badge amber">降级输出</span></div>' : ""}`;
  }

  /* 6. 背景解读文本 + 降级/护栏丢弃徽章 */
  function renderDeepReadChapter(dr) {
    if (!dr || dr.chapter_status === "absent") return chapterAbsent();
    const payload = (dr.payload && typeof dr.payload === "object") ? dr.payload : {};
    const text = String(payload.text || payload.body || "").trim();
    const badges = [];
    if (dr.degraded || payload.degraded) badges.push('<span class="badge amber">降级输出</span>');
    const dropped = Array.isArray(dr.guard_dropped) ? dr.guard_dropped : [];
    if (dropped.length) {
      badges.push(`<span class="badge gray">护栏丢弃 ${dropped.length} 项</span>`);
    }
    return `${badges.length ? `<div class="chat-badges">${badges.join("")}</div>` : ""}
      ${text ? `<div class="chat-deepread-text">${escapeHtml(text)}</div>`
             : '<p class="chat-dossier-absent">解读正文为空：模型判定不适用或输出被护栏丢弃，如实呈现，不代写。</p>'}`;
  }

  function renderDossierChapters(d) {
    const ch = (d && d.chapters) || {};
    return [
      chapterBlock("🧾 结论版本对比", renderConclusionChapter(ch.conclusion)),
      chapterBlock("📑 证据批次", renderEvidenceChapter(ch.evidence)),
      chapterBlock("🗣️ 言论土壤（classic 四档）", renderSpeechChapter(ch.speech)),
      chapterBlock("📈 热度快照与趋势", renderHeatChapter(ch.heat)),
      chapterBlock("⚖️ 观点光谱", renderOpinionsChapter(ch.opinions)),
      chapterBlock("🔭 背景解读（深读）", renderDeepReadChapter(ch.deep_read)),
    ].join("");
  }

  async function toggleDossierDetail(did, li, button) {
    const box = li.querySelector(".chat-dossier-detail");
    if (!box) return;
    const opening = box.classList.contains("hidden");
    button.setAttribute("aria-expanded", opening ? "true" : "false");
    if (!opening) { box.classList.add("hidden"); return; }
    box.classList.remove("hidden");
    if (box.dataset.loaded === "1") return;
    const gen = profileGeneration;   // BUG-17：旧档案的详情响应丢弃
    box.textContent = "加载中…";
    try {
      const resp = await fetch(apiPath(CHAT_API.dossierDetail, did));
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const d = await resp.json();
      if (gen !== profileGeneration) return;
      const batches = Object.entries(d.evidence_batches || {})
        .map(([b, n]) => `批次${escapeHtml(String(b))}×${escapeHtml(String(n))}`).join(" · ");
      box.innerHTML = `
        <div class="chat-dossier-view">
          ${renderDossierChapters(d)}
          <div class="muted">证据：${batches || "0 条"} · 快照 ${Number(d.snapshot_count) || 0} 次</div>
          <a class="chat-dossier-export" href="${apiPath(CHAT_API.dossierExport, did)}?format=md" download="dossier-${Number(did)}.md">导出 Markdown</a>
        </div>`;
      box.dataset.loaded = "1";
    } catch (e) {
      if (gen !== profileGeneration) return;
      box.textContent = `档案详情加载失败：${(e && e.message) || e}`;
    }
  }

  /* ---------- 输入框 ---------- */
  function updateCharCount() {
    $("#chatCharCount").textContent = `${$("#chatInput").value.length} / ${MAX_MESSAGE_LENGTH}`;
  }

  /* ---------- 初始化 ---------- */
  document.addEventListener("DOMContentLoaded", () => {
    const dossierPanel = document.querySelector(".chat-dossier-panel");
    const dossierToggle = $("#chatDossierToggle");
    const dossierContent = $("#chatDossierContent");
    dossierToggle.addEventListener("click", () => {
      const expanded = dossierToggle.getAttribute("aria-expanded") === "true";
      dossierToggle.setAttribute("aria-expanded", expanded ? "false" : "true");
      dossierToggle.textContent = expanded ? "展开" : "收起";
      dossierContent.hidden = expanded;
      dossierPanel.classList.toggle("is-collapsed", expanded);
    });
    /* 发送按钮只发普通消息：直接传 sendMessage 会把 MouseEvent 当 action 收下 */
    $("#chatSendBtn").addEventListener("click", () => sendMessage());
    $("#chatCancelBtn").addEventListener("click", () => {
      if (activeController) activeController.abort();
    });
    $("#chatNewSession").addEventListener("click", newSession);

    /* 左栏「我的画像」：三个按钮 → insights action（kind 取自 data-insights-kind） */
    document.querySelectorAll("#chatInsights [data-insights-kind]").forEach((btn) => {
      btn.addEventListener("click", () => sendInsights(btn.dataset.insightsKind));
    });

    /* composer 上方快捷 chips（核查真伪 / 言论土壤 / 算热度 / 我的画像） */
    document.querySelectorAll(".chat-quick-chip").forEach((btn) => {
      const fn = QUICK_ACTIONS[btn.dataset.quick];
      if (fn) btn.addEventListener("click", fn);
    });

    /* 算热度小面板：计算 / 恢复默认 / 输入框回车即算 */
    if ($("#chatHeatCalc")) $("#chatHeatCalc").addEventListener("click", submitHeat);
    if ($("#chatHeatReset")) $("#chatHeatReset").addEventListener("click", resetHeatInputs);
    document.querySelectorAll(".chat-heat-fields input").forEach((inp) => {
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); submitHeat(); }
      });
    });

    /* 欢迎态示例：普通示例填入输入框（不自动发送）；算热度/看画像 直接走只读入口 */
    document.querySelectorAll(".chat-welcome-sample").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.quick === "heat") { setHeatPanelOpen(true); return; }
        if (btn.dataset.insightsKind) { sendInsights(btn.dataset.insightsKind); return; }
        const inp = $("#chatInput");
        inp.value = btn.dataset.sample || "";
        inp.focus();
        updateCharCount();
      });
    });
    const input = $("#chatInput");
    input.addEventListener("input", updateCharCount);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
      }
    });
    /* 档案工作区切换（profiles.js 派发）：左栏换边 + 清空当前会话视图 */
    document.addEventListener(PROFILE_CHANGED_EVENT, onProfileChanged);
    /* 首载/换边后的轻量通知：只回填"当前档案"行（首屏那次 fetch 还没回来） */
    document.addEventListener(PROFILES_READY_EVENT, renderProfileLine);
    /* 材料批次面板（专业用户·材料分析）：显隐由 batch.js 按档案角色自管 */
    window.BatchPanel?.init();
    /* 领域监测面板（专业用户·领域监测）：显隐由 monitor.js 按档案角色自管 */
    window.MonitorPanel?.init();
    renderProfileLine();
    loadSessions();
    loadDossiers();
  });
})();
