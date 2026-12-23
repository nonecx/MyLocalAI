# -*- coding: utf-8 -*-
"""巡检编排测试（P4 + 报告阶段接线）：两阶段流程、预算封顶、去重、取消、降级、
隐私 fail-closed、报告阶段（platform.report）挂载/落库/降级。

全部离线：stub provider（不联网）+ stub agent（不调 LLM）+ stub 报告技能
（TestReportWiring 注入）+ 临时 SQLite 库。未注入报告技能的用例走真实
PatrolReport，其缺省 llm_fn 在测试隔离环境（模型注册表指向不存在路径）下
快速失败 → llm_status=unavailable，全程不联网。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.core.privacy import PrivacyPreferences  # noqa: E402
from mylocalai.dossier.service import DossierService  # noqa: E402
from mylocalai.dossier.store import DossierStore  # noqa: E402
from mylocalai.llm import llm_client, model_registry  # noqa: E402  测试隔离用（见 setUp）
from mylocalai.platform.candidates import FeedCandidate  # noqa: E402
from mylocalai.platform import runner as runner_mod  # noqa: E402
from mylocalai.platform.runner import PlatformRunner  # noqa: E402
from mylocalai.platform.sources import (PatrolSourceProvider,  # noqa: E402
                                        ProviderResult)
from mylocalai.platform.store import PlatformStore  # noqa: E402

TEST_RULES = {
    "enabled": True,
    "scan_interval_s": 900,
    "scan_deadline_s": 300,
    "max_queries_per_scan": 5,
    "max_candidates_per_query": 8,
    "screen": {"heat_screen_e": 40},
    "deep_verify": {"max_per_scan": 2, "deadline_s": 60},
    "dedup": {"fingerprint_threshold": 0.72},
    "risk": {
        "weights": {"heat": 0.4, "growth": 0.15, "breadth": 0.2, "rumor": 0.25},
        "breadth_full_sources": 10,
        "levels": {"suspect": 35, "high": 60, "urgent": 80},
        "floors": [],
    },
    "watch_queries": [],
    "rss_sources": [],
}

PREFS_ON = PrivacyPreferences({
    "schema_version": 1,
    "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
    "save_enabled": {"results": True, "raw_input": False, "external_cache": False},
    "external_processing_enabled": True,
    "external_processing_providers": ["public-search"],
})

PREFS_NO_SAVE = PrivacyPreferences({
    "schema_version": 1,
    "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
    "save_enabled": {"results": False, "raw_input": False, "external_cache": False},
    "external_processing_enabled": True,
    "external_processing_providers": ["public-search"],
})

PREFS_NO_EXTERNAL = PrivacyPreferences({
    "schema_version": 1,
    "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
    "save_enabled": {"results": True, "raw_input": False, "external_cache": False},
    "external_processing_enabled": False,
    "external_processing_providers": [],
})


class StubProvider:
    """可按查询词返回不同候选的 stub（热度是话题级：整批共享一个 E）。"""

    name = "stub"

    def __init__(self, candidates=None, by_query=None, degraded=False, error=""):
        self.candidates = candidates or []
        self.by_query = by_query or {}
        self.degraded = degraded
        self.error = error
        self.calls = 0

    def discover(self, query, k, query_id=None):
        self.calls += 1
        cands = self.by_query.get(query, self.candidates)
        return ProviderResult(candidates=cands[:max(1, int(k))],
                              degraded=self.degraded, error=self.error)


class StubAgent:
    """桩 RumorAgent：记录每次 analyze 的 text 与 domain_hints（透传断言用）。"""

    def __init__(self, label="疑似谣言", risk_score=62.0, raise_exc=False,
                 degraded_components=None, agent_error=""):
        self.label = label
        self.risk_score = risk_score
        self.raise_exc = raise_exc
        self.degraded_components = list(degraded_components or [])
        self.agent_error = agent_error
        self.funcs = {name: (lambda _text, n=name: {"component": n})
                      for name in ("emotion", "aggression", "logic")}
        self.on_component_done = None
        self.source_profile = {"example.org": {"refutes": 1}}
        self.calls = []          # [{"text", "domain_hints", "state"}]

    def analyze(self, text, cancel_check=None, state=None, domain_hints=None):
        marker_result = state.ensure("markers") if state is not None else None
        if state is not None:
            domain_hints = state.domain_hints
        self.calls.append({"text": text, "domain_hints": domain_hints,
                           "state": state, "marker_result": marker_result})
        if self.raise_exc:
            raise RuntimeError("引擎炸了")
        return {"label": self.label, "risk_score": self.risk_score,
                "degraded_components": self.degraded_components,
                "agent_error": self.agent_error,
                "evidence_book": {"entries": []}}


def _cand(title, url, tier="一般门户媒体", snippet=""):
    return FeedCandidate(title=title, url=url, snippet=snippet, domain=url.split("/")[2],
                         domain_tier=tier, published_at="2026-11-20")


class _RunnerTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.db = Path(self.tmp.name) / "dossier.db"
        self.addCleanup(self.tmp.cleanup)
        # 与真实模型注册表隔离：runner 的领域自动推断（domains.resolve_domain）在
        # 注册表有可用密钥时会真实调用 LLM（2026-11-22 用户配置真实模型后本组用例
        # 挂起 75s+ 的根因）。隔离后 llm 不可用 → 领域推断走 fail-soft 快速回落，
        # 与"无 key 时代"的用例前提一致。
        self._saved_ml = {k: os.environ.get(k) for k in
                          ("MYLOCALAI_MODELS_PATH", "MYLOCALAI_MODEL_SECRETS_PATH")}
        os.environ["MYLOCALAI_MODELS_PATH"] = "Z:/nonexistent/models.json"
        os.environ["MYLOCALAI_MODEL_SECRETS_PATH"] = "Z:/nonexistent/secrets.json"
        model_registry.reset_cache()
        llm_client.reset_cache()
        self.addCleanup(self._restore_ml)

    def _restore_ml(self):
        for k, v in self._saved_ml.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        model_registry.reset_cache()
        llm_client.reset_cache()

    def _runner(self, rules=None, privacy=PREFS_ON, providers=None, agent=None,
                report=None):
        store = PlatformStore(self.db)
        dossiers = DossierService(store=DossierStore(self.db), privacy=privacy)
        self.addCleanup(store.close)
        self.addCleanup(dossiers.close)
        return PlatformRunner(store=store, rules=rules or TEST_RULES, privacy=privacy,
                              dossiers=dossiers, providers=providers or [StubProvider([])],
                              agent=agent or StubAgent(), report=report)


class TestPrivacyGates(_RunnerTestBase):
    def test_external_not_authorized_skips_scan(self):
        provider = StubProvider([_cand("x", "https://a.example.com/1")])
        runner = self._runner(privacy=PREFS_NO_EXTERNAL, providers=[provider])
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "skipped")
        self.assertIn("external_processing_not_authorized", summary["error"])
        self.assertEqual(provider.calls, 0)              # 不外发
        self.assertEqual(summary["entries"], [])
        run = runner.store.get_scan_run(summary["scan_id"])
        self.assertEqual(run["status"], "skipped")       # 跳过也有账

    def test_results_saving_off_returns_entries_without_persisting(self):
        provider = StubProvider([_cand("网传某物致癌速转", "https://a.example.com/1")])
        runner = self._runner(privacy=PREFS_NO_SAVE, providers=[provider])
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "completed")
        self.assertTrue(summary["entries"])              # 当次返回有结果
        self.assertEqual(runner.store.list_feed_entries(), [])   # 但不落库
        self.assertTrue(any("不落库" in w for w in summary["warnings"]))


class TestTwoStageFlow(_RunnerTestBase):
    def test_screen_and_deep_verify(self):
        """热门候选（过热度门槛）深查出 verdict；冷候选只登记。"""
        """热度是话题级（整批共享一个 E）：冷话题（单条普通候选 E≈31<40）只登记；
        热话题（摘要含公开大阅读量 E≈44≥40）深查出 verdict。"""
        hot = _cand("某市发布高温红色预警", "https://news.example.com/1",
                    snippet="阅读量 4831.6万")
        cold = _cand("无关财经简讯", "https://news.example.com/2")
        provider = StubProvider(by_query={"热门话题": [hot], "冷门话题": [cold]})
        agent = StubAgent()
        runner = self._runner(providers=[provider], agent=agent)
        summary = runner.scan(queries=["热门话题", "冷门话题"])
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["counters"]["candidates"], 2)
        self.assertEqual(summary["counters"]["verified"], 1)
        self.assertEqual(len(agent.calls), 1)            # 只深查热话题那条
        entries = {e["title"]: e for e in summary["entries"]}
        # 多话题扫描时，候选必须保留发现它的监控词归属；不能只靠全局信息流
        # 顺序猜话题。检查内存返回与持久化记录上的 query_id 一致。
        query_ids = {q["query"]: q["id"] for q in summary["queries"]}
        self.assertEqual(entries[hot.title]["query_id"], query_ids["热门话题"])
        self.assertEqual(entries[cold.title]["query_id"], query_ids["冷门话题"])
        self.assertEqual(entries[hot.title]["status"], "verified")
        self.assertEqual(entries[hot.title]["verdict_label"], "疑似谣言")
        self.assertEqual(entries[hot.title]["deep_status"], "completed")
        self.assertEqual(entries[hot.title]["deep_reason"], "heat_threshold_met")
        self.assertEqual(entries[cold.title]["status"], "screened")
        self.assertEqual(entries[cold.title]["deep_status"], "not_triggered")
        self.assertEqual(entries[cold.title]["deep_reason"], "below_threshold")
        # 落库：条目、verdict、风险分级都在
        rows = runner.store.list_feed_entries(limit=10)
        self.assertEqual(len(rows), 2)
        rows_by_title = {row["title"]: row for row in rows}
        self.assertEqual(rows_by_title[hot.title]["query_id"], query_ids["热门话题"])
        self.assertEqual(rows_by_title[cold.title]["query_id"], query_ids["冷门话题"])
        verified = [r for r in rows if r["status"] == "verified"]
        self.assertEqual(len(verified), 1)
        self.assertEqual(verified[0]["risk_score"], 62.0)
        self.assertTrue(verified[0]["risk_level"])
        self.assertTrue(verified[0]["risk_reasons"])
        # 深查建立了 topic 档案
        dossiers = runner.dossiers.store.list_dossiers()
        self.assertEqual(len(dossiers), 1)
        self.assertEqual(dossiers[0]["input_kind"], "topic")

    def test_marker_hit_triggers_deep_even_when_cold(self):
        """热度不够但话术特征命中（零 LLM 初扫）也值得深查。"""
        rules = dict(TEST_RULES)
        rules["screen"] = {"heat_screen_e": 99}          # 热度门槛高到过不去
        provider = StubProvider([_cand("网传某物致癌，速转家人！", "https://a.example.com/1")])
        agent = StubAgent()
        runner = self._runner(rules=rules, providers=[provider], agent=agent)
        summary = runner.scan(queries=["某物"])
        self.assertEqual(summary["counters"]["verified"], 1)
        self.assertEqual(summary["entries"][0]["deep_status"], "completed")
        self.assertEqual(summary["entries"][0]["deep_reason"], "marker_triggered")
        shared_state = agent.calls[0]["state"]
        self.assertIsNotNone(shared_state)
        for component in ("markers", "emotion", "aggression", "logic"):
            self.assertIn(component, shared_state._funcs)
        self.assertEqual(shared_state.domain_hints, None)
        self.assertEqual(shared_state.source_profile, agent.source_profile)
        self.assertIs(shared_state.peek("markers"), agent.calls[0]["marker_result"])
        self.assertIs(shared_state.peek("markers"), shared_state.ensure("markers"))

    def test_budget_caps_deep_verifications(self):
        """四条都过热门槛（摘要含公开阅读量），深查预算封顶只查 1 条。"""
        cands = [_cand(f"热门话题 {i}", f"https://news.example.com/{i}",
                       snippet="阅读量 1200万") for i in range(4)]
        rules = dict(TEST_RULES)
        rules["deep_verify"] = {"max_per_scan": 1, "deadline_s": 60}
        runner = self._runner(rules=rules, providers=[StubProvider(cands)],
                              agent=StubAgent())
        summary = runner.scan(queries=["热门"])
        self.assertEqual(summary["counters"]["candidates"], 4)
        self.assertEqual(summary["counters"]["verified"], 1)   # 封顶 1 次深查
        self.assertEqual(sum(e["deep_status"] == "budget_exhausted"
                             for e in summary["entries"]), 3)
        self.assertTrue(all(e["deep_reason"] == "verification_budget_exhausted"
                            for e in summary["entries"] if e["deep_status"] == "budget_exhausted"))

    def test_cross_scan_url_dedup_and_prev_heat(self):
        provider = StubProvider([_cand("话题甲", "https://news.example.com/1")])
        runner = self._runner(providers=[provider])
        runner.scan(queries=["话题"])
        first = runner.store.list_feed_entries()[0]
        # 第二次：同 URL → 去重；换新 URL → 新条目带 e_prev（环比基准）
        provider.candidates = [_cand("话题甲", "https://news.example.com/1"),
                               _cand("话题乙", "https://news.example.com/2")]
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["counters"]["deduped"], 1)
        rows = runner.store.list_feed_entries()
        self.assertEqual(len(rows), 2)
        new_entry = [r for r in rows if r["url"].endswith("/2")][0]
        self.assertAlmostEqual(new_entry["e_prev"], first["e_score"], places=6)

    def test_batch_fingerprint_dedup_reposts(self):
        """同一事件多家转载（URL 不同、标题近似）只保留第一条。"""
        a = _cand("某市自来水检测异常 官方通报排除投毒", "https://a.example.com/1")
        b = _cand("网传某市自来水检测异常，官方通报排除投毒", "https://b.example.com/2")
        runner = self._runner(providers=[StubProvider([a, b])])
        summary = runner.scan(queries=["自来水"])
        self.assertEqual(summary["counters"]["candidates"], 1)

    def test_seed_queries_from_rules_when_store_empty(self):
        rules = dict(TEST_RULES)
        rules["watch_queries"] = [{"query": "种子词", "enabled": True}]
        provider = StubProvider([_cand("种子词相关", "https://a.example.com/1")])
        runner = self._runner(rules=rules, providers=[provider])
        summary = runner.scan()                          # 不传 queries
        self.assertEqual(summary["counters"]["queries"], 1)
        self.assertEqual(summary["queries"][0]["query"], "种子词")
        rows = runner.store.list_watch_queries()
        self.assertEqual(len(rows), 1)

    def test_query_ids_limit_scan_without_creating_or_touching_other_topics(self):
        """ID 筛选只巡查选中启用话题，报告与落库也只含该话题。"""
        provider = StubProvider(by_query={
            "话题甲": [_cand("甲来源", "https://a.example.com/1")],
            "话题乙": [_cand("乙来源", "https://b.example.com/1")],
        })
        runner = self._runner(providers=[provider])
        qid_a = runner.store.add_watch_query("话题甲")
        qid_b = runner.store.add_watch_query("话题乙")
        summary = runner.scan(query_ids=[qid_b])

        self.assertEqual(summary["status"], "completed")
        self.assertEqual([q["query"] for q in summary["queries"]], ["话题乙"])
        self.assertEqual({e["query_id"] for e in summary["entries"]}, {qid_b})
        self.assertEqual(provider.calls, 1)
        rows = runner.store.list_feed_entries()
        self.assertEqual([row["query_id"] for row in rows], [qid_b])
        self.assertEqual({row["query"] for row in runner.store.list_watch_queries()},
                         {"话题甲", "话题乙"})

    def test_deleted_query_id_is_not_recreated_by_id_filter(self):
        """选中话题在扫描前被删时不回退到文本 ensure_watch_query。"""
        provider = StubProvider([_cand("不应抓取", "https://a.example.com/1")])
        runner = self._runner(providers=[provider])
        query_id = runner.store.add_watch_query("待删除话题")
        self.assertTrue(runner.store.delete_watch_query(query_id))

        summary = runner.scan(query_ids=[query_id])

        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["queries"], [])
        self.assertEqual(summary["entries"], [])
        self.assertEqual(provider.calls, 0)
        self.assertEqual(runner.store.list_watch_queries(), [])


class TestDegradeAndCancel(_RunnerTestBase):
    def test_scan_deadline_stops_after_current_provider_and_marks_partial(self):
        """fake monotonic clock: provider finishing past budget blocks further work."""
        class Clock:
            now = 10.0

            @classmethod
            def monotonic(cls):
                return cls.now

            @staticmethod
            def perf_counter():
                return 0.0

        class FastProvider(StubProvider):
            def discover(self, query, k, query_id=None):
                self.calls += 1
                return ProviderResult(candidates=[_cand(
                    "巡查预算内候选", "https://news.example.com/first"), _cand(
                    "预算后不应处理", "https://news.example.com/second")])

        provider = FastProvider()
        runner = self._runner(providers=[provider])
        runner.rules["scan_deadline_s"] = 1.0
        original_process = runner._process_candidate

        def process_then_advance(*args, **kwargs):
            original_process(*args, **kwargs)
            Clock.now += 2.0

        with mock.patch.object(runner_mod, "time", new=Clock):
            with mock.patch.object(runner, "_process_candidate",
                                   side_effect=process_then_advance):
                summary = runner.scan(queries=["话题"])
        self.assertEqual(provider.calls, 1)
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(len(summary["entries"]), 1)  # 已完成项保留
        self.assertTrue(summary["entries"][0]["url"].endswith("/first"))
        self.assertIn({"stage": "scan", "code": "scan_deadline_exhausted"},
                      summary["failures"])

    def test_agent_failure_marks_verify_failed_without_verdict(self):
        provider = StubProvider([_cand("热门话题", "https://news.example.com/1",
                                       snippet="阅读量 1200万")])
        runner = self._runner(providers=[provider], agent=StubAgent(raise_exc=True))
        summary = runner.scan(queries=["热门"])
        entry = summary["entries"][0]
        self.assertEqual(entry["status"], "verify_failed")
        self.assertEqual(entry["deep_status"], "failed")
        self.assertEqual(entry["deep_reason"], "analysis_exception")
        self.assertEqual(summary["status"], "partial")
        self.assertIn({"stage": "verification", "code": "analysis_exception"},
                      summary["failures"])
        self.assertEqual(entry["verdict_label"], "")     # 不编 verdict
        self.assertNotIn("引擎炸了", " ".join(summary["warnings"]))
        self.assertGreaterEqual(summary["counters"]["degraded"], 1)
        row = runner.store.list_feed_entries()[0]
        self.assertEqual(row["status"], "verify_failed")
        self.assertTrue(row["risk_level"])               # 风险仍由热度/来源推导

    def test_deadline_exhausted_marks_deep_status(self):
        provider = StubProvider([_cand("热门话题", "https://news.example.com/1",
                                       snippet="阅读量 1200万")])
        agent = StubAgent()
        runner = self._runner(providers=[provider], agent=agent)
        with mock.patch("mylocalai.platform.runner._deadline_left", return_value=0):
            summary = runner.scan(queries=["热门"])
        entry = summary["entries"][0]
        self.assertEqual(entry["deep_status"], "deadline_exhausted")
        self.assertEqual(entry["deep_reason"], "deadline_exhausted")
        self.assertEqual(agent.calls, [])

    def test_agent_degraded_result_marks_deep_status(self):
        provider = StubProvider([_cand("热门话题", "https://news.example.com/1",
                                       snippet="阅读量 1200万")])
        agent = StubAgent(degraded_components=["evidence"])
        runner = self._runner(providers=[provider], agent=agent)
        summary = runner.scan(queries=["热门"])
        entry = summary["entries"][0]
        self.assertEqual(entry["status"], "verified")  # 原 status 含义不变
        self.assertEqual(entry["deep_status"], "degraded")
        self.assertEqual(entry["deep_reason"], "analysis_degraded")

    def test_cancel_check_reaches_agent_analysis_during_unlimited_scan(self):
        provider = StubProvider([_cand("热门话题", "https://news.example.com/cancel",
                                       snippet="阅读量 1200万")])
        runner = self._runner(providers=[provider], agent=StubAgent())
        check = lambda: False
        seen = []
        original = runner_mod._analyze_with_optional_unlimited_deadline

        def capture(agent, text, **kwargs):
            seen.append(kwargs.get("cancel_check"))
            return original(agent, text, **kwargs)

        with mock.patch.object(runner_mod,
                               "_analyze_with_optional_unlimited_deadline",
                               side_effect=capture):
            summary = runner.scan(queries=["热门"], cancel_check=check,
                                 unlimited_deep_verify=True)
        self.assertEqual(summary["counters"]["verified"], 1)
        self.assertEqual(seen, [check])

    def test_agent_error_without_verdict_marks_failed(self):
        provider = StubProvider([_cand("热门话题", "https://news.example.com/1",
                                       snippet="阅读量 1200万")])
        agent = StubAgent(label="", agent_error="sensitive model error URL=https://secret.invalid")
        runner = self._runner(providers=[provider], agent=agent)
        summary = runner.scan(queries=["热门"])
        entry = summary["entries"][0]
        self.assertEqual(entry["status"], "verify_failed")
        self.assertEqual(entry["deep_status"], "failed")
        self.assertEqual(entry["deep_reason"], "agent_error")
        persisted = runner.store.get_feed_entry(entry["id"])
        self.assertNotIn("sensitive model error", str(persisted))
        self.assertNotIn("secret.invalid", str(persisted))

    def test_provider_degraded_recorded(self):
        provider = StubProvider([], degraded=True, error="captcha")
        runner = self._runner(providers=[provider])
        summary = runner.scan(queries=["话题"])
        self.assertGreaterEqual(summary["counters"]["degraded"], 1)
        self.assertTrue(any("降级" in w for w in summary["warnings"]))
        self.assertEqual(summary["status"], "partial")
        self.assertIn({"stage": "provider", "code": "captcha", "query_id": 1,
                       "provider": "stub"}, summary["failures"])

    def test_provider_degradation_with_candidates_is_partial(self):
        """来源仍有候选但部分失败：可保留结果，同时不能报完整成功。"""
        provider = StubProvider([_cand("一般话题", "https://news.example.com/1")],
                                degraded=True, error="source_timeout: https://private.invalid")
        runner = self._runner(providers=[provider])
        summary = runner.scan(queries=["话题"])
        self.assertEqual(len(summary["entries"]), 1)
        self.assertEqual(summary["status"], "partial")
        self.assertIn({"stage": "provider", "code": "source_timeout", "query_id": 1,
                       "provider": "stub"}, summary["failures"])
        self.assertNotIn("private.invalid", str(summary["failures"]))

    def test_query_exception_is_classified_and_partial(self):
        provider = StubProvider()
        provider.discover = mock.Mock(side_effect=RuntimeError("sensitive detail"))
        runner = self._runner(providers=[provider])
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["failures"], [
            {"stage": "query", "code": "query_processing_failed", "query_id": 1}])

    def test_cancel_stops_and_keeps_completed(self):
        cands = [_cand(f"热门 {i}", f"https://news.example.com/{i}") for i in range(3)]
        state = {"n": 0}

        def cancel_check():
            state["n"] += 1
            return state["n"] > 3                          # 查询级+前两个候选后取消

        runner = self._runner(providers=[StubProvider(cands)])
        summary = runner.scan(queries=["热门"], cancel_check=cancel_check)
        self.assertEqual(summary["status"], "cancelled")
        self.assertEqual(summary["counters"]["candidates"], 2)   # 已完成的保留

    def test_watch_query_deleted_mid_scan_is_degraded_not_dedup(self):
        """巡检中途删掉监控词：其余候选诚实跳过并记 degraded，
        不许把外键冲突伪装成 deduped（冒烟测试抓到的真实 race）。"""
        cands = [_cand(f"热门 {i}", f"https://news.example.com/{i}",
                       snippet="阅读量 1200万") for i in range(3)]
        provider = StubProvider(cands)
        runner = self._runner(providers=[provider])
        # 在 discover 返回前删掉监控词：模拟"巡检中途用户删词"的竞态
        original_discover = provider.discover

        def discover_then_delete(query, k, query_id=None):
            for row in runner.store.list_watch_queries():
                runner.store.delete_watch_query(row["id"])
            return original_discover(query, k, query_id=query_id)

        provider.discover = discover_then_delete
        summary = runner.scan(queries=["热门"])
        self.assertEqual(summary["counters"]["deduped"], 0)      # 不是去重
        self.assertEqual(summary["counters"]["candidates"], 0)   # 候选全部跳过
        self.assertGreaterEqual(summary["counters"]["degraded"], 1)
        self.assertTrue(any("删除" in w for w in summary["warnings"]))

    def test_no_queries_completed_with_warning(self):
        runner = self._runner()
        summary = runner.scan()
        self.assertEqual(summary["status"], "completed")
        self.assertTrue(any("监控词" in w for w in summary["warnings"]))

    def test_scan_never_raises_on_store_failure(self):
        """库层炸掉也只落成 failed 状态，不向上抛。"""
        runner = self._runner(providers=[StubProvider([])])
        runner.store.start_scan_run = lambda: (_ for _ in ()).throw(RuntimeError("db gone"))
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "completed")   # 记账失败不影响巡检本身
        self.assertTrue(any("scan_runs" in w for w in summary["warnings"]))


class StubDomainStore:
    """领域接线用的桩 store：只实现 runner 巡检用到的存储面
    （真库语义由 tests/test_platform_store.py 覆盖）。"""

    def __init__(self, watch_rows=None):
        self.watch_rows = {}
        for row in (watch_rows or []):
            self.watch_rows[int(row["id"])] = dict(row)
        self.feed_entries = []          # add_feed_entry 收到的字段
        self.entry_updates = []         # update_feed_entry 收到的字段
        self.inferred_writes = []       # set_inferred_domain 收到的参数
        self.saved_reports = []         # save_report 收到的参数（v12 报告落库）
        self.report_calls = []          # previous_scan_run 收到的参数
        self._next_id = 1
        self._urls = set()

    # ---- 监控词 ----

    def ensure_watch_query(self, query, note=""):
        for rid, row in self.watch_rows.items():
            if row["query"] == query:
                return rid
        rid = max(self.watch_rows, default=0) + 1
        self.watch_rows[rid] = {"id": rid, "query": query, "domain": "",
                                "enabled": True}
        return rid

    def get_watch_query(self, query_id):
        row = self.watch_rows.get(int(query_id))
        return dict(row) if row else None

    def watch_query_exists(self, query_id):
        return int(query_id) in self.watch_rows

    def list_watch_queries(self, enabled_only=False):
        return [dict(r) for r in self.watch_rows.values()
                if not enabled_only or r.get("enabled", True)]

    def set_inferred_domain(self, query_id, domain, at=""):
        self.inferred_writes.append((query_id, domain, at))
        row = self.watch_rows.get(int(query_id))
        if row is not None:
            row["inferred_domain"] = domain
            row["inferred_at"] = at

    def domain_histogram(self, limit=200):
        return {}

    # ---- 巡检记账 ----

    def start_scan_run(self):
        return 1

    def finish_scan_run(self, *args, **kwargs):
        return True

    def latest_e_for_query(self, query_id):
        return None

    # ---- 巡检报告（v12：记录型桩；真库语义由 tests/test_platform_store.py 覆盖）----

    def previous_scan_run(self, scan_id):
        """上一轮巡检基准：桩里恒 None（首轮/无基准，报告按无环比处理）。"""
        self.report_calls.append(scan_id)
        return None

    def save_report(self, scan_id, *, title, llm_status, status, payload=None):
        """记录落库参数并返回行 id（upsert 语义不模拟：一轮一报由真库管）。"""
        self.saved_reports.append({"scan_id": scan_id, "title": title,
                                   "llm_status": llm_status, "status": status,
                                   "payload": payload})
        return len(self.saved_reports)

    # ---- 信息流（签名与数据层 v7 一致：收 topic_domain/topic_domain_source）----

    def add_feed_entry(self, *, query_id: int, title: str, url: str, snippet: str = "",
                       domain: str = "", domain_tier: str = "", topic_domain: str = "",
                       topic_domain_source: str = "", discovered_at: str = "",
                       e_score=None, **extra):
        self.feed_entries.append({"query_id": query_id, "title": title, "url": url,
                                  "domain": domain, "topic_domain": topic_domain,
                                  "topic_domain_source": topic_domain_source})
        if url in self._urls:
            return None
        self._urls.add(url)
        self._next_id += 1
        return self._next_id - 1

    def update_feed_entry(self, entry_id, **fields):
        self.entry_updates.append({"entry_id": entry_id, **fields})
        return True


class LegacyFeedStore(StubDomainStore):
    """老形状 store（数据层 v7 落地前）：add_feed_entry 还不收 topic_domain。
    runner 应自动降级——不硬传该字段（update 的字段被老白名单忽略），
    巡检其余流程不变。"""

    def __init__(self, watch_rows=None):
        super().__init__(watch_rows)
        self.legacy_add_extras = None

    def add_feed_entry(self, *, query_id: int, title: str, url: str, snippet: str = "",
                       domain: str = "", domain_tier: str = "", discovered_at: str = "",
                       e_score=None, **extra):
        self.legacy_add_extras = dict(extra)
        return StubDomainStore.add_feed_entry(
            self, query_id=query_id, title=title, url=url, snippet=snippet,
            domain=domain, domain_tier=domain_tier, discovered_at=discovered_at,
            e_score=e_score, topic_domain="", topic_domain_source="")


class FakeDomains:
    """桩领域模块：按任务书链路实现 resolve_domain（顺序断言用），记录调用参数。
    真实链路（TTL/封闭枚举/LLM 适配）由 tests/test_platform_domains.py 覆盖。"""

    HINTS = {"public_health": ["nhc.gov.cn", "chinacdc.cn"],
             "finance": ["pbc.gov.cn", "csrc.gov.cn"]}

    def __init__(self, classify_result=None, histogram=None):
        self.classify_result = classify_result
        self.histogram = dict(histogram or {})
        self.resolve_calls = []
        self.hints_calls = []

    def resolve_domain(self, user_domain, query_text, row, store, llm_fn=None,
                       now_iso="", ttl_days=30, history_min=2):
        self.resolve_calls.append({
            "user_domain": user_domain, "query_text": query_text, "row": row,
            "store": store, "llm_fn": llm_fn, "now_iso": now_iso,
            "ttl_days": ttl_days, "history_min": history_min})
        if user_domain:
            return user_domain, "user"
        inferred = str((row or {}).get("inferred_domain") or "")
        if inferred:
            return inferred, "inferred_text"
        if self.classify_result:
            setter = getattr(store, "set_inferred_domain", None)
            if setter is not None:
                setter(int((row or {}).get("id") or 0), self.classify_result, now_iso)
            return self.classify_result, "inferred_text"
        top, count = self._top()
        if top and count >= history_min:
            return top, "inferred_history"
        return "", "none"

    def _top(self):
        if not self.histogram:
            return "", 0
        top = max(self.histogram, key=lambda k: self.histogram[k])
        return top, self.histogram[top]

    def domain_hints(self, domain_id):
        self.hints_calls.append(domain_id)
        return list(self.HINTS.get(domain_id, []))


class _DomainTestBase(_RunnerTestBase):
    def _domain_runner(self, store, domains, rules=None, providers=None, agent=None):
        dossiers = DossierService(store=DossierStore(self.db), privacy=PREFS_ON)
        self.addCleanup(dossiers.close)
        return PlatformRunner(store=store, rules=rules or TEST_RULES, privacy=PREFS_ON,
                              dossiers=dossiers,
                              providers=providers or [StubProvider([])],
                              agent=agent or StubAgent(), domains=domains)


class TestDomainWiring(_DomainTestBase):
    """runner 领域接线：解析顺序、参数透传、hints、落库、降级。"""

    def test_user_domain_wins_over_every_inference(self):
        store = StubDomainStore([{"id": 1, "query": "自来水", "domain": "public_health",
                                  "inferred_domain": "finance"}])
        domains = FakeDomains(classify_result="technology", histogram={"finance": 9})
        provider = StubProvider([_cand("某市自来水检测异常", "https://news.example.com/1")])
        runner = self._domain_runner(store, domains, providers=[provider])
        summary = runner.scan(queries=["自来水"])
        q = summary["queries"][0]
        self.assertEqual((q["domain"], q["domain_source"]), ("public_health", "user"))
        call = domains.resolve_calls[0]
        self.assertEqual(call["user_domain"], "public_health")   # 用户设定走第 1 参
        self.assertEqual(call["row"]["id"], 1)
        self.assertEqual(call["query_text"], "自来水")
        self.assertIs(call["store"], store)
        self.assertIsNone(call["llm_fn"])
        self.assertEqual(store.inferred_writes, [])              # 命中 user 不写缓存

    def test_cached_inference_used_without_reclassify(self):
        store = StubDomainStore([{"id": 1, "query": "自来水", "domain": "",
                                  "inferred_domain": "finance",
                                  "inferred_at": "2026-11-21T10:00:00+08:00"}])
        domains = FakeDomains(classify_result="technology")
        provider = StubProvider([_cand("某市自来水检测异常", "https://news.example.com/1")])
        runner = self._domain_runner(store, domains, providers=[provider])
        summary = runner.scan(queries=["自来水"])
        q = summary["queries"][0]
        self.assertEqual((q["domain"], q["domain_source"]), ("finance", "inferred_text"))
        self.assertEqual(store.inferred_writes, [])              # 缓存命中不重写

    def test_text_classification_writes_cache(self):
        store = StubDomainStore([{"id": 1, "query": "自来水", "domain": ""}])
        domains = FakeDomains(classify_result="public_health")
        provider = StubProvider([_cand("某市自来水检测异常", "https://news.example.com/1")])
        runner = self._domain_runner(store, domains, providers=[provider])
        summary = runner.scan(queries=["自来水"])
        q = summary["queries"][0]
        self.assertEqual((q["domain"], q["domain_source"]),
                         ("public_health", "inferred_text"))
        self.assertEqual(len(store.inferred_writes), 1)          # 判定结果写缓存
        self.assertEqual(store.inferred_writes[0][:2], (1, "public_health"))

    def test_history_fallback_and_threshold(self):
        store = StubDomainStore([{"id": 1, "query": "自来水", "domain": ""}])
        domains = FakeDomains(classify_result=None, histogram={"finance": 3})
        runner = self._domain_runner(store, domains)
        summary = runner.scan(queries=["自来水"])
        self.assertEqual(summary["queries"][0]["domain_source"], "inferred_history")
        # 计数不够 history_min（默认 2）→ 未判定
        domains2 = FakeDomains(classify_result=None, histogram={"finance": 1})
        runner2 = self._domain_runner(store, domains2)
        summary2 = runner2.scan(queries=["自来水"])
        self.assertEqual((summary2["queries"][0]["domain"],
                          summary2["queries"][0]["domain_source"]), ("", "none"))

    def test_ttl_and_history_params_from_rules(self):
        store = StubDomainStore([{"id": 1, "query": "自来水", "domain": "public_health"}])
        domains = FakeDomains()
        runner = self._domain_runner(store, domains)             # TEST_RULES 无 domain 段
        runner.scan(queries=["自来水"])
        call = domains.resolve_calls[0]
        self.assertEqual(call["ttl_days"], 30.0)                 # 默认 TTL
        self.assertEqual(call["history_min"], 2)                 # 默认 history 门槛
        self.assertTrue(call["now_iso"])                         # 传了 now_iso
        rules = dict(TEST_RULES)
        rules["domain"] = {"infer_ttl_days": 7, "history_min": 3}
        runner2 = self._domain_runner(store, domains, rules=rules)
        runner2.scan(queries=["自来水"])
        call2 = domains.resolve_calls[1]
        self.assertEqual(call2["ttl_days"], 7.0)                 # rules 覆盖
        self.assertEqual(call2["history_min"], 3)

    def test_domain_hints_passed_to_agent(self):
        store = StubDomainStore([{"id": 1, "query": "热门", "domain": "public_health"}])
        domains = FakeDomains()
        agent = StubAgent()
        provider = StubProvider([_cand("热门话题", "https://news.example.com/1",
                                       snippet="阅读量 1200万")])
        runner = self._domain_runner(store, domains, providers=[provider], agent=agent)
        summary = runner.scan(queries=["热门"])
        self.assertEqual(summary["counters"]["verified"], 1)
        self.assertEqual(len(agent.calls), 1)
        self.assertEqual(agent.calls[0]["domain_hints"],
                         FakeDomains.HINTS["public_health"])     # hints 透传给 agent
        self.assertEqual(agent.calls[0]["state"].domain_hints,
                         FakeDomains.HINTS["public_health"])
        self.assertEqual(domains.hints_calls, ["public_health"])

    def test_no_domain_means_no_hints(self):
        store = StubDomainStore([{"id": 1, "query": "热门", "domain": ""}])
        domains = FakeDomains()                                  # 全空 → ("", "none")
        agent = StubAgent()
        provider = StubProvider([_cand("热门话题", "https://news.example.com/1",
                                       snippet="阅读量 1200万")])
        runner = self._domain_runner(store, domains, providers=[provider], agent=agent)
        summary = runner.scan(queries=["热门"])
        self.assertEqual(summary["counters"]["verified"], 1)
        self.assertIsNone(agent.calls[0]["domain_hints"])
        self.assertEqual(domains.hints_calls, [])                # 不查提示

    def test_entry_and_update_carry_topic_domain(self):
        store = StubDomainStore([{"id": 1, "query": "话题", "domain": "public_health"}])
        domains = FakeDomains()
        provider = StubProvider([_cand("某市自来水检测异常", "https://news.example.com/1")])
        runner = self._domain_runner(store, domains, providers=[provider])
        summary = runner.scan(queries=["话题"])
        entry = summary["entries"][0]
        self.assertEqual(entry["topic_domain"], "public_health")
        self.assertEqual(entry["topic_domain_source"], "user")
        self.assertEqual(entry["domain"], "news.example.com")    # 主机域键不受影响
        # 落库：add 收领域字段；深查回填的 update 也带领域字段
        self.assertEqual(store.feed_entries[0]["topic_domain"], "public_health")
        self.assertEqual(store.feed_entries[0]["topic_domain_source"], "user")
        upd = store.entry_updates[0]
        self.assertEqual(upd["topic_domain"], "public_health")
        self.assertEqual(upd["topic_domain_source"], "user")

    def test_domains_unavailable_means_no_domain_mode(self):
        store = StubDomainStore([{"id": 1, "query": "话题", "domain": "public_health"}])
        domains = FakeDomains()
        provider = StubProvider([_cand("某市自来水检测异常", "https://news.example.com/1")])
        runner = self._domain_runner(store, domains, providers=[provider])
        with mock.patch.object(PlatformRunner, "domains",
                               new_callable=mock.PropertyMock, return_value=None):
            summary = runner.scan(queries=["话题"])
        q = summary["queries"][0]
        self.assertEqual((q["domain"], q["domain_source"]), ("", "none"))
        entry = summary["entries"][0]
        self.assertEqual(entry["topic_domain"], "")

    def test_domain_resolution_failure_is_warning_not_crash(self):
        store = StubDomainStore([{"id": 1, "query": "话题", "domain": "public_health"}])
        domains = FakeDomains()
        domains.resolve_domain = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("domain boom"))
        provider = StubProvider([_cand("某市自来水检测异常", "https://news.example.com/1")])
        runner = self._domain_runner(store, domains, providers=[provider])
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "completed")         # 巡检不被打断
        self.assertEqual(summary["queries"][0]["domain"], "")
        self.assertTrue(any("领域解析失败" in w for w in summary["warnings"]))

    def test_domains_property_lazy_and_cached(self):
        """未注入 domains：property 惰性 import 真模块并缓存（模块在场返模块，
        不在场返 None）——两种落地状态都不抛、不重复 import。"""
        runner = self._domain_runner(StubDomainStore(), None)
        first = runner.domains
        self.assertIs(runner.domains, first)

    def test_legacy_store_without_topic_domain_still_scans(self):
        """数据层 v7 落地前的老 store：add 不收 topic_domain（不硬传），
        update 多带的字段被老白名单忽略——巡检其余流程不变。"""
        store = LegacyFeedStore([{"id": 1, "query": "话题", "domain": "public_health"}])
        domains = FakeDomains()
        provider = StubProvider([_cand("某市自来水检测异常", "https://news.example.com/1")])
        runner = self._domain_runner(store, domains, providers=[provider])
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(store.feed_entries[0]["topic_domain"], "")
        self.assertEqual(store.legacy_add_extras, {})          # 没把新字段硬传给老签名


class TestPatrolProviderInRunner(_RunnerTestBase):
    def test_default_providers_include_patrol(self):
        """缺省装配：search + rss + patrol（store 一定在场）。"""
        store = PlatformStore(self.db)
        self.addCleanup(store.close)
        dossiers = DossierService(store=DossierStore(self.db), privacy=PREFS_ON)
        self.addCleanup(dossiers.close)
        rules = dict(TEST_RULES)
        rules["rss_sources"] = [{"name": "s", "url": "https://f.example.com/rss"}]
        runner = PlatformRunner(store=store, rules=rules, privacy=PREFS_ON,
                                dossiers=dossiers, agent=StubAgent())
        self.assertEqual([p.name for p in runner.providers],
                         ["search", "rss", "patrol"])
        self.assertIsInstance(runner.providers[-1], PatrolSourceProvider)


class StubReport:
    """桩报告技能（platform.report.PatrolReport 的最小面）：记录 build 入参、
    可定制返回 payload、可抛异常（测降级）。"""

    def __init__(self, payload=None, raise_exc=False):
        self.raise_exc = raise_exc
        self.calls = []
        self.payload = payload or {
            "scan_id": 1, "as_of": "2026-11-24T22:00:00+08:00",
            "scan_status": "completed", "llm_status": "ok",
            "title": "桩报告标题", "summary": "桩报告摘要",
            "counts": {"queries": 1, "candidates": 2, "verified": 1,
                       "deduped": 0, "degraded": 0,
                       "risk": {"notice": 1, "suspect": 0, "high": 1, "urgent": 0},
                       "verdicts": {}, "domains": {}},
            "topic_stats": [], "highlights": [], "changes": {},
            "topic_notes": [], "analysis": [], "risks": "", "followups": [],
            "gaps": [], "errors": [],
        }

    def build(self, *, scan_id, scan_status, entries, queries, counters,
              warnings=None, prev_scan=None, cancel_check=None):
        self.calls.append({"scan_id": scan_id, "scan_status": scan_status,
                           "entries": entries, "queries": queries,
                           "counters": counters, "warnings": warnings,
                           "prev_scan": prev_scan, "cancel_check": cancel_check})
        if self.raise_exc:
            raise RuntimeError("报告技能炸了")
        out = dict(self.payload)
        out["scan_id"] = scan_id
        out["scan_status"] = scan_status
        return out


class TestReportWiring(_RunnerTestBase):
    """报告阶段接线（platform.report）：summary 挂载、落库/不落库、入参透传、
    异常降级、取消、早退路径、queries 的 growth 口径。"""

    def _provider(self):
        return StubProvider([_cand("某市自来水检测异常", "https://news.example.com/1")])

    def test_report_attached_and_persisted(self):
        """PREFS_ON：summary 挂 report（title/llm_status/counts），且落库与
        summary 同一份 payload（save_report → get_report 往返一致）。"""
        runner = self._runner(providers=[self._provider()])
        summary = runner.scan(queries=["自来水"])
        self.assertEqual(summary["status"], "completed")
        report = summary.get("report")
        self.assertIsInstance(report, dict)
        self.assertTrue(report.get("title"))          # 代码兜底标题也必须有
        self.assertIn("llm_status", report)
        self.assertIn("counts", report)
        self.assertEqual(report["counts"]["candidates"], 1)
        row = runner.store.get_report(summary["scan_id"])
        self.assertIsNotNone(row)
        self.assertEqual(row["title"], report["title"])
        self.assertEqual(row["llm_status"], report["llm_status"])
        self.assertEqual(row["status"], summary["status"])
        self.assertEqual(row["payload"], report)      # 落库即 summary 那份

    def test_report_not_persisted_when_saving_off(self):
        """PREFS_NO_SAVE：报告照常进当次返回，但不落库（隐私 fail-closed）。"""
        runner = self._runner(privacy=PREFS_NO_SAVE, providers=[self._provider()])
        summary = runner.scan(queries=["自来水"])
        self.assertIn("report", summary)
        self.assertEqual(runner.store.list_reports(), [])

    def test_stub_report_receives_scan_inputs(self):
        """注入桩报告：build 收到定稿的 scan_status / entries / counters /
        prev_scan（首轮无基准 → None）；返回值原样进 summary。"""
        stub = StubReport()
        runner = self._runner(providers=[self._provider()], report=stub)
        summary = runner.scan(queries=["自来水"])
        self.assertEqual(len(stub.calls), 1)
        call = stub.calls[0]
        self.assertEqual(call["scan_status"], summary["status"])
        self.assertEqual(call["entries"], summary["entries"])
        self.assertEqual(call["counters"], summary["counters"])
        self.assertIsNone(call["prev_scan"])
        self.assertEqual(summary["report"]["title"], "桩报告标题")
        self.assertEqual(summary["report"]["scan_status"], summary["status"])

    def test_report_exception_is_warning_only(self):
        """桩 build 抛异常：scan 状态不受影响，warning 如实记「生成失败」。"""
        runner = self._runner(providers=[self._provider()],
                              report=StubReport(raise_exc=True))
        summary = runner.scan(queries=["自来水"])
        self.assertEqual(summary["status"], "completed")
        self.assertNotIn("report", summary)
        self.assertTrue(any("巡检报告生成失败" in w for w in summary["warnings"]))

    def test_report_persist_failure_is_warning_only(self):
        """save_report 抛错：报告已进 summary 照常呈现，只留落库 warning。"""
        runner = self._runner(providers=[self._provider()])

        def boom(*args, **kwargs):
            raise RuntimeError("db gone")

        runner.store.save_report = boom
        summary = runner.scan(queries=["自来水"])
        self.assertEqual(summary["status"], "completed")
        self.assertIn("report", summary)
        self.assertTrue(any("巡检报告落库失败" in w for w in summary["warnings"]))

    def test_cancelled_scan_marks_report_cancelled(self):
        """取消场景：报告仍生成（代码汇总可用），llm_status=cancelled
        （不白烧一次 LLM——取消探测在调用前）。"""
        state = {"n": 0}

        def cancel_check():
            state["n"] += 1
            return state["n"] > 3

        cands = [_cand(f"热门 {i}", f"https://news.example.com/{i}") for i in range(3)]
        runner = self._runner(providers=[StubProvider(cands)])
        summary = runner.scan(queries=["热门"], cancel_check=cancel_check)
        self.assertEqual(summary["status"], "cancelled")
        self.assertEqual(summary["report"]["llm_status"], "cancelled")

    def test_skipped_scan_has_no_report(self):
        """skipped（未授权外部检索）早退：没有可汇总的一轮，不产报告。"""
        runner = self._runner(privacy=PREFS_NO_EXTERNAL, providers=[StubProvider([])])
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "skipped")
        self.assertNotIn("report", summary)

    def test_no_watch_query_scan_has_no_report(self):
        """无启用监控词早退：同样不产报告（空巡检无可汇总内容）。"""
        runner = self._runner()
        summary = runner.scan()
        self.assertEqual(summary["status"], "completed")
        self.assertNotIn("report", summary)

    def test_queries_carry_growth(self):
        """queries 带 growth（有符号百分比口径）：首轮无基准为 None+no_baseline，
        次轮有基准且热度上升 → > 0，并带基准轮元数据与候选漏斗字段。"""
        provider = StubProvider([_cand("话题甲", "https://news.example.com/1")])
        runner = self._runner(providers=[provider])
        summary1 = runner.scan(queries=["话题"])
        q1 = summary1["queries"][0]
        self.assertIsNone(q1["growth"])                   # 无历史基准：不把 0 当增速
        self.assertEqual(q1["growth_state"], "no_baseline")
        self.assertIsNone(q1["baseline_e"])
        self.assertIsNone(q1["baseline_scan_id"])
        self.assertEqual(q1["hits"], 1)
        self.assertEqual(q1["new_entries"], 1)
        self.assertEqual(q1["existing_url_hits"], 0)
        self.assertEqual(summary1["counters"]["candidate_hits"], 1)
        self.assertEqual(summary1["counters"]["new_candidates"], 1)
        self.assertEqual(q1["e_basis"]["quality"], q1["quality"])
        self.assertTrue(q1["e_basis"]["estimated"])
        # 同一监控词、热度抬高（摘要带公开阅读量）：e_prev 有基准 → 环比 > 0
        provider.candidates = [_cand("话题甲", "https://news.example.com/2",
                                     snippet="阅读量 1200万")]
        summary2 = runner.scan(queries=["话题"])
        q2 = summary2["queries"][0]
        growth = q2["growth"]
        self.assertGreater(growth, 0.0)
        self.assertEqual(q2["growth_state"], "up")
        self.assertEqual(q2["baseline_e"], q1["e"])
        self.assertEqual(q2["baseline_scan_id"], summary1["scan_id"])
        self.assertTrue(q2["baseline_at"])

    def test_clamp_growth_bounds(self):
        """传 risk 前的 growth 夹取：None 保持 None；超出 [-1,1] 夹到边界。"""
        th = runner_mod._clamp_growth
        self.assertIsNone(th(None))
        self.assertEqual(th(1.6666666666666667), 1.0)
        self.assertEqual(th(-3.25), -1.0)
        self.assertEqual(th(0.25), 0.25)
        self.assertEqual(th(-1.0), -1.0)
        self.assertEqual(th(1.0), 1.0)

    def test_growth_over_100_percent_is_clamped_for_risk(self):
        """E 较上轮翻倍以上：signed_change > 1，risk 仅接受 [-1,1]。
        runner 传 risk 前夹取（不抛 ValueError、增速因素封顶 100），
        queries[].growth 仍保留原始有符号百分比（166.67）用于展示。"""
        def heat(e):
            return {"e": float(e), "x": 1, "y": 0.0, "z": 0.0,
                    "quality": "estimated", "estimated": True, "error": ""}

        provider = StubProvider([_cand("话题甲", "https://news.example.com/1")])
        runner = self._runner(providers=[provider])
        with mock.patch.object(runner_mod, "estimate_heat",
                               side_effect=[heat(30), heat(80)]):
            summary1 = runner.scan(queries=["话题"])
            provider.candidates = [_cand("话题甲", "https://news.example.com/2")]
            summary2 = runner.scan(queries=["话题"])
        self.assertEqual(summary1["status"], "completed")
        self.assertEqual(summary2["status"], "completed")
        q2 = summary2["queries"][0]
        self.assertEqual(q2["baseline_e"], 30.0)
        self.assertEqual(q2["growth_state"], "up")
        self.assertAlmostEqual(q2["growth"], 166.67, places=2)   # 原始值，不夹取
        entry = summary2["entries"][0]
        self.assertEqual(entry["e_score"], 80.0)
        self.assertEqual(entry["e_prev"], 30.0)
        self.assertEqual(entry["spread_risk_factors"]["growth"], 100.0)  # 夹到 1 → 100
        self.assertTrue(entry["risk_level"])

    def test_stub_domain_store_records_report_calls(self):
        """桩 store（领域用例同款）也走报告接线：previous_scan_run 被调用、
        save_report 记录参数（既有 domain 用例不挂）。"""
        store = StubDomainStore([{"id": 1, "query": "话题", "domain": ""}])
        dossiers = DossierService(store=DossierStore(self.db), privacy=PREFS_ON)
        self.addCleanup(dossiers.close)
        runner = PlatformRunner(store=store, rules=TEST_RULES, privacy=PREFS_ON,
                                dossiers=dossiers,
                                providers=[StubProvider(
                                    [_cand("某市自来水检测异常",
                                           "https://news.example.com/1")])],
                                agent=StubAgent(),
                                report=StubReport())
        summary = runner.scan(queries=["话题"])
        self.assertIn("report", summary)
        self.assertEqual(store.report_calls, [1])          # 取了上一轮基准
        self.assertEqual(len(store.saved_reports), 1)      # 落库一次
        self.assertEqual(store.saved_reports[0]["scan_id"], 1)

    def test_report_deadline_scope_defaults_to_3600(self):
        """rules 缺 report 段时 runner 兜底把报告 deadline 设成 3600s（1 小时）。"""
        from contextlib import nullcontext

        captured = []

        def fake_scope(seconds=None):
            captured.append(seconds)
            return nullcontext()

        runner = self._runner(providers=[self._provider()], report=StubReport())
        with mock.patch("mylocalai.llm.llm_cache.deadline_scope", side_effect=fake_scope):
            summary = runner.scan(queries=["自来水"])
        self.assertEqual(summary["status"], "completed")
        self.assertIn("report", summary)
        self.assertEqual(captured[-1], 3600.0)


class TestScanProgress(_RunnerTestBase):
    """巡查进度回调：真实节点、单调百分比、查询/候选上下文、回调异常隔离与收口。"""

    def _hot(self, title="热门话题", url="https://news.example.com/1"):
        return _cand(title, url, snippet="阅读量 4831.6万")

    def test_scan_emits_monotonic_stages_and_context_fields(self):
        events = []
        provider = StubProvider([self._hot()])
        runner = self._runner(providers=[provider], agent=StubAgent(),
                              report=StubReport())
        summary = runner.scan(queries=["热门话题"], progress_cb=events.append)
        self.assertEqual(summary["status"], "completed")
        self.assertTrue(events)
        stages = [event["stage"] for event in events]
        for stage in ("preparing", "collecting", "verifying", "reporting",
                      "finishing"):
            self.assertIn(stage, stages)
        first = {stage: stages.index(stage) for stage in
                 ("preparing", "collecting", "verifying", "reporting", "finishing")}
        self.assertEqual(sorted(first.values()), list(first.values()),
                         f"阶段首次出现顺序不对：{first}")
        percents = [event["percent"] for event in events]
        self.assertEqual(percents, sorted(percents), "percent 必须单调不降")
        self.assertGreaterEqual(min(percents), 0)
        self.assertLessEqual(max(percents), 100)
        self.assertEqual(percents[0], 0.0)
        self.assertEqual(percents[-1], 100.0)
        for event in events:
            for key in ("stage", "label", "detail", "percent"):
                self.assertIn(key, event)
            self.assertTrue(event["label"])
            self.assertIsInstance(event["detail"], str)

        collecting = [e for e in events if e["stage"] == "collecting"]
        self.assertTrue(any(e.get("query") == "热门话题"
                            and e.get("query_index") == 1
                            and e.get("query_total") == 1 for e in collecting))
        candidate_collecting = [e for e in collecting if "candidate_index" in e]
        self.assertTrue(any(e.get("candidate_index") == 1
                            and e.get("candidate_total") == 1
                            for e in candidate_collecting))
        verifying = [e for e in events if e["stage"] == "verifying"]
        self.assertTrue(verifying, "实际进入深查时必须有 verifying 事件")
        for event in verifying:
            self.assertEqual(event["label"], "深查")
            self.assertEqual(event.get("query"), "热门话题")
            self.assertEqual(event.get("query_index"), 1)
            self.assertEqual(event.get("query_total"), 1)
            self.assertEqual(event.get("candidate_index"), 1)
            self.assertEqual(event.get("candidate_total"), 1)
        reporting = [e for e in events if e["stage"] == "reporting"]
        self.assertTrue(reporting)
        self.assertEqual(reporting[0]["percent"], 90.0)
        self.assertIn("最长约 1 小时", reporting[0]["detail"])
        self.assertEqual(events[-1]["stage"], "finishing")
        self.assertEqual(events[-1]["label"], "收尾")

    def test_cold_candidate_never_reported_as_verifying(self):
        """普通筛选/不触发深查的候选不得上报 verifying。"""
        events = []
        provider = StubProvider([_cand("无关财经简讯", "https://news.example.com/2")])
        runner = self._runner(providers=[provider], agent=StubAgent(),
                              report=StubReport())
        summary = runner.scan(queries=["冷门话题"], progress_cb=events.append)
        self.assertEqual(summary["counters"]["verified"], 0)
        self.assertNotIn("verifying", [e["stage"] for e in events])
        self.assertEqual(events[-1]["percent"], 100.0)

    def test_empty_query_advances_without_stalling(self):
        events = []
        provider = StubProvider(by_query={"空话题": [], "热门话题": [self._hot()]})
        runner = self._runner(providers=[provider], agent=StubAgent(),
                              report=StubReport())
        summary = runner.scan(queries=["空话题", "热门话题"],
                              progress_cb=events.append)
        self.assertEqual(summary["status"], "completed")
        collecting = [e for e in events if e["stage"] == "collecting"]
        self.assertTrue(any(e.get("query") == "空话题"
                            and e.get("query_index") == 1
                            and e.get("query_total") == 2 for e in collecting))
        self.assertTrue(any(e.get("query_index") == 1 and "0 条候选" in e["detail"]
                            for e in collecting))
        self.assertTrue(any(e.get("query") == "热门话题"
                            and e.get("query_index") == 2
                            and e.get("query_total") == 2 for e in collecting))
        verifying = [e for e in events if e["stage"] == "verifying"]
        self.assertTrue(verifying)
        self.assertTrue(all(e.get("query_index") == 2
                            and e.get("query_total") == 2 for e in verifying))
        percents = [e["percent"] for e in events]
        self.assertEqual(percents, sorted(percents))
        self.assertEqual(percents[-1], 100.0)

    def test_progress_callback_exception_never_breaks_scan(self):
        def boom(_event):
            raise RuntimeError("progress callback boom")

        provider = StubProvider([self._hot()])
        runner = self._runner(providers=[provider], agent=StubAgent(),
                              report=StubReport())
        summary = runner.scan(queries=["热门话题"], progress_cb=boom)
        self.assertEqual(summary["status"], "completed")
        self.assertEqual(len(summary["entries"]), 1)
        self.assertIn("report", summary)

    def test_early_exits_and_cancel_close_progress_cleanly(self):
        def assert_closed(events, label):
            self.assertTrue(events, label)
            percents = [e["percent"] for e in events]
            self.assertEqual(percents, sorted(percents), label)
            self.assertEqual(events[0]["stage"], "preparing", label)
            self.assertEqual(events[0]["percent"], 0.0, label)
            self.assertEqual(events[-1]["stage"], "finishing", label)
            self.assertEqual(events[-1]["percent"], 100.0, label)
            self.assertNotIn("collecting", [e["stage"] for e in events], label)

        # 未授权外部检索 → skipped 早退
        events = []
        runner = self._runner(privacy=PREFS_NO_EXTERNAL,
                              providers=[StubProvider([self._hot()])])
        summary = runner.scan(queries=["热门话题"], progress_cb=events.append)
        self.assertEqual(summary["status"], "skipped")
        assert_closed(events, "skipped")

        # 没有启用监控词 → completed 早退
        events = []
        runner = self._runner()
        summary = runner.scan(progress_cb=events.append)
        self.assertEqual(summary["status"], "completed")
        assert_closed(events, "no-query")

        # 生成前取消 → cancelled（仍进报告/收尾并到 100）
        events = []
        runner = self._runner(providers=[StubProvider([self._hot()])],
                              agent=StubAgent(), report=StubReport())
        summary = runner.scan(queries=["热门话题"],
                              cancel_check=lambda: True,
                              progress_cb=events.append)
        self.assertEqual(summary["status"], "cancelled")
        percents = [e["percent"] for e in events]
        self.assertEqual(percents, sorted(percents))
        self.assertEqual(events[-1]["percent"], 100.0)
        self.assertEqual(events[-1]["stage"], "finishing")

    def test_report_exception_still_closes_progress(self):
        events = []
        runner = self._runner(providers=[StubProvider([self._hot()])],
                              agent=StubAgent(), report=StubReport(raise_exc=True))
        summary = runner.scan(queries=["热门话题"], progress_cb=events.append)
        self.assertEqual(summary["status"], "completed")
        self.assertNotIn("report", summary)
        self.assertTrue(any("巡检报告生成失败" in w for w in summary["warnings"]))
        self.assertEqual(events[-1]["stage"], "finishing")
        self.assertEqual(events[-1]["percent"], 100.0)
        self.assertEqual([e["percent"] for e in events],
                         sorted(e["percent"] for e in events))


if __name__ == "__main__":
    unittest.main(verbosity=2)
