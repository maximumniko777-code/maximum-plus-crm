import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from scripts.client_hunter_public_signals import (
    REGIONS, SEARCH_QUERIES, parse_rss, score_signal,
)


class PublicDemandSignalTests(unittest.TestCase):
    def test_search_expanded_to_all_regions_and_service_intents(self):
        self.assertEqual(len(REGIONS), 6)
        self.assertEqual(len(SEARCH_QUERIES), 72)
        self.assertTrue(any("монтаж бойлера" in query for query in SEARCH_QUERIES))
        self.assertTrue(any("заміна труб" in query for query in SEARCH_QUERIES))
        self.assertTrue(any("Черкаси" in query for query in SEARCH_QUERIES))
        self.assertTrue(any("Південноукраїнськ" in query for query in SEARCH_QUERIES))


    def test_search_queries_are_ukrainian_only(self):
        forbidden = (
            "\u0438\u0449\u0443", "\u043d\u0443\u0436\u0435\u043d",
            "\u043c\u0430\u0441\u0442\u0435\u0440", "\u0441\u0442\u0438\u0440\u0430\u043b\u044c\u043d\u0430\u044f",
            "\u043c\u0438\u043a\u043e\u043b\u0430\u0435\u0432", "odessa",
        )
        combined = "\\n".join(SEARCH_QUERIES).casefold()
        for term in forbidden:
            self.assertNotIn(term, combined)

    def test_parse_rss_extracts_only_public_result_metadata(self):
        xml = """<?xml version="1.0"?>
        <rss><channel><item>
          <title>Шукаю сантехніка в Миколаєві</title>
          <link>https://example.org/public-post</link>
          <pubDate>Fri, 02 Jan 2027 10:00:00 GMT</pubDate>
          <source>Public community</source>
          <description>Do not persist this description or contact details.</description>
        </item></channel></rss>"""
        rows = parse_rss(xml, '"шукаю сантехніка" Миколаїв when:8d')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Шукаю сантехніка в Миколаєві")
        self.assertNotIn("description", rows[0])
        self.assertNotIn("contact", rows[0])

    def test_mykolaiv_explicit_service_request(self):
        row = score_signal({"title": "Шукаю сантехніка в Миколаєві",
                            "url": "https://example.org/a",
                            "query": '"шукаю сантехніка" "Миколаїв" when:8d'})
        self.assertEqual(row["region"], "mykolaiv")
        self.assertIn("plumbing_heating", row["categories"])
        self.assertFalse(row["contact_data_collected"])

    def test_kherson_and_satellite_city_requests(self):
        for title, expected in (("Потрібен електрик у Херсоні", "kherson"),
                                ("Шукаю майстра у Бериславі для ремонту", "kherson")):
            row = score_signal({"title": title, "url": "https://example.org/" + expected,
                                "query": '"потрібен електрик" "Херсон" when:8d'})
            self.assertEqual(row["region"], expected)

    def test_odesa_and_satellite_city_requests(self):
        row = score_signal({"title": "Шукаю електрика у Чорноморську",
                            "url": "https://example.org/odesa",
                            "query": '"шукаю електрика" "Одеса" when:8d'})
        self.assertEqual(row["region"], "odesa")

    def test_cherkasy_satellite_city_request(self):
        row = score_signal({"title": "Шукаю майстра для монтажу бойлера в Умані",
                            "url": "https://example.org/uman",
                            "query": '"монтаж бойлера" "Умань" when:8d'})
        self.assertEqual(row["region"], "cherkasy")
        self.assertIn("installation_delivery", row["categories"])

    def test_dnipropetrovsk_and_kirovohrad_regions(self):
        for title, query, expected in (
            ("Потрібен електрик у Кривому Розі", '"потрібен електрик" "Дніпро"', "dnipropetrovsk"),
            ("Шукаю сантехніка в Олександрії", '"шукаю сантехніка" "Олександрія"', "kirovohrad"),
        ):
            row = score_signal({"title": title, "url": "https://example.org/" + expected, "query": query})
            self.assertEqual(row["region"], expected)

    def test_region_in_title_overrides_unrelated_search_region(self):
        row = score_signal({"title": "Потрібен електрик у Черкасах",
                            "url": "https://example.org/region-check",
                            "query": '"потрібен електрик" "Миколаїв" when:8d'})
        self.assertEqual(row["region"], "cherkasy")

    def test_business_ad_without_request_intent_is_ignored(self):
        row = score_signal({"title": "Послуги сантехніка та монтаж бойлерів у Миколаєві",
                            "url": "https://example.org/services", "query": "сантехнік Миколаїв"})
        self.assertIsNone(row)

    def test_old_result_is_ignored(self):
        old_date = format_datetime(datetime.now(timezone.utc) - timedelta(days=10))
        row = score_signal({"title": "Шукаю сантехніка в Миколаєві",
                            "url": "https://example.org/old", "published_at": old_date,
                            "query": '"шукаю сантехніка" "Миколаїв" when:8d'})
        self.assertIsNone(row)

    def test_non_http_link_is_ignored(self):
        row = score_signal({"title": "Шукаю сантехніка в Миколаєві",
                            "url": "javascript:alert(1)",
                            "query": '"шукаю сантехніка" "Миколаїв" when:8d'})
        self.assertIsNone(row)


if __name__ == "__main__":
    unittest.main()
