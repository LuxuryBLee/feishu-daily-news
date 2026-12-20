import contextlib
import io
import json
import os
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests

import feishu_news_bot as bot
import knowledge_base as kb


DAY = date(2026, 12, 16)
CATEGORY = "AI与深度学习"
ITEM = {
    "title": "Learning model experiment",
    "link": "https://example.test/experiment",
    "summary": "Synthetic summary",
    "source": "fixture",
}


class DailyNewsTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(contextlib.chdir(self.root))
        stack.enter_context(patch.multiple(kb, ROOT=str(self.root),
                                          KB_DIR=str(self.root / "kb"),
                                          ARCHIVE_DIR=str(self.root / "kb" / "archive"),
                                          DB_PATH=str(self.root / "kb" / "index.sqlite")))
        stack.enter_context(patch.object(kb, "_HAS_NUMPY", False))
        stack.enter_context(patch.object(bot, "client", None))
        stack.enter_context(patch.dict(os.environ, {"FEISHU_WEBHOOK": "", "DRY_RUN": ""},
                                       clear=True))
        self.network = stack.enter_context(
            patch("requests.sessions.Session.request", side_effect=AssertionError("unexpected network")))
        self.sync = stack.enter_context(patch.object(bot, "feishu_sync"))
        self.gather = stack.enter_context(patch.object(bot, "gather", return_value={CATEGORY: [ITEM.copy()]}))
        self.arc = self.root / "kb" / "archive" / "2026"

    def test_preview_uses_real_entry_point_and_never_mutates_or_sends(self):
        self.assertEqual(bot.main(["--dry-run", "--edition-date", DAY.isoformat()]), 0)
        card = json.loads(Path("dry_run_card.json").read_text())
        self.assertIn("2026年12月16日", json.dumps(card, ensure_ascii=False))
        self.assertFalse((self.root / "kb").exists())
        self.sync.sync_to_feishu.assert_not_called()
        self.network.assert_not_called()

    def test_preview_reads_history_without_changing_database(self):
        store = kb.KnowledgeBase()
        store.add_entries(DAY.isoformat(), CATEGORY, [ITEM])
        store.close()
        db = Path(kb.DB_PATH)
        before = (db.read_bytes(), db.stat().st_mtime_ns)
        snapshot = kb.KnowledgeBase(preview=True)
        self.addCleanup(snapshot.close)
        self.assertEqual(snapshot.stats()["total_entries"], 1)
        self.assertEqual(bot.main(["--dry-run"]), 0)
        self.assertEqual((db.read_bytes(), db.stat().st_mtime_ns), before)
        self.assertFalse(Path(kb.ARCHIVE_DIR).exists())

    def test_missing_webhook_fails_before_fetch_or_writes(self):
        self.assertEqual(bot.main([]), 2)
        self.gather.assert_not_called()
        self.network.assert_not_called()
        self.assertFalse((self.root / "kb").exists())

    def test_midnight_gather_still_uses_original_edition_for_card_and_archive(self):
        start = datetime(2026, 12, 15, 15, 59, tzinfo=timezone.utc)
        late = datetime(2026, 12, 15, 16, 1, tzinfo=timezone.utc)
        with patch.object(bot, "datetime", wraps=datetime) as clock, patch.object(bot, "send", return_value=True) as deliver:
            clock.now.side_effect = lambda tz: start.astimezone(tz)
            def gather_across_midnight():
                clock.now.side_effect = lambda tz: late.astimezone(tz)
                return {CATEGORY: [ITEM.copy()]}
            self.gather.side_effect = gather_across_midnight
            with patch.dict(os.environ, {"FEISHU_WEBHOOK": "https://example.test/hook"}):
                self.assertEqual(bot.main([]), 0)
            clock.now.assert_called_once()
            self.assertIn("2026年12月15日", json.dumps(deliver.call_args.args[0], ensure_ascii=False))
            self.assertIn("2026年12月15日", (self.arc / "2026-12-15.md").read_text())
            self.assertFalse((self.arc / "2026-12-16.md").exists())
            self.sync.sync_to_feishu.assert_called_once()
            self.assertEqual(self.sync.sync_to_feishu.call_args.args[0], "2026-12-15")
            with sqlite3.connect(kb.DB_PATH) as conn:
                self.assertEqual(conn.execute("select date from entries").fetchall(), [("2026-12-15",)])

    def test_collision_preserves_all_versions(self):
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1"}), patch.object(bot, "send", return_value=True):
            for title in ("First neural model", "Second neural model", "Third neural model"):
                self.gather.return_value = {CATEGORY: [dict(ITEM, title=title)]}
                self.assertEqual(bot.build_and_send(DAY, webhook="https://example.test/hook"), 0)
        expected = {"2026-12-16.md": "First", "2026-12-16-run-42-1.md": "Second",
                    "2026-12-16-run-42-1-2.md": "Third"}
        self.assertEqual({p.name for p in self.arc.iterdir()}, set(expected))
        for name, title in expected.items():
            self.assertIn(title, (self.arc / name).read_text())

    def test_failed_delivery_fails_run_but_keeps_archive_without_sync_or_history(self):
        with patch.object(bot, "send", return_value=False) as deliver:
            self.assertEqual(bot.build_and_send(DAY, webhook="https://example.test/hook"), 1)
            deliver.assert_called_once()
        self.assertTrue((self.arc / "2026-12-16.md").exists())
        self.sync.sync_to_feishu.assert_not_called()
        with sqlite3.connect(kb.DB_PATH) as conn:
            self.assertEqual(conn.execute("select count(*) from entries").fetchone()[0], 0)

    def test_archive_failure_does_not_send(self):
        with patch.object(kb.KnowledgeBase, "write_markdown_archive", side_effect=OSError), patch.object(bot, "send") as deliver:
            with patch.dict(os.environ, {"FEISHU_WEBHOOK": "https://example.test/hook"}):
                self.assertEqual(bot.main(["--edition-date", DAY.isoformat()]), 1)
            deliver.assert_not_called()

    def test_empty_preview_is_diagnostic_and_fails_without_notifying(self):
        self.gather.return_value = {}
        self.assertEqual(bot.main(["--dry-run"]), 1)
        self.assertTrue(Path("dry_run_card.json").is_file())
        self.sync.sync_to_feishu.assert_not_called()
        self.network.assert_not_called()

    def test_webhook_exception_does_not_echo_credential_or_retry(self):
        webhook = "https://example.test/sensitive-token"
        log = io.StringIO()
        with contextlib.redirect_stdout(log), patch.object(bot.requests, "post",
                side_effect=requests.Timeout(webhook)) as post:
            self.assertFalse(bot.send({}, webhook))
            post.assert_called_once_with(webhook, json={}, timeout=15, allow_redirects=False)
        self.assertNotIn(webhook, log.getvalue())

    def test_noncanonical_attempted_date_is_rejected(self):
        with self.assertRaises(SystemExit) as exc:
            bot.main(["--dry-run", "--edition-date", "20261216"])
        self.assertEqual(exc.exception.code, 2)
        self.gather.assert_not_called()


    def test_card_and_archive_show_source_label_on_truncated_response(self):
        report_path = self.root / "summary.md"
        client = Mock()
        choice = SimpleNamespace(finish_reason="length", message=SimpleNamespace(content="discard this incomplete answer"))
        create = client.chat.completions.create
        create.return_value = SimpleNamespace(choices=[choice])
        with patch.object(bot, "client", client), patch.object(bot, "send", return_value=True) as deliver, \
             patch.dict(os.environ, {"FEISHU_WEBHOOK": "https://example.test/hook",
                                     "GITHUB_STEP_SUMMARY": str(report_path)}):
            self.assertEqual(bot.main(["--edition-date", DAY.isoformat()]), 0)
        create.assert_called_once()
        self.network.assert_not_called()
        deliver.assert_called_once()
        archive = (self.arc / f"{DAY.isoformat()}.md").read_text()
        elements = deliver.call_args.args[0]["card"]["body"]["elements"]
        panel = next(element for element in elements if element["tag"] == "collapsible_panel")
        self.assertIn("来源摘要（非 AI 解读）", panel["header"]["title"]["content"])
        self.assertIn("来源摘要（非 AI 解读）", archive)
        self.assertIn(ITEM["summary"], panel["elements"][0]["content"])
        self.assertNotIn("discard this incomplete answer", archive)
        summary = report_path.read_text()
        self.assertIn("| not-completed | length |", summary)
        self.assertNotIn(ITEM["summary"], summary)


if __name__ == "__main__":
    unittest.main()
