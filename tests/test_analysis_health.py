import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import feishu_news_bot as bot
import source_health as health
from test_daily_news import CATEGORY, ITEM


class AnalysisHealthTests(unittest.TestCase):
    def generate(self, choices=None, *, error=None):
        report = health.Report()
        client = Mock()
        create = client.chat.completions.create
        create.return_value = SimpleNamespace(choices=choices)
        create.side_effect = error
        stdout = io.StringIO()
        with patch.object(bot, "client", client), health.collect(report), contextlib.redirect_stdout(stdout):
            analysis = bot.generate_ai_analysis([ITEM], CATEGORY)
        create.assert_called_once()
        return analysis, report, stdout.getvalue()

    def test_completed_answer_preserves_text_but_not_in_summary(self):
        choice = SimpleNamespace(finish_reason="stop",
                                 message=SimpleNamespace(content="正常的中文解读", reasoning_content="private reasoning"))
        analysis, report, _ = self.generate([choice])
        self.assertEqual(analysis.text, "正常的中文解读")
        self.assertFalse(analysis.is_fallback)
        self.assertIn("| generated | stop |", report.markdown())
        self.assertNotIn(analysis.text, report.markdown())
        self.assertNotIn("private reasoning", report.markdown())

    def test_empty_truncated_blocked_and_unknown_replies_use_source_excerpt(self):
        for finish, content, status, reason in [
            ("length", None, "not-completed", "length"),
            ("length", "partial text", "not-completed", "length"),
            ("stop", "  \n ", "blank-content", "stop"),
            ("stop", None, "blank-content", "stop"),
            ("content_filter", "blocked text", "not-completed", "content_filter"),
            ("PRIVATE | finish-value", "unverified text", "not-completed", "—"),
        ]:
            with self.subTest(finish=finish, content=content):
                choice = SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=content))
                analysis, report, log = self.generate([choice])
                self.assertTrue(analysis.is_fallback)
                self.assertIn(ITEM["summary"], analysis.text)
                self.assertIn(f"| {status} | {reason} |", report.markdown())
                self.assertNotIn("PRIVATE", report.markdown() + log)
                self.assertNotIn("partial text", analysis.text)

    def test_absent_choice_and_exception_remain_distinguishable(self):
        for choices, error, status in [
            ([], None, "no-choice"),
            (None, ValueError("private provider error"), "request-error"),
        ]:
            with self.subTest(status=status):
                analysis, report, log = self.generate(choices, error=error)
                self.assertTrue(analysis.is_fallback)
                self.assertIn(f"| {status} | — |", report.markdown())
                self.assertNotIn("private provider error", report.markdown() + log)

    def test_missing_key_and_empty_section_never_make_a_model_call(self):
        report = health.Report()
        with patch.object(bot, "client", None), health.collect(report):
            analysis = bot.generate_ai_analysis([dict(ITEM, summary=None)], CATEGORY)
        self.assertTrue(analysis.is_fallback)
        self.assertIn("来源未提供摘要", analysis.text)
        self.assertIn("| not-configured | — |", report.markdown())
        client = Mock()
        with patch.object(bot, "client", client), health.collect(report):
            self.assertIsNone(bot.generate_ai_analysis([], "自然科学"))
        client.chat.completions.create.assert_not_called()
        self.assertIn("| no-items | — |", report.markdown())
