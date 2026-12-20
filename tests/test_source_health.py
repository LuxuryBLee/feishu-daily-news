from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

import feishu_news_bot as bot
import source_health as health
import sources


SECTION = "AI与深度学习"
RSS = b"""<rss version="2.0"><channel><title>Fixture</title>
<item><title>Quantum model</title><link>https://example.test/a</link>
<pubDate>Sat, 19 Dec 2026 10:00:00 GMT</pubDate><description>Abstract: synthetic fixture</description></item>
</channel></rss>"""


class SourceHealthTests(unittest.TestCase):
    def setUp(self):
        guard = patch("requests.sessions.Session.request", side_effect=AssertionError("unexpected network"))
        guard.start()
        self.addCleanup(guard.stop)

    def test_valid_empty_feed_differs_from_invalid(self):
        report = health.Report()
        with health.collect(report):
            for provider, content in (
                ("Empty", b"<rss><channel><title>Empty</title></channel></rss>"),
                ("Broken", b"<html>not an RSS feed</html>"),
            ):
                with patch.object(sources, "http_get", return_value=Mock(content=content)):
                    self.assertEqual(health.run_source(SECTION, provider, sources.fetch_arxiv_rss, ["cs.AI"]), [])
        self.assertEqual(report.rows[(SECTION, "Empty")].status, "valid-empty")
        self.assertEqual(report.rows[(SECTION, "Broken")].status, "invalid-feed")

    def test_missing_key_rate_limit_and_timeout_have_distinct_status(self):
        report = health.Report()
        with health.collect(report), patch.object(sources.time, "sleep"):
            with patch.object(sources, "SS_API_KEY", ""):
                health.run_source(SECTION, "SS", sources.fetch_semantic_scholar, "fixture")
            with patch.object(sources.requests, "get", return_value=Mock(status_code=429)):
                health.run_source(SECTION, "Rate", sources.fetch_arxiv_rss, ["cs.AI"])
            with patch.object(sources.requests, "get", side_effect=requests.Timeout("private fixture response")):
                health.run_source(SECTION, "Timeout", sources.fetch_arxiv_rss, ["cs.AI"])
        self.assertEqual([x.status for x in report.rows.values()],
                         ["not-configured", "rate-limit", "timeout"])
        self.assertNotIn("private fixture response", report.markdown())

    def test_counts_show_filtering_and_repeats_and_timestamp(self):
        report = health.Report()
        with health.collect(report):
            with patch.object(sources, "http_get", return_value=Mock(content=RSS)):
                items = health.run_source(SECTION, "arXiv", sources.fetch_arxiv_rss, ["cs.AI"])
                denied = health.run_source(SECTION, "Filtered", sources.fetch_arxiv_rss, ["cs.AI"])
            denied[0]["title"] = "election result"
            index = Mock()
            index.filter_new.return_value = []
            self.assertEqual(len(bot.select(items + denied, 1, index, SECTION)), 1)
        row = report.rows[(SECTION, "arXiv")]
        self.assertEqual((row.raw, row.candidates, row.eligible, row.fresh, row.selected, row.repeated),
                         (1, 1, 1, 0, 1, 1))
        self.assertEqual(row.latest, datetime(2026, 12, 19, 10, tzinfo=timezone.utc))
        rejected = report.rows[(SECTION, "Filtered")]
        self.assertEqual((rejected.raw, rejected.candidates, rejected.eligible, rejected.selected),
                         (1, 1, 0, 0))

    def test_no_send_main_writes_actions_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(root / "summary.md")}), \
                 patch.object(bot, "write_preview") as preview, patch.object(bot, "send") as send, \
                 patch.object(bot, "client", None), patch.object(bot, "KnowledgeBase") as kb, \
                 patch.object(sources, "SS_API_KEY", ""), \
                 patch.object(sources, "http_get", return_value=Mock(content=RSS)):
                kb.return_value.filter_new.side_effect = lambda entries, section: entries
                self.assertEqual(bot.main(["--dry-run"]), 0)
                preview.assert_called_once()
                send.assert_not_called()
            content = (root / "summary.md").read_text()
            self.assertIn("arXiv | ok | 1 | 1 | 1 | 1 | 1 | 0", content)
            self.assertIn("Semantic Scholar | not-configured", content)
            self.assertNotIn("example.test", content)


if __name__ == "__main__":
    unittest.main()
