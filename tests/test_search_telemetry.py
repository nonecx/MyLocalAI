# -*- coding: utf-8 -*-
"""Provider-level search telemetry tests; deliberately separate from pipeline tests."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.retrieval import search as search_mod  # noqa: E402


class StubProvider:
    name = "telemetry-stub"

    def __init__(self, response=None, error=None):
        self.response = response or []
        self.error = error
        self.queries = []

    def search(self, query, k=6):
        self.queries.append(query)
        return list(self.response), self.error


class SearchTelemetryTests(unittest.TestCase):
    def setUp(self):
        search_mod._QUERY_CACHE.clear()
        search_mod.clear_source_cooldowns()
        self.addCleanup(search_mod.clear_source_cooldowns)

    def test_provider_variant_calls_report_status_duration_and_hash_only(self):
        provider = StubProvider(error="temporary failure")
        events = []
        with mock.patch.object(search_mod.time, "perf_counter",
                               side_effect=[10.0, 10.025, 10.1, 10.125]):
            result = search_mod.search_all("private query", providers=[provider],
                                           domains=["example.org"], observer=events.append)
        self.assertEqual(len(provider.queries), 2)
        self.assertEqual([event["variant_index"] for event in events], [0, 1])
        self.assertEqual([event["state"] for event in events], ["error", "error"])
        for event in events:
            self.assertAlmostEqual(event["duration_ms"], 25.0)
        for event in events:
            self.assertEqual(event["provider"], provider.name)
            self.assertEqual(event["attempt_count"], 1)
            self.assertNotIn("private query", repr(event))
            self.assertNotIn("temporary failure", repr(event))
        self.assertTrue(result["engines"][provider.name]["error"])

    def test_success_and_blocked_statuses(self):
        good = StubProvider()
        blocked = StubProvider(error="challenge")

        def mark_blocked(query, k=6):
            search_mod.mark_source_blocked(blocked.name, "test challenge", seconds=30)
            return [], "challenge"

        blocked.search = mark_blocked
        events = []
        search_mod.search_all("q", providers=[good, blocked], observer=events.append)
        self.assertEqual([e["state"] for e in events], ["ok", "blocked"])
        self.assertTrue(events[0]["duration_ms"] >= 0)

    def test_unauthorized_returns_without_notifying_observer(self):
        provider = StubProvider()
        events = []
        result = search_mod.search_all("q", providers=[provider], authorized=False,
                                       observer=events.append)
        self.assertTrue(result["blocked"])
        self.assertEqual(provider.queries, [])
        self.assertEqual(events, [])

    def test_observer_disabled_does_not_measure_or_change_search(self):
        provider = StubProvider()
        with mock.patch.object(search_mod.time, "perf_counter",
                               side_effect=AssertionError("telemetry disabled")):
            result = search_mod.search_all("q", providers=[provider])
        self.assertEqual(len(provider.queries), 1)
        self.assertEqual(result["status"], "empty")


if __name__ == "__main__":
    unittest.main()
