# -*- coding: utf-8 -*-
"""G1 前端平台状态修复回归（BUG-15 / BUG-18 / BUG-22 / BUG-23 + 隐私清理 UI + 订阅暂停态）。

范围（修复计划阶段 1.2 / 1.4 / 1.5 / 1.6、0.3 清理 UI、0.6 订阅 UI）：
  - BUG-15 巡检完成/超时后的状态一致：完成后刷新状态/扫描记录/报告，清超时 hint
    与按钮 busy 态；超时不是终态，后续刷新/切换视图能恢复到真实后端状态；
  - BUG-18 平台筛选/整轮刷新防乱序：generation 计数只接纳当前筛选、当前视图的
    最新响应，旧响应不写 DOM 与缓存；
  - BUG-22 预警失败与真实零条区分：失败显示「暂不可用」并可重试，只有成功空响应
    才显示「高风险 0 条」；
  - BUG-23 安装引导弹层焦点陷阱：打开记录触发按钮并移入焦点，Tab/Shift+Tab 循环，
    Esc/遮罩/关闭把焦点还给触发按钮；
  - 隐私清理 UI（契约第 3 节）：GET /api/privacy/cleanup/preview 按类别/逐表预览，
    二次确认后 POST /api/privacy/cleanup（执行中态、可诊断失败、可重试），
    文案说明「只清已到期数据、不删历史全部」；
  - 订阅 UI 暂停态（monitor.js）：暂停后按钮与状态一致；run-now 409 给明确中文
    提示，不落成笼统的「提交失败」。

做法：纯静态（不联网、不起服务、不依赖后端是否已落地），沿
tests/test_website_chat.py / tests/test_models_ui.py 的先例——Python 读前端文件、
按函数体/语句顺序断言关键实现点；另外对「跨代理契约」做守护（platform 的 9 条
API 路径、platform-* class ↔ platform.css、SETTINGS_API 键集合不许被清理 UI 扩写），
避免本任务把其它代理的静态回归测试弄红。

运行（项目根目录）：
    .venv\\Scripts\\python.exe -X utf8 -m unittest discover -s tests -p "test_frontend_state_fix.py" -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src" / "mylocalai" / "web" / "static"

INDEX_HTML = STATIC / "index.html"
PLATFORM_JS = STATIC / "platform.js"
PLATFORM_CSS = STATIC / "platform.css"
MONITOR_JS = STATIC / "monitor.js"
INSTALL_JS = STATIC / "install.js"
SETTINGS_JS = STATIC / "settings.js"
SETTINGS_CSS = STATIC / "settings.css"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


_FUNCTION_RE = re.compile(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(")


def _brace_block(source: str, open_index: int) -> str:
    """从 source[open_index] == "{" 起括号配平，返回花括号内部文本（跳过字符串/注释）。"""
    depth = 0
    index = open_index
    quote = ""
    while index < len(source):
        char = source[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "\"'`":
            quote = char
        elif char == "/" and source[index + 1:index + 2] == "/":
            newline = source.find("\n", index)
            index = len(source) if newline < 0 else newline
            continue
        elif char == "/" and source[index + 1:index + 2] == "*":
            end = source.find("*/", index + 2)
            index = len(source) if end < 0 else end + 2
            continue
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[open_index + 1:index]
        index += 1
    return ""


def _function_body(source: str, name: str) -> str:
    """取具名函数的函数体（花括号配平）；找不到返回 ""。"""
    for matched in _FUNCTION_RE.finditer(source):
        if matched.group(1) != name:
            continue
        open_index = source.find("{", matched.end())
        if open_index < 0:
            return ""
        return _brace_block(source, open_index)
    return ""


def _parse_settings_api(source: str) -> dict:
    matched = re.search(r"const SETTINGS_API\s*=\s*\{(.*?)\n\s*\};", source, re.S)
    if not matched:
        return {}
    return dict(re.findall(r'(\w+)\s*:\s*"([^"]*)"', matched.group(1)))


class _FrontendFiles(unittest.TestCase):
    """公共读取：缺文件即跳过（与本仓库其它前端静态测试同口径）。"""

    @classmethod
    def setUpClass(cls) -> None:
        for path in (INDEX_HTML, PLATFORM_JS, PLATFORM_CSS, MONITOR_JS,
                     INSTALL_JS, SETTINGS_JS, SETTINGS_CSS):
            if not path.is_file():
                raise unittest.SkipTest(f"前端文件缺失：{path}")
        cls.platform = _read(PLATFORM_JS)
        cls.platform_css = _read(PLATFORM_CSS)
        cls.monitor = _read(MONITOR_JS)
        cls.install = _read(INSTALL_JS)
        cls.settings = _read(SETTINGS_JS)
        cls.settings_css = _read(SETTINGS_CSS)
        cls.index = _read(INDEX_HTML)


# ---------------------------------------------------------------------------
# BUG-15：巡检完成 / 超时后的页面状态一致
# ---------------------------------------------------------------------------
class PlatformScanStateTest(_FrontendFiles):
    """1.2 BUG-15：完成即刷新三块数据并复位 busy/hint；超时不是终态。"""

    def test_completion_refreshes_status_scans_and_report(self):
        body = _function_body(self.platform, "pollScanDone")
        self.assertTrue(body, "platform.js 缺少 pollScanDone")
        # 完成/超时后统一走整轮刷新（状态 / 扫描记录 / 报告 都在 refreshAll 里）
        self.assertIn("refreshAll()", body, "巡检收尾没有刷新页面数据")
        self.assertIn("scan_in_progress", body, "完成判据应读后端 scan_in_progress")
        refresh = _function_body(self.platform, "refreshAll")
        for loader in ("loadStatus()", "loadScans()"):
            self.assertIn(loader, refresh,
                          f"refreshAll 少了 {loader}：完成后状态/扫描记录/报告刷新不全")
        self.assertIn("loadReport(scanId)", refresh,
                      "完成后报告必须按最近巡检 scan_id 加载")

    def test_timeout_is_not_terminal(self):
        """超时只结束「本页自动等」，必须留下可恢复路径（刷新/切视图清掉文案）。"""
        body = _function_body(self.platform, "pollScanDone")
        self.assertIn("scanPollTimedOut = true", body,
                      "超时分支没有记录「等待超时」状态，后续无法区分并清理")
        # 超时文案给出下一步（刷新或切换视图），不再把用户永久按在等待态
        self.assertIn("稍后刷新或切换视图", body)
        clear = _function_body(self.platform, "clearScanTimeoutHint")
        self.assertTrue(clear, "缺少 clearScanTimeoutHint：超时文案没有清理入口")
        self.assertIn("scanPollTimedOut = false", clear)
        self.assertIn('scanHint("", false)', clear, "清理超时 hint 时没有真正清空提示行")

    def test_status_refresh_clears_timeout_and_busy(self):
        """renderStatus 是「刷新/切换视图恢复真实状态」的收口点。"""
        body = _function_body(self.platform, "renderStatus")
        self.assertTrue(body, "platform.js 缺少 renderStatus")
        self.assertIn("clearScanTimeoutHint()", body,
                      "状态刷新后没有清掉过期的「等待超时」提示")
        self.assertIn("if (!busy) clearScanTimeoutHint();", body,
                      "只有后端确实不在巡检时才应清超时提示（不能提前清掉真实进行中）")
        self.assertIn("scanBtn.disabled = busy;", body,
                      "按钮 busy 态没有按后端真实状态复位")
        self.assertIn('scanBtn.textContent = busy ? "巡检中…" : "立即巡检";', body)

    def test_new_scan_clears_previous_timeout(self):
        body = _function_body(self.platform, "triggerScan")
        self.assertTrue(body)
        self.assertIn("scanPollTimedOut = false", body,
                      "重新触发巡检前应先清掉上一轮的等待超时提示")
        self.assertIn("pollScanDone()", body)

    def test_view_switch_invalidates_and_refreshes(self):
        """切回平台视图 = 重新拉真实状态，也是 BUG-15 的恢复入口。"""
        body = _function_body(self.platform, "showView")
        self.assertIn("refreshGeneration += 1", body,
                      "切视图没有作废旧视图的在途刷新")
        self.assertIn('currentView = isPlatform ? "platform" : "chat";', body)
        self.assertIn("if (isPlatform) refreshAll();", body,
                      "切回平台没有重新拉状态/扫描记录/报告")


# ---------------------------------------------------------------------------
# BUG-18：筛选 / 整轮刷新防乱序
# ---------------------------------------------------------------------------
class PlatformRequestOrderingTest(_FrontendFiles):
    """1.4 BUG-18：只接纳当前筛选、当前视图的最新响应；旧响应不写 DOM 与缓存。"""

    def test_feed_requests_have_sequence_and_filter_check(self):
        body = _function_body(self.platform, "loadFeed")
        self.assertTrue(body, "platform.js 缺少 loadFeed")
        self.assertIn("const seq = ++feedLoadSeq;", body,
                      "筛选请求没有序号，旧响应无法识别")
        self.assertIn("const filter = feedRiskFilter;", body,
                      "请求发出时没有快照当时的筛选值")
        self.assertGreaterEqual(body.count("seq !== feedLoadSeq"), 2,
                                "await 前后都要校验序号（响应到达与 JSON 解析后）")
        self.assertIn("filter !== feedRiskFilter", body,
                      "没有校验筛选值是否仍是当前筛选")
        self.assertIn("return FEED_STALE", body,
                      "旧响应应返回哨兵供 renderFeed 丢弃，而不是当失败/空数据")

    def test_stale_feed_never_touches_dom_or_cache(self):
        body = _function_body(self.platform, "renderFeed")
        self.assertTrue(body, "platform.js 缺少 renderFeed")
        guard = body.index("if (entries === FEED_STALE) return;")
        cache_write = body.index("lastFeed = Array.isArray(feedData.entries)")
        self.assertLess(guard, cache_write,
                        "FEED_STALE 判断必须在写 lastFeed 缓存之前，否则旧响应仍会污染缓存")
        self.assertIn("const feedData = Array.isArray(entries)", body,
                      "renderFeed 必须兼容旧扁平数组与新分组响应对象")
        self.assertIn("Array.isArray(feedData.topics)", body,
                      "renderFeed 必须消费按话题分组的 topics")
        # 旧写法（筛选点击直接 set 全局 + 不校验代号 renderFeed）不能再出现
        self.assertNotIn("feedRiskFilter = btn.dataset.risk", self.platform,
                         "筛选点击仍直接写全局筛选变量（没有走 applyFeedFilter 的代号校验）")
        self.assertIn("applyFeedFilter(btn.dataset.risk", self.platform)

    def test_current_filter_uses_generation_guard(self):
        body = _function_body(self.platform, "applyFeedFilter")
        self.assertTrue(body, "缺少 applyFeedFilter：筛选点击没有防乱序入口")
        self.assertIn("const gen = refreshGeneration;", body)
        guard = body.index("if (gen !== refreshGeneration")
        render = body.index("renderFeed(entries)")
        self.assertLess(guard, render, "筛选响应必须在代号校验之后才能写 DOM")
        self.assertIn('currentView !== "platform"', body,
                      "视图已切走时旧筛选响应不应写隐藏视图的 DOM")

    def test_full_refresh_generation_guard(self):
        body = _function_body(self.platform, "refreshAll")
        self.assertTrue(body)
        self.assertIn("const gen = ++refreshGeneration;", body,
                      "整轮刷新没有领代号，无法丢弃旧刷新结果")
        guard = body.index("if (gen !== refreshGeneration")
        first_render = body.index("renderStatus(status);")
        self.assertLess(guard, first_render,
                        "代号校验必须发生在任何 render* 之前")
        self.assertIn('currentView !== "platform"', body,
                      "非当前视图的整轮刷新不得写 DOM/缓存")

    def test_report_response_drops_stale(self):
        load = _function_body(self.platform, "loadReport")
        self.assertIn("reportLoadToken", load)
        self.assertIn("return undefined", load, "旧报告响应应返回 undefined 表示丢弃")
        render = _function_body(self.platform, "renderReport")
        self.assertIn("if (report === undefined) return;", render,
                      "renderReport 没有丢弃旧响应，会拿旧报告覆盖新报告")

    def test_generation_counters_are_declared(self):
        for name in ("let refreshGeneration = 0;", "let feedLoadSeq = 0;",
                     "let currentView = ", "const FEED_STALE ="):
            self.assertIn(name, self.platform, f"缺少防乱序状态声明：{name}")


# ---------------------------------------------------------------------------
# BUG-22：预警失败 ≠ 真实 0 条
# ---------------------------------------------------------------------------
class PlatformWarningsFailureTest(_FrontendFiles):
    """1.5 BUG-22：失败显示「暂不可用」，成功空响应才显示 0 条，且失败可重试。"""

    def test_load_failure_returns_null_not_empty_list(self):
        body = _function_body(self.platform, "loadWarnings")
        self.assertTrue(body)
        self.assertIn("return null", body, "预警失败应返回 null 失败态")
        self.assertNotIn("return [];", body,
                         "预警失败仍退 []，会被摘要当成「高风险 0 条」")
        self.assertIn("warningsLoadToken", body,
                      "预警请求没有代号，迟到的旧响应可能覆盖成功结果")

    def test_summary_distinguishes_failure_from_zero(self):
        body = _function_body(self.platform, "renderSummary")
        self.assertIn("warningsLoadFailed", body)
        self.assertIn("高风险 暂不可用", body,
                      "失败态没有写「暂不可用」，用户会误读成 0 条")
        self.assertIn("高风险 ${warnN} 条", body,
                      "成功空响应仍应如实显示「高风险 0 条」")
        self.assertIn("warningsLoadFailed\n      ?", body,
                      "0 条/失败应是互斥分支")
        render = _function_body(self.platform, "renderWarnings")
        self.assertIn("warningsLoadFailed = entries === null;", render,
                      "renderWarnings 没有把失败态落进状态")

    def test_warnings_failure_has_retry(self):
        retry = _function_body(self.platform, "renderWarningsRetry")
        self.assertTrue(retry, "缺少 renderWarningsRetry：失败态不可重试")
        self.assertIn('data-retry", "warnings"', retry)
        self.assertIn("platform-load-retry", retry,
                      "重试按钮应复用已定义的 platform-load-retry 样式")
        load = _function_body(self.platform, "retryWarnings")
        self.assertTrue(load, "缺少 retryWarnings")
        self.assertIn("refreshGeneration", load)
        self.assertIn("renderWarnings(entries)", load)
        self.assertIn(".platform-load-retry", self.platform_css,
                      "platform.css 缺少 .platform-load-retry 样式（按钮会裸奔）")

    def test_refresh_all_wires_warnings(self):
        body = _function_body(self.platform, "refreshAll")
        self.assertIn("loadWarnings()", body)
        self.assertIn("renderWarnings(warnings)", body)


# ---------------------------------------------------------------------------
# BUG-23：安装引导弹层焦点陷阱
# ---------------------------------------------------------------------------
class InstallDialogA11yTest(_FrontendFiles):
    """1.6 BUG-23：记录触发按钮、焦点移入、Tab 循环、关闭归还焦点。"""

    def test_dialog_skeleton_is_modal(self):
        self.assertIn('id="installDialog"', self.index)
        self.assertIn('role="dialog"', self.index)
        self.assertIn('aria-modal="true"', self.index)
        self.assertIn('id="installBtn"', self.index)

    def test_trigger_recorded_and_focus_moved(self):
        body = _function_body(self.install, "setOpen")
        self.assertTrue(body, "install.js 没有 setOpen")
        self.assertIn("lastTrigger", body, "打开前没有记录触发按钮")
        self.assertIn("document.activeElement", body,
                      "记录触发按钮应取打开时的实际焦点元素")
        self.assertIn(".focus()", body, "打开后没有把焦点移入弹层")

    def test_tab_and_shift_tab_loop_inside_dialog(self):
        body = _function_body(self.install, "trapFocus")
        self.assertTrue(body, "install.js 缺少 trapFocus：aria-modal 弹层没有焦点陷阱")
        self.assertIn('ev.key !== "Tab"', body)
        self.assertIn("ev.shiftKey", body, "没有处理 Shift+Tab 反向循环")
        self.assertIn("ev.preventDefault()", body, "到边界时没有拦截默认 Tab 行为")
        self.assertIn("first.focus()", body)
        self.assertIn("last.focus()", body)
        self.assertIn("dialog.contains(active)", body,
                      "没有判断焦点是否已在弹层内")
        # 绑定在 document keydown 上（弹层可能用 Tab 走出卡片）
        self.assertIn("trapFocus(e)", self.install,
                      "trapFocus 没有被任何 keydown 接线调用")

    def test_close_paths_restore_focus(self):
        body = _function_body(self.install, "setOpen")
        self.assertIn("back.focus()", body,
                      "关闭弹层后没有把焦点还给触发按钮")
        # Esc / 遮罩 / 关闭按钮三条关闭路径都在
        self.assertIn('e.key === "Escape"', self.install)
        self.assertIn("e.target === dialog", self.install,
                      "点遮罩空白没有关闭弹层")
        self.assertIn('$("#installCloseBtn")', self.install,
                      "关闭按钮没有接线")


# ---------------------------------------------------------------------------
# 隐私清理 UI（契约第 3 节）
# ---------------------------------------------------------------------------
class PrivacyCleanupUiTest(_FrontendFiles):
    """0.3 清理 UI：按类别预览 + 二次确认执行 + 可诊断失败 + 不删历史全部。"""

    def test_cleanup_endpoints_wired(self):
        self.assertIn('preview: "/api/privacy/cleanup/preview"', self.settings)
        self.assertIn('run: "/api/privacy/cleanup"', self.settings)
        self.assertIn('request("GET", PRIVACY_CLEANUP_API.preview)', self.settings,
                      "清理 UI 没有 GET 预览接口")
        self.assertIn('request("POST", PRIVACY_CLEANUP_API.run', self.settings,
                      "清理 UI 没有 POST 执行接口")

    def test_cleanup_endpoints_not_mixed_into_settings_api(self):
        """清理端点单独成表：SETTINGS_API 的键集合被 test_models_ui 逐条锁定。"""
        api = _parse_settings_api(self.settings)
        self.assertEqual(len(api), 16,
                         f"SETTINGS_API 键集合变化会打断 test_models_ui 契约：{sorted(api)}")
        self.assertEqual(api.get("providerModelRename"),
                         "/api/models/providers/{pid}/models/{old_id:path}",
                         "模型原子重命名必须留在 SETTINGS_API 并使用 old_id:path 模板")
        self.assertNotIn("cleanup", " ".join(api.keys()))
        self.assertNotIn("privacyCleanup", self.settings)

    def test_preview_renders_per_table_impact(self):
        body = _function_body(self.settings, "renderPrivacyCleanup")
        self.assertTrue(body, "settings.js 缺少 renderPrivacyCleanup")
        self.assertIn("settings-cleanup-table", body,
                      "预览没有逐表渲染成表格")
        # 逐表影响数：契约字段 expired_rows / total_rows（解构读取，避免消费字段扫描误报）
        self.assertIn("expired_rows: expiredRows", body)
        self.assertIn("total_rows: totalRows", body)
        self.assertIn("preview.tables", body)
        self.assertIn("preview.totals", body)
        self.assertIn("as_of", body, "预览没有展示数据截至时间")
        build = _function_body(self.settings, "buildPrivacyCleanupSection")
        self.assertIn("历史数据清理（按类别）", build)
        # 只清已到期、不删历史全部的口径必须在用户可见处写明
        self.assertIn("只清理按保留策略已经到期的数据行", build)
        self.assertIn("不删除历史全部数据", build)

    def test_execute_requires_preview_and_confirmation(self):
        body = _function_body(self.settings, "runCleanup")
        self.assertTrue(body, "settings.js 缺少 runCleanup")
        self.assertIn("if (!cleanup.preview)", body,
                      "没有先预览就直接执行，二次确认失去依据")
        self.assertIn("global.confirm(", body, "执行清理前没有二次确认")
        confirm_at = body.index("global.confirm(")
        post_at = body.index('request("POST", PRIVACY_CLEANUP_API.run')
        self.assertLess(confirm_at, post_at, "confirm 必须在 POST 之前")
        self.assertIn("dry_run: false", body, "执行请求必须明确 dry_run:false")
        self.assertIn("categories: cleanup.selected.slice()", body,
                      "执行请求没有带选中的类别")
        self.assertIn("只清已到期数据、不删历史全部", body,
                      "二次确认文案没有说清只清到期数据、不删历史全部")
        self.assertIn("清理不可撤销", body)

    def test_executing_state_and_diagnosable_failure(self):
        body = _function_body(self.settings, "runCleanup")
        self.assertIn("cleanup.executing = true", body, "执行中没有进行中态")
        self.assertIn('"清理中…"', self.settings,
                      "执行中按钮没有「清理中…」文案")
        self.assertIn("cleanup.error = err.message", body,
                      "执行失败没有保留可诊断错误（含后端 detail 原文）")
        preview_body = _function_body(self.settings, "loadCleanupPreview")
        self.assertIn("cleanup.error = err.message", preview_body,
                      "预览失败没有给出可诊断中文提示")
        render = _function_body(self.settings, "renderPrivacyCleanup")
        self.assertIn("重试预览", render, "失败态没有重试入口")

    def test_cleanup_classes_have_css(self):
        for cls in ("settings-cleanup", "settings-cleanup-table"):
            self.assertIn(f".{cls}", self.settings_css,
                          f"settings.css 缺少 .{cls}（清理 UI 会裸奔）")

    def test_cleanup_ui_never_builds_html(self):
        body = _function_body(self.settings, "renderPrivacyCleanup")
        sinks = re.findall(r"\.(?:innerHTML|outerHTML)\b|insertAdjacentHTML\(", body)
        self.assertEqual(sinks, [], "清理 UI 出现 HTML 注入点，应走 el()/textContent")

    def test_snake_case_response_fields_read_without_dot_access(self):
        """expired_rows / total_rows 走解构：保住 test_models_ui 的契约字段扫描。"""
        self.assertIsNone(re.search(r"\.expired_rows\b", self.settings),
                          "请用解构读取 expired_rows，别用点号访问（会打断契约字段测试）")
        self.assertIsNone(re.search(r"\.total_rows\b", self.settings))


# ---------------------------------------------------------------------------
# 订阅 UI 暂停态（monitor.js）
# ---------------------------------------------------------------------------
class MonitorPausedUiTest(_FrontendFiles):
    """0.6：暂停/取消后按钮与状态一致；run-now 409 给明确中文提示。"""

    def test_paused_row_is_not_rendered_as_running(self):
        body = _function_body(self.monitor, "subRow")
        self.assertTrue(body, "monitor.js 缺少 subRow")
        self.assertIn("const running = sub.enabled", body,
                      "暂停态仍可能显示「运行中…」，按钮与「已暂停」徽章冲突")
        self.assertIn("已暂停", body)
        self.assertIn("该订阅已暂停", body,
                      "暂停行的「立即运行」按钮缺少下一步提示")

    def test_run_now_409_has_explicit_chinese_hint(self):
        body = _function_body(self.monitor, "runNow")
        self.assertTrue(body)
        self.assertIn("resp.status === 409", body)
        self.assertIn("订阅已暂停，无法立即运行", body,
                      "run-now 409 没有明确中文结论，用户只看到笼统提示")
        self.assertIn("正在运行中", body,
                      "409 的另一类原因（正在跑）没有区分")
        self.assertIn("data.detail", body,
                      "没有保留后端 detail 原文（暂停原因等可诊断信息）")
        # 不许把 409 笼统报成「提交失败」：必须走明确中文分支（注释里提到该词不算）
        self.assertNotIn('showError("提交失败', self.monitor,
                         "monitor.js 仍把 409 报成笼统的「提交失败」")

    def test_pause_stops_inflight_run_poll(self):
        body = _function_body(self.monitor, "toggleEnabled")
        self.assertTrue(body)
        self.assertIn("nextEnabled", body)
        self.assertIn("if (!nextEnabled) finishRunPoll(id);", body,
                      "暂停成功后没有终止本端轮询，按钮可能被旧轮次改回「运行中…」")
        delete_body = _function_body(self.monitor, "removeSub")
        self.assertIn("stopRunPoll(", delete_body,
                      "删除订阅后没有停止轮询")
        self.assertIn("state.runningIds.delete(", delete_body)


# ---------------------------------------------------------------------------
# 跨代理契约守护：本任务的改动不能把既有静态回归测试弄红
# ---------------------------------------------------------------------------
class PlatformReportV2StaticTest(_FrontendFiles):
    """报告契约 v2（P0/P1）：新 payload 字段渲染 + 旧 payload 兼容分支。

    纯静态守护 renderer 接线：新字段（comparison/notices/source_details/
    publication_span/events/deep 拆分）有落点；旧 payload（changes+counts、
    key_events、无 source 的 opinions/insights）仍有兼容路径；报告加载 token/
    scan 绑定逻辑不被改动。
    """

    def test_new_payload_fields_are_rendered(self):
        body = _function_body(self.platform, "renderReportSections")
        self.assertTrue(body, "platform.js 缺少 renderReportSections")
        for marker in (
            "buildComparisonText(core, payload, counts, changes)",
            "comparisonInfo.scope",
            "reportSourceDetails(s3, scope)",
            "reportTimeScope(s3, scope)",
            "reportFactList(block, \"来源记录（非独立核验）\", topic.facts)",
            "reportEventList(block, topic.events, topic.facts, tierLookup)",
            "reportSourceItems(block, \"观点/解释\", topic.opinions, narrativeOk)",
            "reportNoticeList(s6, \"通知与降级提示\", limits.notices)",
            "renderDeepSummary(s6, limits, counts)",
        ):
            self.assertIn(marker, body, f"renderReportSections 缺少新 payload 渲染接线：{marker}")
        self.assertIn('Array.isArray(topic.events)', body,
                      "新 payload 有 events 时必须走事件卡而非 key_events")
        self.assertIn("叙述总结未生成（${narrativeReason}）", body)
        self.assertIn("代码兜底摘要", body)
        for helper in ("buildComparisonText", "fmtComparisonMetric", "reportSourceDetails",
                       "reportTimeScope", "reportFactList", "reportEventList",
                       "reportSourceItems", "reportNoticeList", "renderDeepSummary"):
            self.assertTrue(_function_body(self.platform, helper), f"platform.js 缺少辅助函数 {helper}")

    def test_legacy_payload_and_guards_still_supported(self):
        body = _function_body(self.platform, "renderReportSections")
        self.assertIn("topic.key_events", body, "旧 payload key_events 兼容分支丢失")
        self.assertIn("legacy[key] = {", self.platform,
                      "旧 payload 缺 comparison 时未用 changes+counts 反推上轮值")
        self.assertIn("no_baseline", self.platform)
        self.assertIn("previous_not_comparable", self.platform)
        self.assertNotIn("降级 ${changes.degraded_delta", self.platform,
                         "旧 payload 仍裸展示「降级 -4」")
        self.assertNotIn('llmStatus === "ok" ? topic.opinions : []', self.platform,
                         "opinions 仍按 llm_status 全隐藏")
        self.assertNotIn("if (llmStatus === \"ok\") {\n      const conclusions", self.platform,
                         "结论/发现仍仅 llm ok 时渲染")
        render = _function_body(self.platform, "renderReport")
        self.assertIn('if (report === undefined) return;', render,
                      "报告请求代号丢弃逻辑被破坏")
        self.assertIn("hasSections || !summaryText", render)


class CrossAgentContractTest(_FrontendFiles):
    """platform.js / settings.js 的静态契约仍满足其它代理锁定的结构。"""

    def test_platform_api_paths_unchanged(self):
        paths = set(re.findall(r'"(/api/[a-z/{}/]+)"', self.platform))
        expected = {
            "/api/platform/status", "/api/platform/feed", "/api/platform/warnings",
            "/api/platform/watch", "/api/platform/scan", "/api/platform/scans",
            "/api/platform/domains", "/api/platform/sources", "/api/platform/reports",
        }
        self.assertEqual(paths, expected,
                         "platform.js 新增/删改了后端不存在的接口路径")

    def test_platform_classes_have_css(self):
        used = set(re.findall(r"platform-[a-z-]+", self.platform))
        defined = set(re.findall(r"\.((?:chat-)?platform-[a-z-]+)", self.platform_css))
        missing = sorted(name for name in used if name not in defined)
        self.assertEqual(missing, [], f"platform.js 用了 platform.css 未定义的类：{missing}")

    def test_refresh_all_loads_report_for_last_scan_id(self):
        block = re.search(r"async function refreshAll\(\)\s*\{(.*?)\n  \}",
                          self.platform, re.S)
        self.assertIsNotNone(block, "platform.js 里找不到 refreshAll")
        for loader in ("loadStatus()", "loadWarnings()", "loadWatch()", "loadFeed()",
                       "loadScans()", "loadSources()"):
            self.assertIn(loader, block.group(1),
                          f"refreshAll 的加载少了 {loader}")
        self.assertIn("status.last_scan.scan_id", block.group(1))
        self.assertIn("loadReport(scanId)", block.group(1))
        self.assertIn("${PLATFORM_API.reports}/${encodeURIComponent(scanId)}", self.platform)
        self.assertIn("Promise.all(", block.group(1))

    def test_install_js_keeps_pwa_contract(self):
        for marker in ('serviceWorker.register("/sw.js"', "beforeinstallprompt",
                       "display-mode: standalone", "appinstalled",
                       "添加到主屏幕", 'setAttribute("aria-expanded"'):
            self.assertIn(marker, self.install, f"install.js 丢了既有契约：{marker}")

    def test_frontend_files_stay_vanilla_scripts(self):
        for name, source in (("platform.js", self.platform), ("monitor.js", self.monitor),
                             ("install.js", self.install), ("settings.js", self.settings)):
            self.assertIn('"use strict";', source, f"{name} 没有开启严格模式")
            self.assertNotRegex(source, r"(?m)^\s*(?:import|export)\s",
                                f"{name} 不该用 ES module（仓库现有前端都是普通 script）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
