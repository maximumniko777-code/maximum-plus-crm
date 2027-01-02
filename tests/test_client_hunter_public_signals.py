import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from scripts.client_hunter_public_signals import parse_rss, score_signal


class PublicDemandSignalTests(unittest.TestCase):
    def test_parse_rss_extracts_only_public_result_metadata(self):
        xml = """<?xml version="1.0"?>
        <rss><channel><item>
          <title>Шукаю сантехніка в Миколаєві</title>
          <link>https://example.org/public-post</link>
          <pubDate>Fri, 02 Jan 2027 10:00:00 GMT</pubDate>
          <source>Public community</source>
          <description>Do not persist this description or contact details.</description>
        </item></channel></rss>"""
        rows = parse_rss(xml, '"шукаю сантехніка" Миколаїв when:7d')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Шукаю сантехніка в Миколаєві")
        self.assertNotIn("description", rows[0])
        self.assertNotIn("contact", rows[0])

    def test_explicit_local_service_request_is_ranked_for_review(self):
        row = score_signal({
            "title": "Шукаю сантехніка в Миколаєві",
            "url": "https://example.org/public-post",
            "publisher": "Public community",
            "published_at": "",
            "query": '"шукаю сантехніка" Миколаїв when:7d',
        })
        self.assertIsNotNone(row)
        self.assertIn("plumbing_heating", row["categories"])
        self.assertEqual(row["review_status"], "needs_human_review")
        self.assertEqual(row["signal_type"], "public_service_intent_unverified")
        self.assertFalse(row["contact_data_collected"])
        self.assertNotIn("phone", row)
        self.assertNotIn("email", row)

    def test_targeted_local_query_can_match_title_without_city_name(self):
        row = score_signal({
            "title": "Потрібен електрик для заміни проводки",
            "url": "https://example.org/request",
            "query": '"потрібен електрик" Миколаїв when:7d',
        })
        self.assertIsNotNone(row)
        self.assertEqual(row["region_basis"], "targeted_search_query")
        self.assertIn("electrical", row["categories"])

    def test_kherson_request_is_assigned_to_kherson_oblast(self):
        row = score_signal({
            "title": "Потрібен електрик у Херсоні",
            "url": "https://example.org/kherson-request",
            "query": '"потрібен електрик" Херсон when:7d',
        })
        self.assertIsNotNone(row)
        self.assertEqual(row["region"], "kherson")
        self.assertEqual(row["region_label"], "Kherson Oblast")
        self.assertEqual(row["priority"], 2)

    def test_cherkasy_request_is_assigned_to_cherkasy_oblast(self):
        row = score_signal({
            "title": "Шукаю майстра для монтажу бойлера у Черкасах",
            "url": "https://example.org/cherkasy-request",
            "query": '"монтаж бойлера" Черкаси when:7d',
        })
        self.assertIsNotNone(row)
        self.assertEqual(row["region"], "cherkasy")
        self.assertEqual(row["region_label"], "Cherkasy Oblast")
        self.assertEqual(row["priority"], 3)

    def test_mykolaiv_has_highest_region_priority(self):
        row = score_signal({
            "title": "Шукаю сантехніка у Миколаєві",
            "url": "https://example.org/mykolaiv-priority",
            "query": '"шукаю сантехніка" Миколаїв when:7d',
        })
        self.assertIsNotNone(row)
        self.assertEqual(row["priority"], 1)

    def test_region_in_title_overrides_unrelated_search_region(self):
        row = score_signal({
            "title": "Потрібен електрик у Черкасах",
            "url": "https://example.org/region-check",
            "query": '"потрібен електрик" Миколаїв when:7d',
        })
        self.assertIsNotNone(row)
        self.assertEqual(row["region"], "cherkasy")

    def test_business_ad_without_request_intent_is_ignored(self):
        row = score_signal({
            "title": "Послуги сантехніка та монтаж бойлерів у Миколаєві",
            "url": "https://example.org/services",
            "query": "сантехнік Миколаїв",
        })
        self.assertIsNone(row)

    def test_old_result_is_ignored(self):
        old_date = format_datetime(datetime.now(timezone.utc) - timedelta(days=10))
        row = score_signal({
            "title": "Шукаю сантехніка в Миколаєві",
            "url": "https://example.org/old-request",
            "published_at": old_date,
            "query": '"шукаю сантехніка" Миколаїв when:7d',
        })
        self.assertIsNone(row)

    def test_non_http_link_is_ignored(self):
        row = score_signal({
            "title": "Шукаю сантехніка в Миколаєві",
            "url": "javascript:alert(1)",
            "query": '"шукаю сантехніка" Миколаїв when:7d',
        })
        self.assertIsNone(row)


if __name__ == "__main__":
    unittest.main()
