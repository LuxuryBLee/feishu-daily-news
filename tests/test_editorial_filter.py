"""Regression cases for common short-word substring false positives."""
import unittest
from unittest.mock import Mock

import feishu_news_bot as bot


class EditorialFilterTests(unittest.TestCase):
    def test_science_terms_are_not_mistaken_for_unrelated_topics(self):
        for title in (
            "An antipodal formulation for spherical optimization",
            "Updating neural-network weights with streaming data",
            "Signal acquisition for wearable sensors",
            "Radiocarbon dating of archaeological samples",
        ):
            with self.subTest(title=title):
                self.assertTrue(bot.is_technical(title))

    def test_explicit_corporate_and_relationship_news_is_still_filtered(self):
        for title in (
            "Company prepares its IPO",
            "A record year for IPOs",
            "在线服务商IPO传闻",
            "The best online dating apps",
            "Corporate acquisition closes",
            "Mergers and acquisitions rebound",
        ):
            with self.subTest(title=title):
                self.assertFalse(bot.is_technical(title))

    def test_select_preserves_real_technical_candidate_but_not_business_item(self):
        index = Mock()
        index.filter_new.side_effect = lambda entries, section: entries
        items = [
            {"title": "Signal acquisition", "summary": "New data collection algorithm",
             "link": "https://example.test/technical"},
            {"title": "Cloud service news", "summary": "A corporate acquisition was announced",
             "link": "https://example.test/business"},
        ]
        self.assertEqual([x["link"] for x in bot.select(items, 5, index, "计算机科学与系统")],
                         ["https://example.test/technical"])
