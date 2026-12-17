# -*- coding: utf-8 -*-
"""G2 前端 SSE / 工作区隔离修复测试（2026-12-06）。

依据：
  - `docs/MyLocalAI-网页端与外发功能修复计划-2026-12-06.md` 阶段 1.8（N8，高）
    与 1.3（N9、BUG-16/17）；
  - `docs/MyLocalAI-修复实施契约-2026-12-06.md` 第 5 节（前端 SSE 契约）与
    第 11/12 节（测试与文件归属）。

覆盖（全部离线、不联网、不跑 node、不起浏览器）：
  1. N8：`window.ChatCards.readSseStream(resp, handlers)` 实现并导出；全前端只有
     一份实现（cards.js），chat.js / batch.js 都复用它；chat.js 保留 SSE_HANDLERS
     当 dispatcher；batch.js 的消费点用共享实现（不再 `readSseStream is not a
     function` 落「提交失败」）。顺带锁住 batch.js/monitor.js 本轮依赖的其余共享
     导出（BATCH_ITEM_STATUS / MONITOR_STATUS / startProfilesPoll）——这些缺失时
     批次面板同样不可用。
  2. SSE 分帧：JS 源码结构锚点（缓冲/跨 chunk/CRLF/尾帧/异常终止），加一份与
     JS 逐操作同构的 Python 模拟，穷举两段切分点验证「帧被 chunk 切开也不丢/不重」。
  3. N9：上传解析加请求序号 + 文件名身份，只有仍匹配当前所选文件时才写
     `state.fileItems` 与提示；用同构模拟验证慢的旧响应不覆盖新选择。
  4. BUG-16/17：切 profile 清空文本/URL/文件解析结果/file input；旧 profile 的
     上传/会话/提醒/列表响应经 AbortController + generation 校验丢弃（chat.js 与
     batch.js 都断言）。

断言风格：对源码只断言"缺什么/顺序是否倒置"，不打印整份文件；行为用小型
mock 模拟，避免一条失败把几百行 JS 糊到日志里。

运行（项目根目录下）：
    .venv\\Scripts\\python.exe -X utf8 -m unittest discover -s tests -p "test_frontend_sse_fix.py" -v
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

STATIC = ROOT / "src" / "mylocalai" / "web" / "static"
INDEX_HTML = STATIC / "index.html"
CARDS_JS = STATIC / "cards.js"
CHAT_JS = STATIC / "chat.js"
BATCH_JS = STATIC / "batch.js"
MONITOR_JS = STATIC / "monitor.js"

_FUNCTION_RE = re.compile(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _brace_block(source: str, open_index: int) -> str:
    """从 source[open_index] == "{" 起做括号配平，返回花括号内部文本（跳过字符串与注释）。"""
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
    """取某个具名函数的函数体；找不到返回 ""（调用点用 assertTrue 报"缺函数"）。"""
    for matched in _FUNCTION_RE.finditer(source):
        if matched.group(1) != name:
            continue
        open_index = source.find("{", matched.end())
        if open_index < 0:
            return ""
        return _brace_block(source, open_index)
    return ""


def _function_definition(source: str, name: str) -> str:
    """取函数定义（从 `function` 到函数体结束），用于断言签名。"""
    for matched in _FUNCTION_RE.finditer(source):
        if matched.group(1) != name:
            continue
        open_index = source.find("{", matched.end())
        if open_index < 0:
            return ""
        return source[matched.start():open_index + len(_brace_block(source, open_index)) + 2]
    return ""


def _assert_before(case: unittest.TestCase, body: str, first: str, second: str, note: str) -> None:
    """断言 first 在 body 中出现在 second 之前（防"先写状态再校验"的顺序倒置）。"""
    case.assertIn(first, body, f"缺少：{first}（{note}）")
    case.assertIn(second, body, f"缺少：{second}（{note}）")
    case.assertLess(body.index(first), body.index(second), note)


def _sse_handler_block(source: str) -> str:
    """取 `const SSE_HANDLERS = { ... };` 的映射体。"""
    start = source.find("const SSE_HANDLERS = {")
    if start < 0:
        return ""
    return source[start:source.find("\n  };", start)]


# ---------------------------------------------------------------------------
# SSE 分帧 / 分发的同构 Python 模拟
#
# 与 cards.js 的 readSseStream 逐操作对应（JS 锚点由
# SseReaderFramingTest.test_reader_keeps_buffer_across_chunks 锁定）：
#   buf += decoder.decode(step.value, { stream: true });
#   if (buf.indexOf("\r") >= 0) buf = buf.replace(/\r\n/g, "\n");
#   while ((idx = buf.indexOf(SSE_FRAME_SEP)) >= 0) {
#       dispatch(buf.slice(0, idx)); buf = buf.slice(idx + SSE_FRAME_SEP.length);
#   }
#   buf += decoder.decode();
#   if (buf.trim()) dispatch(buf);
# dispatch 里：parseSseFrame → `_frame` 钩子 → map[evt.event](evt.data)。
# Python 侧只做"同样的字符串操作"，不引入额外语义。
# ---------------------------------------------------------------------------
def _mirror_parse_sse_frame(frame: str):
    name = "message"
    data_lines = []
    for line in str(frame).split("\n"):
        trimmed = line[:-1] if line.endswith("\r") else line
        if trimmed.startswith("event:"):
            name = trimmed[6:].strip()
        elif trimmed.startswith("data:"):
            rest = trimmed[5:]
            if rest.startswith(" "):
                rest = rest[1:]          # JS: replace(/^ /, "") 只去掉一个前导空格
            data_lines.append(rest)
    if not data_lines:
        return None
    try:
        return {"event": name, "data": json.loads("\n".join(data_lines))}
    except ValueError:
        return None                       # 半截 JSON / 非 JSON 帧丢弃


def _mirror_read_sse_stream(chunks, handlers=None):
    """同构模拟：返回 (frames, dispatched)。frames 是解析成功的帧，dispatched 是分发记录。"""
    handlers = handlers or {}
    frames = []
    dispatched = []
    on_frame = handlers.get("_frame")
    buf = ""

    def dispatch(frame):
        event = _mirror_parse_sse_frame(frame)
        if event is None:
            return
        frames.append(event)
        if on_frame:
            on_frame(event)
        fn = handlers.get(event["event"])
        if callable(fn):
            dispatched.append((event["event"], event["data"]))
            fn(event["data"])

    for chunk in chunks:
        buf += chunk
        if "\r" in buf:
            buf = buf.replace("\r\n", "\n")
        while True:
            index = buf.find("\n\n")
            if index < 0:
                break
            dispatch(buf[:index])
            buf = buf[index + 2:]
    if buf.strip():
        dispatch(buf)
    return frames, dispatched


SSE_SAMPLE = (
    'event: meta\ndata: {"session_id": 7}\n\n'
    'event: status\ndata: {"stage": "routing"}\n\n'
    'event: narrative\ndata: {"delta": "你好，正在核查"}\n\n'
    'event: done\ndata: {"cost": {"requests": 2, "tokens": 128}}\n\n'
)


class SseReaderOwnershipTest(unittest.TestCase):
    """N8：共享 readSseStream 只在 cards.js 实现一次并导出，两个调用方复用它。"""

    @classmethod
    def setUpClass(cls) -> None:
        for path in (CARDS_JS, CHAT_JS, BATCH_JS):
            if not path.is_file():
                raise unittest.SkipTest(f"前端文件缺失：{path}")
        cls.cards = _read(CARDS_JS)
        cls.chat = _read(CHAT_JS)
        cls.batch = _read(BATCH_JS)

    def test_cards_defines_and_exports_read_sse_stream(self):
        """cards.js 里有唯一实现，`window.ChatCards` 导出 readSseStream。"""
        definition = _function_definition(self.cards, "readSseStream")
        self.assertTrue(definition, "cards.js 没有 readSseStream 实现")
        self.assertRegex(definition, r"function\s+readSseStream\s*\(\s*resp\s*,\s*handlers\s*\)",
                         "readSseStream 的签名应为 (resp, handlers)（契约 §5）")
        self.assertIn("async function readSseStream", self.cards,
                      "readSseStream 应返回 Promise（契约：返回 Promise，正常/异常都终止）")
        body = _function_body(self.cards, "readSseStream")
        self.assertTrue(body, "解析不到 readSseStream 函数体")
        for marker in ("_frame", "_error", "parseSseFrame", "new TextDecoder()"):
            self.assertIn(marker, body if marker != "parseSseFrame" else self.cards,
                          f"共享读流缺少契约要素：{marker}")
        tail = self.cards.split("window.ChatCards")[-1]
        self.assertIn("readSseStream,", tail,
                      "window.ChatCards 导出名单里没有 readSseStream：batch.js 取到的仍是 undefined")

    def test_only_one_reader_implementation_in_frontend(self):
        """全前端只有 cards.js 一份 parseFrame/readSseStream（禁第二份重复实现）。"""
        for name, source in (("cards.js", self.cards), ("chat.js", self.chat), ("batch.js", self.batch)):
            reader_defs = re.findall(r"function\s+readSseStream\s*\(", source)
            expect = ["function readSseStream("] if name == "cards.js" else []
            self.assertEqual(reader_defs, expect,
                             f"{name} 的 readSseStream 定义数不对（N8：只允许 cards.js 一份）")
        # chat.js 的私有 parseFrame 必须随私有读流一起删除（否则就是两份拆帧逻辑）
        self.assertNotRegex(self.chat, r"function\s+parseFrame\s*\(",
                            "chat.js 仍保留私有 parseFrame：分帧实现又变成两份")
        self.assertNotIn("function parseSseFrame", self.chat,
                         "chat.js 不该有第二份拆帧实现")
        self.assertNotIn("function parseSseFrame", self.batch,
                         "batch.js 不该有第二份拆帧实现")

    def test_chat_js_uses_shared_reader_as_dispatcher(self):
        """chat.js 删除私有实现，把 SSE_HANDLERS 作为 handlers 传给共用实现。"""
        handlers = _sse_handler_block(self.chat)
        self.assertTrue(handlers, "chat.js 缺少 SSE_HANDLERS 映射（应保留为 dispatcher）")
        for event in ("meta", "status", "tool_start", "scan", "progress",
                      "card", "narrative", "tool_end", "done", "error"):
            self.assertRegex(handlers, rf"\b{event}:\s*on",
                             f"chat.js 的 SSE_HANDLERS 丢了事件：{event}")
        self.assertIn("window.ChatCards.readSseStream(resp, SSE_HANDLERS)", self.chat,
                      "chat.js 没有把 SSE_HANDLERS 传给 cards.js 的共用实现")
        send_body = _function_body(self.chat, "sendMessage")
        self.assertTrue(send_body, "chat.js 里没有 sendMessage")
        self.assertIn("window.ChatCards.readSseStream(resp, SSE_HANDLERS)", send_body,
                      "sendMessage 没有走共用读流")
        self.assertIn('typeof window.ChatCards.readSseStream !== "function"', send_body,
                      "sendMessage 缺少共享组件缺席时的可诊断错误（不能裸调抛 TypeError）")

    def test_batch_js_uses_shared_reader(self):
        """batch.js 直接复用 cards.js 的 readSseStream（含批次七个事件处理器）。"""
        self.assertIn("const readSseStream = cards.readSseStream;", self.batch,
                      "batch.js 没有复用 cards.readSseStream（它曾因导出缺失必然 TypeError）")
        stream_body = _function_body(self.batch, "consumeStream")
        self.assertTrue(stream_body, "batch.js 里没有 consumeStream")
        self.assertIn("await readSseStream(resp, {", stream_body,
                      "batch.js 的 consumeStream 没有调用共享读流")
        for event in ("meta", "status", "progress", "card", "narrative", "done", "error"):
            self.assertRegex(stream_body, rf"\b{event}:\s*onStream",
                             f"batch.js 的 SSE 处理器缺少事件：{event}")
        self.assertIn('typeof readSseStream !== "function"', stream_body,
                      "batch.js 缺少共享组件缺席时的可诊断错误（防 TypeError 落「提交失败」）")
        # 批次面板完整链路：POST /api/batch 202 → 读流 → 卡片 → 刷新详情/列表
        start_body = _function_body(self.batch, "startBatch")
        self.assertTrue(start_body, "batch.js 里没有 startBatch")
        self.assertIn("await consumeStream(id)", start_body,
                      "startBatch 没有接上 SSE 消费：批次只会建出来、进度/卡片/完成全没有")
        self.assertIn('showProgress("批次已创建，等待首条进度…", 0)', start_body,
                      "批次创建后没有进入流式进度状态")

    def test_shared_helpers_used_by_batch_and_monitor_are_exported(self):
        """batch.js / monitor.js 依赖的其余共享导出齐全（缺一个面板就残缺）。"""
        tail = self.cards.split("window.ChatCards")[-1]
        for export in ("readSseStream,", "startProfilesPoll,", "BATCH_ITEM_STATUS,", "MONITOR_STATUS,"):
            self.assertIn(export, tail, f"window.ChatCards 导出名单缺少 {export}")
        self.assertIn("function startProfilesPoll(", self.cards,
                      "cards.js 缺少 startProfilesPoll（档案快照就绪前的显隐轮询）")
        poll_body = _function_body(self.cards, "startProfilesPoll")
        self.assertIn("PROFILES_POLL_INTERVAL_MS", self.cards)
        self.assertIn("PROFILES_POLL_MAX_TICKS", self.cards)
        self.assertRegex(self.cards, r"PROFILES_POLL_MAX_TICKS\s*=\s*40",
                         "档案轮询上限应为 40 tick（batch.js/monitor.js 注释锁定的口径）")
        self.assertRegex(self.cards, r"PROFILES_POLL_INTERVAL_MS\s*=\s*250",
                         "档案轮询间隔应为 250ms（batch.js/monitor.js 注释锁定的口径）")
        self.assertIn("clearInterval(handle)", poll_body,
                      "startProfilesPoll 到点/就绪后没有停表：会一直轮询下去")
        self.assertIn("cards.BATCH_ITEM_STATUS", self.batch,
                      "batch.js 应复用 cards.js 的 BATCH_ITEM_STATUS（状态徽章口径单一来源）")
        self.assertIn("cards.startProfilesPoll", self.batch,
                      "batch.js 应复用 cards.js 的 startProfilesPoll（首屏快照就绪后显隐）")
        self.assertIn("window.ChatCards.MONITOR_STATUS", _read(MONITOR_JS),
                      "monitor.js 应复用 cards.js 的 MONITOR_STATUS")
        # 脚本顺序锁：cards.js 必须先于 chat.js / batch.js 执行，别名在 IIFE 求值时才就绪
        html = _read(INDEX_HTML)
        self.assertLess(html.index('src="static/cards.js"'), html.index('src="static/chat.js"'),
                        "index.html 里 cards.js 必须早于 chat.js")
        self.assertLess(html.index('src="static/cards.js"'), html.index('src="static/batch.js"'),
                        "index.html 里 cards.js 必须早于 batch.js")


class SseReaderFramingTest(unittest.TestCase):
    """跨 chunk 分帧/终止语义：JS 结构锚点 + 同构模拟。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cards = _read(CARDS_JS)
        cls.body = _function_body(cls.cards, "readSseStream")
        if not cls.body:
            raise unittest.SkipTest("cards.js 里没有 readSseStream")

    def test_reader_keeps_buffer_across_chunks(self):
        """缓冲区拼接后再切帧：帧/空行/JSON 被 chunk 切开也不丢不重。"""
        body = self.body
        for marker in (
            "buf += decoder.decode(step.value, { stream: true })",
            'const SSE_FRAME_SEP = "\\n\\n";',
            "buf.indexOf(SSE_FRAME_SEP)",
            "buf = buf.slice(idx + SSE_FRAME_SEP.length)",
            "buf += decoder.decode()",
            "if (buf.trim()) dispatch(buf)",
        ):
            self.assertIn(marker, body if marker != 'const SSE_FRAME_SEP = "\\n\\n";' else self.cards,
                          f"共享读流缺少跨 chunk 分帧要素：{marker}")
        # CRLF 兼容（服务端换行风格变化不能把整条流吞掉）
        self.assertIn('buf.replace(/\\r\\n/g, "\\n")', body,
                      "缺少 CRLF 归一化：CRLF 服务端会让分帧永远找不到 \\n\\n")
        # 分发按事件名；`_frame` 与命名处理器都在（契约 §5）
        self.assertIn("const fn = map[evt.event]", body,
                      "没有按事件名分发 handlers")
        self.assertIn("if (onFrame) onFrame(evt)", body, "缺少 _frame 钩子调用")
        self.assertIn("onStreamError(err)", body, "缺少 _error 钩子调用")

    def test_reader_terminates_on_normal_and_error_paths(self):
        """正常读完 resolve、异常 reject 并释放：两条路径都不悬挂（契约 §5）。"""
        body = self.body
        for marker in ("while (true)", "if (step.done) break", "finally {",
                       "reader.releaseLock()", "await reader.cancel()", "throw err"):
            self.assertIn(marker, body, f"读流终止路径缺少：{marker}")
        self.assertIn("catch (err)", body, "读流没有 catch：异常会绕过清理")
        # 异常先取消底层流再抛给调用方（chat/batch 的 AbortError 语义不变）；
        # 函数前面还有一处参数校验用的 throw err，所以按最后一次出现比较
        self.assertLess(body.rindex("await reader.cancel()"), body.rindex("throw err"),
                        "异常路径应先取消底层流，再把错误抛给调用方")
        self.assertIn("try { onStreamError(err); } catch (hookErr)",
                      body.replace("if (onStreamError) { ", ""),
                      "_error 钩子自身异常不能吞掉主错误")

    def test_framing_simulation_survives_every_two_chunk_split(self):
        """穷举两段切分点：每个位置切开都必须还原出同样的事件序列。"""
        expected, _ = _mirror_read_sse_stream([SSE_SAMPLE])
        self.assertEqual([e["event"] for e in expected], ["meta", "status", "narrative", "done"])
        for cut in range(len(SSE_SAMPLE) + 1):
            frames, _ = _mirror_read_sse_stream([SSE_SAMPLE[:cut], SSE_SAMPLE[cut:]])
            self.assertEqual(frames, expected, f"从第 {cut} 个字符切开后事件序列变了")

    def test_framing_simulation_crlf_and_tail_without_blank_line(self):
        """CRLF 分帧 + 末尾没有空行的帧（换成 CRLF 后同样还原）。"""
        crlf = SSE_SAMPLE.replace("\n", "\r\n")
        for cut in range(0, len(crlf) + 1):
            frames, _ = _mirror_read_sse_stream([crlf[:cut], crlf[cut:]])
            self.assertEqual([e["event"] for e in frames], ["meta", "status", "narrative", "done"],
                             f"CRLF 流从第 {cut} 个字符切开后事件序列变了")
        tail_only = 'event: done\ndata: {"cost": {"requests": 1}}'   # 没有结尾空行
        frames, _ = _mirror_read_sse_stream([tail_only])
        self.assertEqual(len(frames), 1, "流尾没有空行收尾时最后一帧被丢了")
        self.assertEqual(frames[0]["event"], "done")
        # 纯空白残余不应造出事件
        frames, _ = _mirror_read_sse_stream(['event: done\ndata: {}\n\n  \n'])
        self.assertEqual(len(frames), 1)

    def test_simulation_dispatch_contract(self):
        """分发契约：事件名命中才调；`_frame` 每帧一次；坏 JSON 帧整帧丢弃。"""
        seen_hooks = []
        seen_done = []

        def on_frame(evt):
            seen_hooks.append(evt["event"])

        def on_done(data):
            seen_done.append(data)

        frames, dispatched = _mirror_read_sse_stream(
            [SSE_SAMPLE + 'event: unknown_event\ndata: {"x": 1}\n\n'
             'event: broken\ndata: {"half":\n\n'],
            {"_frame": on_frame, "done": on_done},
        )
        self.assertEqual(seen_hooks, ["meta", "status", "narrative", "done", "unknown_event"],
                         "_frame 应在每个解析成功的帧上调用一次（坏 JSON 帧不算）")
        self.assertEqual(seen_done, [{"cost": {"requests": 2, "tokens": 128}}],
                         "done 处理器拿到的 data 应是 JSON 反序列化后的对象")
        self.assertEqual([name for name, _ in dispatched], ["done"],
                         "未知事件名不应调用处理器，但仍应出现在 _frame 钩子里")


# ---------------------------------------------------------------------------
# N9 上传乱序保护的同构模拟（对应 batch.js uploadFile 的序号/身份校验）
# ---------------------------------------------------------------------------
class _MirrorUpload:
    """batch.js 上传状态 + 响应接纳逻辑的 Python 镜像（只镜像判定，不镜像网络）。"""

    def __init__(self):
        self.fileItems = None
        self.uploadSeq = 0
        self.uploadName = None

    def select(self, name):
        self.uploadSeq += 1
        self.uploadName = name
        self.fileItems = None
        return self.uploadSeq, name

    def reset_drafts(self):
        """切换档案：作废在途请求（batch.js resetDrafts：seq += 1、name = null）。"""
        self.uploadSeq += 1
        self.uploadName = None
        self.fileItems = None

    def is_current(self, seq, name) -> bool:
        return seq == self.uploadSeq and name == self.uploadName

    def apply_response(self, seq, name, items):
        if not self.is_current(seq, name):
            return False
        self.fileItems = items
        return True


class UploadOutOfOrderTest(unittest.TestCase):
    """N9：上传解析响应乱序不得覆盖当前所选文件。"""

    @classmethod
    def setUpClass(cls) -> None:
        if not BATCH_JS.is_file():
            raise unittest.SkipTest(f"前端文件缺失：{BATCH_JS}")
        cls.batch = _read(BATCH_JS)
        cls.upload_body = _function_body(cls.batch, "uploadFile")
        if not cls.upload_body:
            raise unittest.SkipTest("batch.js 里没有 uploadFile")

    def test_batch_state_has_upload_identity_fields(self):
        """state 里有请求序号与文件名身份（N9 的两个字段）。"""
        start = self.batch.find("const state = {")
        state_block = self.batch[start:self.batch.find("\n  };", start)]
        self.assertIn("uploadSeq: 0", state_block, "state 缺少 uploadSeq（N9 请求序号）")
        self.assertIn("uploadName: null", state_block, "state 缺少 uploadName（N9 文件名身份）")
        self.assertIn("uploadController: null", state_block,
                      "state 缺少 uploadController（BUG-16 在途上传取消句柄）")
        self.assertIn("generation: 0", state_block, "state 缺少 generation（BUG-17 档案代次）")

    def test_upload_file_checks_identity_before_writing_state(self):
        """上传响应写 state.fileItems / 提示之前，先过序号+文件名身份校验。"""
        body = self.upload_body
        self.assertIn("++state.uploadSeq", body, "uploadFile 没有自增请求序号")
        self.assertRegex(body, r"const\s+name\s*=\s*file\s*\?",
                         "uploadFile 没有取本次上传的文件名身份")
        self.assertIn("state.uploadName =", body, "uploadFile 没有记录当前所选文件名")
        self.assertIn("isCurrentUpload(seq, name)", body,
                      "uploadFile 没有用序号+文件名判断响应是否仍属于当前选择")
        # 顺序：先校验身份，再写 state.fileItems / 成功提示（倒置就又会覆盖新选择）
        _assert_before(self, body, "isCurrentUpload(seq, name)", "state.fileItems = items",
                       "必须校验通过（序号+文件名仍匹配）后才能写 fileItems")
        _assert_before(self, body, "isCurrentUpload(seq, name)", "hint.textContent = `${count} 条",
                       "必须校验通过后才能写成功提示")
        # 取消/换档案时 abort（BUG-16），且 AbortError 不写失败提示
        self.assertIn("new AbortController()", body, "上传没有 AbortController（旧请求无法断开）")
        self.assertIn("signal: controller.signal", body, "上传 fetch 没有接取消信号")
        self.assertIn('err.name === "AbortError"', body, "上传没有区分主动取消与真实失败")

    def test_reset_drafts_clears_text_url_file_and_file_input(self):
        """BUG-16：换档案清空文本、URL、文件解析结果与 file input。"""
        body = _function_body(self.batch, "resetDrafts")
        self.assertTrue(body, "batch.js 没有 resetDrafts（切档案清草稿）")
        for marker in ('$("#batchTextInput")', '$("#batchUrlInput")', '$("#batchFileInput")',
                       "state.fileItems = null", "state.uploadSeq += 1", "state.uploadName = null",
                       "DEFAULT_FILE_HINT"):
            self.assertIn(marker, body, f"resetDrafts 缺少清空项：{marker}")
        self.assertIn("file.value = \"\"", body,
                      "resetDrafts 没有清空 file input（同一文件重选不再触发 change）")

    def test_upload_out_of_order_simulation(self):
        """模拟：先选 A（慢）再选 B（快），A 的旧响应回来不得覆盖 B。"""
        model = _MirrorUpload()
        seq_a, name_a = model.select("a.txt")
        seq_b, name_b = model.select("b.txt")
        self.assertTrue(model.apply_response(seq_b, name_b, ["B1", "B2"]))
        self.assertEqual(model.fileItems, ["B1", "B2"])
        self.assertFalse(model.apply_response(seq_a, name_a, ["A-old"]),
                         "旧文件 A 的慢响应应被身份校验拒绝")
        self.assertEqual(model.fileItems, ["B1", "B2"],
                         "旧响应覆盖了当前所选文件 B 的解析结果（N9 回归）")
        # 换文件后旧响应即使名次更晚也不写提示（镜像 catch 分支的同一校验）
        self.assertFalse(model.apply_response(seq_a, name_a, None))
        # 同一文件名重选：靠请求序号区分（文件名相同也不能接纳旧请求）
        seq_a2, name_a2 = model.select("a.txt")
        self.assertFalse(model.apply_response(seq_a, name_a, ["stale"]),
                         "同名重选时旧请求应被请求序号拒绝")
        self.assertTrue(model.apply_response(seq_a2, name_a2, ["fresh"]))
        self.assertEqual(model.fileItems, ["fresh"])

    def test_profile_switch_invalidates_inflight_upload(self):
        """BUG-16/17：换档案作废在途上传，旧响应回来即丢弃。"""
        model = _MirrorUpload()
        seq, name = model.select("secret.txt")
        model.reset_drafts()
        self.assertFalse(model.apply_response(seq, name, ["A 区材料"]),
                         "切换档案后旧上传响应仍被接纳：材料正文会串到新档案")
        self.assertIsNone(model.fileItems)


# ---------------------------------------------------------------------------
# BUG-16/17：跨 profile 草稿与迟到响应隔离（chat.js 与 batch.js 都断言）
# ---------------------------------------------------------------------------
class _MirrorProfileGeneration:
    """列表/详情响应接纳逻辑的 Python 镜像（对应 JS 的 `if (gen !== generation) return;`）。"""

    def __init__(self):
        self.generation = 0
        self.sessions = []
        self.dossiers = []

    def switch_profile(self):
        self.generation += 1

    def apply_sessions(self, gen, sessions) -> bool:
        if gen != self.generation:
            return False
        self.sessions = sessions
        return True

    def apply_dossiers(self, gen, dossiers) -> bool:
        if gen != self.generation:
            return False
        self.dossiers = dossiers
        return True


class ProfileSwitchIsolationTest(unittest.TestCase):
    """BUG-16/17：切工作区清草稿 + 丢弃旧档案迟到响应。"""

    @classmethod
    def setUpClass(cls) -> None:
        for path in (CARDS_JS, CHAT_JS, BATCH_JS):
            if not path.is_file():
                raise unittest.SkipTest(f"前端文件缺失：{path}")
        cls.chat = _read(CHAT_JS)
        cls.batch = _read(BATCH_JS)

    # ---- chat.js ----
    def test_chat_profile_switch_resets_draft_and_aborts_old_turn(self):
        """chat.js：切档清空 composer 文本/算热度输入，旧轮次立即 abort。"""
        self.assertIn("let profileGeneration = 0;", self.chat,
                      "chat.js 缺少 profileGeneration（BUG-17 代次）")
        body = _function_body(self.chat, "onProfileChanged")
        self.assertTrue(body, "chat.js 里没有 onProfileChanged")
        self.assertIn("profileGeneration += 1", body, "切档没有推进代次：旧响应无从校验")
        self.assertIn("activeController.abort()", body,
                      "切档没有断开旧轮次的流：旧档案事件会继续往新视图追加")
        self.assertIn("resetComposerDraft()", body, "切档没有清空 composer 草稿（BUG-16）")
        self.assertIn("currentSessionId = null", body, "切档没有丢弃当前会话 id")
        draft = _function_body(self.chat, "resetComposerDraft")
        self.assertTrue(draft, "chat.js 没有 resetComposerDraft")
        for marker in ('$("#chatInput")', 'input.value = ""', "updateCharCount()",
                       "resetHeatInputs()"):
            self.assertIn(marker, draft, f"resetComposerDraft 缺少：{marker}")

    def test_chat_stale_responses_dropped_by_generation(self):
        """chat.js：会话/档案/消息/提醒/详情请求回来时比对代次，不写新视图。"""
        for fn in ("loadSessions", "loadDossiers", "toggleDossierDetail",
                   "newSession", "renameSession"):
            body = _function_body(self.chat, fn)
            self.assertTrue(body, f"chat.js 里没有 {fn}")
            self.assertIn("const gen = profileGeneration", body,
                          f"{fn} 没有在请求前快照代次（BUG-17）")
            self.assertIn("gen !== profileGeneration", body,
                          f"{fn} 没有在响应后校验代次：旧档案的迟到响应会写进新视图")

        # 会话消息与提醒除 profile 代次外还有 sessionGeneration+SID 守卫，
        # 以覆盖同一工作区 A→B→A 时首个 A 请求的迟到回包。
        for fn in ("selectSession", "loadSessionReminders"):
            body = _function_body(self.chat, fn)
            self.assertTrue(body, f"chat.js 里没有 {fn}")
            self.assertIn("isCurrentSessionRequest", body,
                          f"{fn} 没有在响应/渲染前校验请求会话身份")
            self.assertIn("sessionGen", body,
                          f"{fn} 没有使用会话请求代次")
        reminders = _function_body(self.chat, "loadSessionReminders")
        self.assertIn("profileGen, sessionGen", reminders,
                      "提醒请求必须继承打开会话时的档案和会话代次")
        guard = _function_body(self.chat, "isCurrentSessionRequest")
        self.assertIn("profileGen === profileGeneration", guard)
        self.assertIn("sessionGen === sessionGeneration", guard)
        self.assertIn("Number(sid) === Number(currentSessionId)", guard)
        # sendMessage 的收尾同样要认代次：旧档案的中止/失败不弹到新视图
        send = _function_body(self.chat, "sendMessage")
        self.assertIn("gen !== profileGeneration", send,
                      "sendMessage 没有代次校验：切档后旧轮次的错误提示/列表刷新会串档")
        self.assertIn("if (activeController === controller) activeController = null;", send,
                      "sendMessage 收尾应按控制器身份清空，避免清掉新档案的请求句柄")

    def test_chat_lists_do_not_write_before_generation_check(self):
        """写入顺序：先校验代次，再改 DOM（倒置就等于没防）。"""
        for fn, write in (("loadSessions", '$("#chatSessionList")'),
                          ("loadDossiers", '$("#chatDossierCount")')):
            body = _function_body(self.chat, fn)
            _assert_before(self, body, "if (gen !== profileGeneration) return;", write,
                           f"{fn} 在代次校验之前就写了 DOM")

    # ---- batch.js ----
    def test_batch_profile_switch_clears_drafts_and_aborts(self):
        """batch.js：切档推进代次、断开在途上传/流、清草稿与旧列表。"""
        self.assertIn("generation: 0", self.batch, "batch.js 缺少 generation（BUG-17 代次）")
        body = _function_body(self.batch, "onProfileChanged")
        self.assertTrue(body, "batch.js 里没有 onProfileChanged")
        for marker in ("state.generation += 1", "cancelUpload()", "abortRun()",
                       "resetDrafts()", "clearDetail()", "state.batches = []",
                       "renderList()"):
            self.assertIn(marker, body, f"batch.js 切档缺少：{marker}")
        # 先推进代次/断开请求，再清草稿（顺序倒了会先清后写）
        _assert_before(self, body, "state.generation += 1", "resetDrafts()",
                       "batch.js 应先推进代次再清草稿")
        _assert_before(self, body, "cancelUpload()", "resetDrafts()",
                       "batch.js 应先断开在途上传再清草稿状态")

    def test_batch_stale_list_and_detail_responses_dropped(self):
        """batch.js：批次列表/详情请求回来时比对代次。"""
        for fn in ("reload", "loadBatch"):
            body = _function_body(self.batch, fn)
            self.assertTrue(body, f"batch.js 里没有 {fn}")
            self.assertIn("const gen = state.generation", body,
                          f"{fn} 没有在请求前快照档案代次")
            self.assertIn("gen !== state.generation", body,
                          f"{fn} 没有在响应后校验档案代次（旧档案列表/详情会串档）")
        start = _function_body(self.batch, "startBatch")
        self.assertIn("gen !== state.generation", start,
                      "startBatch 没有代次校验：切档后旧批次的失败会弹到新视图")

    def test_generation_simulation_drops_late_responses(self):
        """模拟：A 区请求在切到 B 区后返回，不得写 B 区列表。"""
        model = _MirrorProfileGeneration()
        gen_a = model.generation
        model.switch_profile()
        gen_b = model.generation
        self.assertTrue(model.apply_sessions(gen_b, [{"id": 2, "profile": "B"}]))
        self.assertFalse(model.apply_sessions(gen_a, [{"id": 1, "profile": "A"}]),
                         "A 区的迟到会话列表覆盖了 B 区")
        self.assertEqual(model.sessions, [{"id": 2, "profile": "B"}])
        self.assertTrue(model.apply_dossiers(gen_b, [{"id": 20}]))
        self.assertFalse(model.apply_dossiers(gen_a, [{"id": 10}]),
                         "A 区的迟到档案列表覆盖了 B 区")
        self.assertEqual(model.dossiers, [{"id": 20}])
        # 连续切两次：只有最新代次的响应被接纳
        model.switch_profile()
        gen_c = model.generation
        self.assertFalse(model.apply_sessions(gen_b, [{"id": 3, "profile": "B2"}]))
        self.assertTrue(model.apply_sessions(gen_c, [{"id": 4, "profile": "C"}]))


class BatchPanelFlowTest(unittest.TestCase):
    """N8 端到端链路（静态 + 同构模拟）：创建（POST 202）→ 流式进度 → 卡片 → 完成。"""

    BATCH_STREAM = (
        'event: meta\ndata: {"batch_id": 12}\n\n'
        'event: status\ndata: {"stage": "running"}\n\n'
        'event: progress\ndata: {"done": 0, "total": 2, "position": 0, "status": "running"}\n\n'
        'event: progress\ndata: {"done": 2, "total": 2, "position": 1, "status": "ok"}\n\n'
        'event: card\ndata: {"card_type": "batch_summary", "batch_id": 12, "total": 2, "ok": 2}\n\n'
        'event: narrative\ndata: {"delta": "本批共 2 条"}\n\n'
        'event: done\ndata: {"cost": {"requests": 2, "tokens": 10}}\n\n'
    )

    @classmethod
    def setUpClass(cls) -> None:
        if not BATCH_JS.is_file():
            raise unittest.SkipTest(f"前端文件缺失：{BATCH_JS}")
        cls.batch = _read(BATCH_JS)
        cls.start_body = _function_body(cls.batch, "startBatch")
        cls.stream_body = _function_body(cls.batch, "consumeStream")

    def test_202_response_enters_stream_not_failure_branch(self):
        """POST /api/batch 的 2xx（202）响应要进流式消费，而不是落「提交失败」。"""
        for marker in ("const resp = await fetch(API.batches", "if (!resp.ok) throw",
                       "data.batch.id", "await consumeStream(id)"):
            self.assertIn(marker, self.start_body,
                          f"startBatch 缺少 202→读流链路要素：{marker}")
        # 连接失败（非 2xx）仍走 error 分支；readSseStream 缺导出才是 TypeError 来源，
        # 上面 SseReaderOwnershipTest 已锁它必须存在且被复用。
        self.assertIn("提交失败", self.start_body,
                      "startBatch 应保留真实的失败提示（只对真正的 HTTP/连接错误）")

    def test_handler_chain_covers_create_progress_card_done(self):
        """批次事件链：progress 写进度/条目状态，card 挂卡片，done 刷新详情。"""
        for handler, must in (
            ("onStreamProgress", "showProgress("),
            ("onStreamProgress", "syncItemStatus("),
            ("onStreamCard", "window.ChatCards.mountCard(slot, card)"),
            ("onStreamNarrative", "box.appendChild(document.createTextNode(delta))"),
            ("onStreamDone", "showProgress(`批次完成"),
            ("onStreamDone", "loadBatch(state.activeBatchId, true)"),
            ("onStreamError", "批次出错："),
        ):
            body = _function_body(self.batch, handler)
            self.assertTrue(body, f"batch.js 里没有 {handler}")
            self.assertIn(must, body, f"{handler} 缺少关键动作：{must}")

    def test_batch_stream_simulation_reaches_done_in_order(self):
        """同构模拟后端批次流：事件分发顺序 = 创建 → 进度 → 卡片 → 完成。"""
        calls = []

        def on_progress(d):
            calls.append(("progress", d.get("done"), d.get("status")))

        def on_card(d):
            calls.append(("card", d.get("card_type")))

        def on_narrative(d):
            calls.append(("narrative", d.get("delta")))

        def on_done(d):
            calls.append(("done", d.get("cost", {}).get("requests")))

        frames, dispatched = _mirror_read_sse_stream(
            [self.BATCH_STREAM],
            {"progress": on_progress, "card": on_card,
             "narrative": on_narrative, "done": on_done},
        )
        self.assertEqual([c[0] for c in calls],
                         ["progress", "progress", "card", "narrative", "done"],
                         "批次流的事件顺序不对：卡片必须在叙述前、done 必须最后")
        self.assertEqual(calls[1][1:], (2, "ok"))
        self.assertEqual(calls[2], ("card", "batch_summary"))
        self.assertEqual(calls[-1], ("done", 2))
        # 跨 chunk 切开同样成立（流可能被浏览器分块交付）
        for cut in (5, 17, 40, len(self.BATCH_STREAM) // 2):
            calls.clear()
            _mirror_read_sse_stream(
                [self.BATCH_STREAM[:cut], self.BATCH_STREAM[cut:]],
                {"progress": on_progress, "card": on_card,
                 "narrative": on_narrative, "done": on_done},
            )
            self.assertEqual([c[0] for c in calls],
                             ["progress", "progress", "card", "narrative", "done"],
                             f"从第 {cut} 个字符切开后批次事件顺序变了")


if __name__ == "__main__":
    unittest.main(verbosity=2)
