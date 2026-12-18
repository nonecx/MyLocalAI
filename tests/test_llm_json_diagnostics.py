# -*- coding: utf-8 -*-
"""chat_json 的 reasoning 开关与解析失败诊断（巡查 P0，全程离线打桩，零网络零配额）。

契约（.tmp/p0p1-contract.md §1）：
  - 默认 `chat_json`（enable_thinking=False、extra_params=None）不应用模型注册表的
    reasoning 参数：即使注册表给当前模型配了 reasoning_effort=high，请求也不带它；
    支持关闭思维链的提供方仍只带 chat_template_kwargs.enable_thinking=False。
  - enable_thinking=True 时按注册表发送 reasoning 参数；显式 extra_params 原样透传。
  - 解析失败保留前缀"模型返回无法解析的JSON"，并追加：
      finish_reason=length 且有正文 → （finish_reason=length，输出疑似被截断，content_len=N）
      stop 且仅 reasoning         → （仅返回思考内容，无正文）
    例外：finish_reason=length 且正文为空、只有 reasoning 时不算解析失败，直接按预算
    耗尽报错"模型输出预算耗尽，仅返回思考过程"（mainline 10fe1a8 的行为），meta 仍记
    reasoning_only=True / finish_reason=length 供排障。
  - `last_completion_meta()` 返回线程本地的最近一次真实响应诊断：
    {finish_reason, content_len, reasoning_only, usage}。

隔离手法同 tests/test_llm_resilience.py：模型注册表路径指向不存在的位置、上游全部用
进程内假客户端（monkeypatch create_client），隐私偏好显式授权，绝不发真实请求。
运行（worktree 根目录下）：
    $env:PYTHONPATH='<worktree>\\src'
    <venv>\\Scripts\\python.exe -X utf8 -m unittest tests.test_llm_json_diagnostics -v
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.llm import llm_cache  # noqa: E402
from mylocalai.llm import llm_client  # noqa: E402
from mylocalai.llm import model_registry  # noqa: E402

#: 模拟实际故障配置 new2/deepseek-flash：注册表开启 high 档 reasoning_effort。
REGISTRY_REASONING = {"param": "reasoning_effort", "api_value": "high"}

TRUNCATED_CONTENT = '{"title": "本轮巡查", "items": [1, 2'
REASONING_ONLY_TEXT = "让我先梳理一下这些条目的风险，再决定怎么输出……"

BLANK_META = {
    "finish_reason": None,
    "content_len": 0,
    "reasoning_only": False,
    "usage": {},
}


def _allow_external(*providers: str):
    """测试用偏好快照：显式授权给定提供方（生产默认 fail-closed，不读本机偏好文件）。"""
    from mylocalai.core.privacy import PrivacyPreferences
    return PrivacyPreferences({
        "schema_version": 1,
        "save_enabled": {"results": False, "raw_input": False, "external_cache": False},
        "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
        "external_processing_enabled": True,
        "external_processing_providers": list(providers),
    })


class _FakeMessage:
    """假的响应 message：content 之外还能给出 reasoning_content（走 model_dump 形状）。"""

    def __init__(self, content, reasoning=""):
        self.content = content
        self._reasoning = reasoning

    def model_dump(self):
        return {"reasoning_content": self._reasoning or ""}


class _FakeUsage:
    """假的 usage：默认走 OpenAI 兼容的 completion_tokens_details.reasoning_tokens。"""

    def __init__(self, completion_tokens=None, reasoning_tokens=None,
                 prompt_tokens=None, total_tokens=None, reasoning_style="details"):
        if completion_tokens is not None:
            self.completion_tokens = completion_tokens
        if prompt_tokens is not None:
            self.prompt_tokens = prompt_tokens
        if total_tokens is not None:
            self.total_tokens = total_tokens
        if reasoning_tokens is not None:
            if reasoning_style == "top":
                self.reasoning_tokens = reasoning_tokens
            else:
                self.completion_tokens_details = type(
                    "Details", (), {"reasoning_tokens": reasoning_tokens})()


class _FakeCompletion:
    """假的 chat.completions：记录每次 create 的 kwargs，可逐次改内容模拟不同响应。"""

    def __init__(self, content='{"ok": 1}', reasoning="", finish_reason="stop",
                 usage=None, error=None):
        self.content = content
        self.reasoning = reasoning
        self.finish_reason = finish_reason
        self.usage = usage
        self.error = error
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        msg = _FakeMessage(self.content, self.reasoning)
        choice = type("Choice", (), {"message": msg,
                                     "finish_reason": self.finish_reason})()
        return type("Resp", (), {"choices": [choice], "usage": self.usage})()


class _FakeClient:
    def __init__(self, completion):
        self.completions = completion
        self.chat = type("Chat", (), {"completions": completion})()


class _DiagnosticsTestCase(unittest.TestCase):
    """隔离真实注册表/密钥/缓存；假客户端 + 模拟注册表 reasoning=high。"""

    KEYS = ("LLM_PROVIDER", "LLM_FALLBACKS",
            "LONGCAT_API_KEY", "LONGCAT_BASE_URL", "LONGCAT_MODEL",
            "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL",
            "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")
    _ML_KEYS = ("MYLOCALAI_MODELS_PATH", "MYLOCALAI_MODEL_SECRETS_PATH")
    _ML_ISOLATED = {"MYLOCALAI_MODELS_PATH": "Z:/nonexistent/models.json",
                    "MYLOCALAI_MODEL_SECRETS_PATH": "Z:/nonexistent/secrets.json"}

    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in self.KEYS}
        for k in self.KEYS:
            os.environ.pop(k, None)
        self._saved_ml = {k: os.environ.get(k) for k in self._ML_KEYS}
        os.environ.update(self._ML_ISOLATED)
        os.environ["LLM_PROVIDER"] = "longcat"
        os.environ["LONGCAT_API_KEY"] = "sk-test-offline"
        llm_client.reset_cache()
        model_registry.reset_cache()
        llm_cache.clear()
        llm_client.reset_usage()
        llm_client.reset_empty_content_streak()
        llm_client._reset_completion_meta()

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for k, v in self._saved_ml.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        llm_client.reset_cache()
        model_registry.reset_cache()
        llm_cache.clear()
        llm_client.reset_usage()
        llm_client.reset_empty_content_streak()
        llm_client._reset_completion_meta()

    def _patched(self, completion, *, reasoning=REGISTRY_REASONING, supports_disable=False):
        """返回 ExitStack：主链假客户端 + 模拟模型注册表参数 + 隐私授权。"""
        client = _FakeClient(completion)
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(
            llm_client, "_model_params",
            return_value={"max_output_tokens": None, "reasoning": reasoning}))
        stack.enter_context(mock.patch.object(
            llm_client, "supports_thinking_disable", return_value=supports_disable))
        stack.enter_context(mock.patch.object(
            llm_client, "create_client", return_value=client))
        stack.enter_context(mock.patch.object(
            llm_client, "_client_for", return_value=None))
        stack.enter_context(mock.patch(
            "mylocalai.core.privacy.load_preferences",
            return_value=_allow_external("longcat")))
        return stack


class TestChatJsonReasoningPolicy(_DiagnosticsTestCase):
    """默认 chat_json 不再发送注册表 reasoning；只有开启思考或显式参数才发送。"""

    def test_default_chat_json_does_not_send_registry_reasoning(self):
        """提供方不支持关闭思维链（如 new2/deepseek-flash）：默认请求完全不带 extra_body。"""
        completion = _FakeCompletion(
            content='{"ok": true}', finish_reason="stop",
            usage=_FakeUsage(completion_tokens=12, reasoning_tokens=0, total_tokens=20))
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "默认不带 reasoning 探针")
        self.assertEqual((obj, err), ({"ok": True}, ""))
        self.assertEqual(len(completion.calls), 1)
        kwargs = completion.calls[0]
        self.assertNotIn("reasoning_effort", kwargs.get("extra_body") or {},
                         "默认 chat_json 不得再带注册表的 reasoning_effort=high")
        self.assertNotIn("extra_body", kwargs,
                         "既不关闭思考也不带推理档位时，请求不应多出 extra_body")

    def test_default_chat_json_with_thinking_disable_provider_sends_only_disable_flag(self):
        """支持关闭思维链的提供方：默认只带 enable_thinking=False，不带 reasoning 档位。"""
        completion = _FakeCompletion(content='{"ok": 1}', finish_reason="stop")
        with self._patched(completion, supports_disable=True):
            obj, err = llm_client.chat_json("sys", "默认关闭思考 探针")
        self.assertEqual((obj, err), ({"ok": 1}, ""))
        extra_body = completion.calls[0].get("extra_body")
        self.assertEqual(extra_body, {"chat_template_kwargs": {"enable_thinking": False}},
                         "仍应向支持方发送关闭思维链参数，但不得混入 reasoning_effort")

    def test_enable_thinking_true_sends_registry_reasoning(self):
        """显式 enable_thinking=True：按模型注册表发送 reasoning 档位。"""
        completion = _FakeCompletion(content='{"ok": 2}', finish_reason="stop")
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "开启思考 探针", enable_thinking=True)
        self.assertEqual((obj, err), ({"ok": 2}, ""))
        self.assertEqual(completion.calls[0].get("extra_body"),
                         {"reasoning_effort": "high"},
                         "enable_thinking=True 才按注册表发送 reasoning 档位")

    def test_enable_thinking_true_does_not_send_disable_flag(self):
        """enable_thinking=True 且提供方支持关闭思考：不得同时发关闭参数。"""
        completion = _FakeCompletion(content='{"ok": 3}', finish_reason="stop")
        with self._patched(completion, supports_disable=True):
            obj, err = llm_client.chat_json("sys", "开启思考 支持方探针", enable_thinking=True)
        self.assertEqual((obj, err), ({"ok": 3}, ""))
        self.assertEqual(completion.calls[0].get("extra_body"),
                         {"reasoning_effort": "high"})

    def test_explicit_extra_params_is_passed_through(self):
        """显式 extra_params：按调用方给的原样发送（即使 enable_thinking=False）。"""
        completion = _FakeCompletion(content='{"ok": 4}', finish_reason="stop")
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json(
                "sys", "显式 extra_params 探针",
                extra_params={"reasoning_effort": "low"})
        self.assertEqual((obj, err), ({"ok": 4}, ""))
        self.assertEqual(completion.calls[0].get("extra_body"),
                         {"reasoning_effort": "low"})

    def test_explicit_empty_extra_params_disables_registry_even_with_thinking_on(self):
        """显式 extra_params={} = 调用方已自行处理：即使 enable_thinking=True 也不推导。"""
        completion = _FakeCompletion(content='{"ok": 5}', finish_reason="stop")
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json(
                "sys", "显式空 extra_params 探针",
                enable_thinking=True, extra_params={})
        self.assertEqual((obj, err), ({"ok": 5}, ""))
        self.assertNotIn("extra_body", completion.calls[0],
                         "显式空 dict 不应回退到注册表 reasoning")

    def test_registry_reasoning_off_default_still_clean(self):
        """注册表未开启 reasoning：默认调用同样干净（回归保护）。"""
        completion = _FakeCompletion(content='{"ok": 6}', finish_reason="stop")
        with self._patched(completion, reasoning=None, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "注册表无 reasoning 探针")
        self.assertEqual((obj, err), ({"ok": 6}, ""))
        self.assertNotIn("extra_body", completion.calls[0])


class TestChatJsonDiagnostics(_DiagnosticsTestCase):
    """解析失败文案：finish_reason=length 截断 / stop 仅思考 / 正常 JSON / 泛化文案；
    length 且仅思考按预算耗尽归因。"""

    def test_finish_reason_length_error_reports_truncation(self):
        """finish_reason=length 的坏 JSON：错误含截断子串与 content_len，meta 记 usage。"""
        usage = _FakeUsage(completion_tokens=1200, reasoning_tokens=900,
                           prompt_tokens=260, total_tokens=1460)
        completion = _FakeCompletion(content=TRUNCATED_CONTENT,
                                     finish_reason="length", usage=usage)
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "截断诊断探针")
        self.assertIsNone(obj)
        self.assertTrue(err.startswith("模型返回无法解析的JSON"), err)
        self.assertEqual(
            err,
            "模型返回无法解析的JSON"
            f"（finish_reason=length，输出疑似被截断，content_len={len(TRUNCATED_CONTENT)}）")
        self.assertIn("finish_reason=length", err)
        self.assertIn("输出疑似被截断", err)
        meta = llm_client.last_completion_meta()
        self.assertEqual(meta["finish_reason"], "length")
        self.assertEqual(meta["content_len"], len(TRUNCATED_CONTENT))
        self.assertFalse(meta["reasoning_only"])
        self.assertEqual(meta["usage"]["completion_tokens"], 1200)
        self.assertEqual(meta["usage"]["reasoning_tokens"], 900)
        self.assertEqual(meta["usage"]["prompt_tokens"], 260)
        self.assertEqual(meta["usage"]["total_tokens"], 1460)

    def test_length_reasoning_only_is_budget_error_with_meta(self):
        """finish_reason=length 且只有 reasoning：按预算耗尽报错，不当正文也不报解析失败，
        meta 仍记 reasoning_only=True / finish_reason=length / usage 供排障。"""
        usage = _FakeUsage(completion_tokens=1200, reasoning_tokens=1200, total_tokens=1460)
        completion = _FakeCompletion(content="", reasoning=REASONING_ONLY_TEXT,
                                     finish_reason="length", usage=usage)
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "仅思考诊断探针")
        self.assertIsNone(obj)
        self.assertIn("模型输出预算耗尽", err)
        self.assertIn("仅返回思考过程", err)
        self.assertIn("finish_reason=length", err)
        self.assertNotIn("无法解析", err)
        meta = llm_client.last_completion_meta()
        self.assertTrue(meta["reasoning_only"])
        self.assertEqual(meta["content_len"], 0)
        self.assertEqual(meta["finish_reason"], "length",
                         "meta 保留上游真实 finish_reason 供进一步归类/排障")
        self.assertEqual(meta["usage"]["completion_tokens"], 1200)
        self.assertEqual(meta["usage"]["reasoning_tokens"], 1200)

    def test_reasoning_only_blank_content_also_recognized(self):
        """纯空白正文 + 思考内容：与空正文同口径（不把空白当正文）。"""
        completion = _FakeCompletion(content="   \n", reasoning=REASONING_ONLY_TEXT,
                                     finish_reason="stop")
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "空白正文仅思考探针")
        self.assertIsNone(obj)
        self.assertEqual(err, "模型返回无法解析的JSON（仅返回思考内容，无正文）")
        meta = llm_client.last_completion_meta()
        self.assertTrue(meta["reasoning_only"])
        self.assertEqual(meta["content_len"], 0,
                         "无正文时 content_len=0（空白不算正文）")

    def test_reasoning_only_with_json_like_thinking_is_still_rejected(self):
        """思考文本里碰巧有 JSON：也不算模型正文结果，仍按仅思考报错。"""
        completion = _FakeCompletion(content="", reasoning='{"ok": 1}',
                                     finish_reason="stop")
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "思考里藏 JSON 探针")
        self.assertIsNone(obj)
        self.assertEqual(err, "模型返回无法解析的JSON（仅返回思考内容，无正文）")

    def test_valid_json_succeeds_and_meta_recorded(self):
        """正常 JSON（含代码围栏）：成功返回对象，meta 记录 finish_reason/长度/usage。"""
        content = '```json\n{"ok": 1, "name": "正常"}\n```'
        usage = _FakeUsage(completion_tokens=42, reasoning_tokens=0,
                           prompt_tokens=10, total_tokens=52)
        completion = _FakeCompletion(content=content, finish_reason="stop", usage=usage)
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "正常 JSON 探针")
        self.assertEqual(err, "")
        self.assertEqual(obj, {"ok": 1, "name": "正常"})
        meta = llm_client.last_completion_meta()
        self.assertEqual(meta, {
            "finish_reason": "stop",
            "content_len": len(content),
            "reasoning_only": False,
            "usage": {"completion_tokens": 42, "reasoning_tokens": 0,
                      "prompt_tokens": 10, "total_tokens": 52},
        })

    def test_generic_unparseable_json_keeps_plain_message(self):
        """非截断、非仅思考的纯文本：保留原固定文案，不追加误导性诊断。"""
        completion = _FakeCompletion(content="这不是 JSON，只是普通说明文字",
                                     finish_reason="stop")
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "普通纯文本探针")
        self.assertIsNone(obj)
        self.assertEqual(err, "模型返回无法解析的JSON")
        meta = llm_client.last_completion_meta()
        self.assertEqual(meta["finish_reason"], "stop")
        self.assertFalse(meta["reasoning_only"])

    def test_usage_reasoning_tokens_top_level_fallback(self):
        """部分提供方把 reasoning_tokens 放 usage 顶层：也要能读到。"""
        usage = _FakeUsage(completion_tokens=300, reasoning_tokens=180,
                           total_tokens=500, reasoning_style="top")
        completion = _FakeCompletion(content='{"ok": 7}', finish_reason="stop", usage=usage)
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "顶层 reasoning_tokens 探针")
        self.assertEqual((obj, err), ({"ok": 7}, ""))
        self.assertEqual(llm_client.last_completion_meta()["usage"],
                         {"completion_tokens": 300, "reasoning_tokens": 180,
                          "total_tokens": 500})

    def test_cache_hit_does_not_inherit_stale_reasoning_only_meta(self):
        """先前一次仅思考报错留下的 meta 不得污染后续缓存命中（成功应照常返回）。"""
        completion = _FakeCompletion(content='{"ok": 1}', finish_reason="stop")
        with self._patched(completion, supports_disable=False):
            first, first_err = llm_client.chat_json("sys", "缓存命中探针")
            self.assertEqual((first, first_err), ({"ok": 1}, ""))

            completion.content = ""
            completion.reasoning = REASONING_ONLY_TEXT
            completion.finish_reason = "length"
            bad, bad_err = llm_client.chat_json("sys", "另一条会仅思考的探针")
            self.assertIsNone(bad)
            self.assertIn("模型输出预算耗尽", bad_err)
            self.assertIn("仅返回思考过程", bad_err)
            self.assertEqual(llm_client.last_completion_meta()["finish_reason"], "length")
            self.assertTrue(llm_client.last_completion_meta()["reasoning_only"])

            completion.content = '{"ok": 1}'
            completion.reasoning = ""
            completion.finish_reason = "stop"
            again, again_err = llm_client.chat_json("sys", "缓存命中探针")
        self.assertEqual((again, again_err), ({"ok": 1}, ""),
                         "缓存命中走不到真实响应：不得套用上一条仅思考的 meta 误报")
        self.assertEqual(len(completion.calls), 2,
                         "第三次应命中缓存，不发真实请求")


class TestCompletionMeta(_DiagnosticsTestCase):
    """last_completion_meta：线程本地、返回副本、无响应时为空白口径。"""

    def test_meta_is_thread_local_and_returned_as_copy(self):
        completion = _FakeCompletion(content=TRUNCATED_CONTENT, finish_reason="length")
        worker_result = {}

        def worker():
            worker_result["before"] = llm_client.last_completion_meta()
            worker_client = _FakeClient(_FakeCompletion(
                content='{"w": 1}', finish_reason="stop"))
            content, err = llm_client._chat_raw_once(
                worker_client, "sys", "worker text", 0.0, 128, True,
                "https://api.longcat.chat/openai/v1", "LongCat-2.5-Preview")
            worker_result["content"] = content
            worker_result["err"] = err
            worker_result["after"] = llm_client.last_completion_meta()

        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "线程本地探针")
            self.assertIsNone(obj)
            self.assertIn("finish_reason=length", err)
            main_meta = llm_client.last_completion_meta()
            self.assertEqual(main_meta["finish_reason"], "length")
            self.assertEqual(main_meta["usage"], {"completion_tokens": None,
                                                  "reasoning_tokens": None})

            # 返回的是副本：改它不影响内部记录
            main_meta["finish_reason"] = "tampered"
            main_meta["usage"]["completion_tokens"] = 999
            fresh = llm_client.last_completion_meta()
            self.assertEqual(fresh["finish_reason"], "length")
            self.assertIsNone(fresh["usage"]["completion_tokens"])

            # 工作线程从未调用过模型：meta 为空白口径，不继承主线程
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(timeout=10)
        self.assertEqual(worker_result.get("err"), "")
        self.assertEqual(worker_result.get("content"), '{"w": 1}')
        self.assertEqual(worker_result.get("before"), BLANK_META)
        self.assertEqual(worker_result["after"]["finish_reason"], "stop")
        self.assertEqual(worker_result["after"]["content_len"], len('{"w": 1}'))
        self.assertFalse(worker_result["after"]["reasoning_only"])
        # 工作线程的写入也不得覆盖主线程
        self.assertEqual(llm_client.last_completion_meta()["finish_reason"], "length")

    def test_meta_blank_before_any_completion(self):
        self.assertEqual(llm_client.last_completion_meta(), BLANK_META)

    def test_meta_blank_after_http_error_without_response(self):
        """HTTP 异常没有真实响应：meta 保持空白，不残留上一次调用的完成态。"""
        completion = _FakeCompletion(content='{"ok": 1}', finish_reason="stop")
        with self._patched(completion, supports_disable=False):
            obj, err = llm_client.chat_json("sys", "先成功一次探针")
            self.assertEqual((obj, err), ({"ok": 1}, ""))
            self.assertEqual(llm_client.last_completion_meta()["finish_reason"], "stop")

            completion.error = type("HttpishError", (Exception,), {"status_code": 500})(
                "primary 5xx")
            obj2, err2 = llm_client.chat_json("sys", "再 5xx 一次探针")
        self.assertIsNone(obj2)
        self.assertIn("API 调用失败", err2)
        self.assertEqual(llm_client.last_completion_meta(), BLANK_META)


if __name__ == "__main__":
    unittest.main(verbosity=2)
