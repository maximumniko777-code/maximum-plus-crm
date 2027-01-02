import unittest

from scripts.client_hunter_prozorro import score_tender


class ClientHunterScoringTests(unittest.TestCase):
    def test_mykolaiv_heating_tender_is_ranked(self):
        row = score_tender({
            "id": "public-id-1",
            "status": "active.tendering",
            "title": "Поточний ремонт системи опалення",
            "description": "Заміна труб та радіаторів",
            "procuringEntity": {
                "name": "Комунальне підприємство",
                "address": {"region": "Миколаївська область", "locality": "Миколаїв"},
            },
            "items": [{
                "description": "Труби для опалення",
                "classification": {"id": "44163100-1"},
            }],
            "value": {"amount": 120000, "currency": "UAH"},
            "dateModified": "2027-01-02T10:00:00+02:00",
        })
        self.assertIsNotNone(row)
        self.assertTrue(row["region_match"])
        self.assertIn("plumbing_heating", row["categories"])
        self.assertEqual(row["source"], "prozorro")
        self.assertEqual(row["review_status"], "needs_human_review")

    def test_irrelevant_tender_is_ignored(self):
        row = score_tender({
            "id": "public-id-2",
            "status": "active.tendering",
            "title": "Постачання канцелярських товарів",
            "description": "Папір та ручки",
            "procuringEntity": {"address": {"region": "Миколаївська область"}},
            "items": [],
        })
        self.assertIsNone(row)

    def test_closed_tender_is_ignored_even_if_keyword_matches(self):
        row = score_tender({
            "id": "public-id-3",
            "status": "complete",
            "title": "Закупівля бойлера",
            "procuringEntity": {"address": {"region": "Миколаївська область"}},
            "items": [],
        })
        self.assertIsNone(row)

    def test_odesa_electrical_tender_is_ranked_but_not_first_region(self):
        row = score_tender({
            "id": "public-id-4",
            "status": "active.tendering",
            "title": "Постачання електричних кабелів",
            "procuringEntity": {
                "name": "Установа",
                "address": {"region": "Одеська область", "locality": "Одеса"},
            },
            "items": [{"classification": {"id": "31320000-5"}}],
        })
        self.assertIsNotNone(row)
        self.assertFalse(row["region_match"])
        self.assertIn("electrical", row["categories"])


if __name__ == "__main__":
    unittest.main()
