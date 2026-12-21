from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch

import source_health as health
import sources


SECTION = "AI与深度学习"
NOW = datetime(2026, 12, 21, 5, 30, tzinfo=timezone.utc)
WINDOW = "2026-11-21:2026-12-21"


def paper(label, published):
    return {
        "title": label,
        "url": "https://example.test/" + label,
        "abstract": "Synthetic abstract",
        "publicationDate": published,
    }


class SemanticScholarTests(unittest.TestCase):
    def setUp(self):
        for guard in (
            patch("requests.sessions.Session.request", side_effect=AssertionError("unexpected network")),
            patch.object(sources, "SS_API_KEY", "fixture-key"),
            patch.object(sources, "_ss_throttle"),
        ):
            guard.start()
            self.addCleanup(guard.stop)

    def test_calendar_window_is_sent_and_validated_with_one_clock_snapshot(self):
        rows = [paper(label, day) for label, day in [
            ("since", "2026-11-21"),
            ("today", "2026-12-21"),
            ("too-old", "2026-11-20"),
            ("future", "2026-12-22"),
            ("malformed", "bad-date"),
            ("compact", "20261122"),
            ("date-time", "2026-11-22T00:00:00"),
            ("unknown", None),
        ]]
        report = health.Report()
        with health.collect(report), patch.object(sources, "datetime", wraps=datetime) as clock, \
             patch.object(sources, "http_get", return_value=Mock(json=lambda: {"data": rows})) as get:
            clock.now.side_effect = [NOW, datetime(2026, 12, 22, tzinfo=timezone.utc)]
            result = health.run_source(SECTION, "Semantic Scholar", sources.fetch_semantic_scholar,
                                       "fixture-query", limit=8)
            clock.now.assert_called_once_with(timezone.utc)
            get.assert_called_once_with(
                "https://api.semanticscholar.org/graph/v1/paper/search",
                headers={"x-api-key": "fixture-key"},
                params={"query": "fixture-query", "fields": "title,abstract,url,publicationDate",
                        "limit": 8, "publicationDateOrYear": WINDOW},
                timeout=30,
            )
        self.assertEqual([item["title"] for item in result], ["since", "today"])
        probe = report.rows[(SECTION, "Semantic Scholar")]
        self.assertEqual((probe.raw, probe.candidates), (len(rows), 2))

    def test_filter_prevents_old_high_relevance_results_from_filling_page(self):
        ranked = [paper("stale-1", "2026-11-01"), paper("stale-2", "2026-11-05"),
                  paper("fresh", "2026-12-20")]

        def search(_url, *, params, **_kwargs):
            matches = ranked
            window = params.get("publicationDateOrYear")
            if window:
                start, end = window.split(":")
                matches = [row for row in matches if start <= row["publicationDate"] <= end]
            return Mock(json=lambda: {"data": matches[:params["limit"]]})

        with patch.object(sources, "datetime", wraps=datetime) as clock, \
             patch.object(sources, "http_get", side_effect=search) as get:
            clock.now.return_value = NOW
            results = sources.fetch_semantic_scholar("fixture-query", limit=2)
            get.assert_called_once()
            self.assertEqual([item["title"] for item in results], ["fresh"])
