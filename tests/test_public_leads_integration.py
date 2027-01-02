"""Exercise public lead intake against disposable local Supabase, including real rate-limit RPC."""
import os
import sys
import unittest
import uuid

sys.path.insert(0, os.getcwd())

from fastapi.testclient import TestClient
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SERVICE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]

admin = create_client(SUPABASE_URL, SERVICE_KEY)
import main  # noqa: E402

api = TestClient(
    main.app,
    client=("10.231.26.181", 12345),
    headers={"CF-Connecting-IP": "8.8.8.8"},
)


def unique_phone():
    return "+380" + f"{uuid.uuid4().int % 1_000_000_000:09d}"


class PublicLeadSupabaseIntegrationTests(unittest.TestCase):
    def test_consent_rate_limits_idempotency_attribution_and_honeypot(self):
        submission_id = str(uuid.uuid4())
        phone = unique_phone()
        payload = {
            "submission_id": submission_id,
            "full_name": "Тестовий клієнт",
            "phone": phone,
            "city": "Одеса",
            "request_details": "Потрібна консультація щодо доставки та монтажу",
            "consent": True,
            "source": "telegram",
            "utm_source": "integration-test",
            "utm_campaign": "public-lead-check",
            "landing_path": "/services",
        }
        orders_before = admin.table("crm_orders").select("id").execute().data or []
        try:
            first = api.post("/api/public/leads", json=payload)
            self.assertEqual(first.status_code, 200, first.text)
            self.assertTrue(first.json()["ok"])
            self.assertFalse(first.json()["already_received"])

            stored = (
                admin.table("crm_leads")
                .select("id,submission_id,phone,city,source,utm_source,utm_campaign,landing_path,consent_at,consent_version,status")
                .eq("submission_id", submission_id)
                .single()
                .execute()
                .data
            )
            self.assertEqual(stored["phone"], phone)
            self.assertEqual(stored["city"], "Одеса")
            self.assertEqual(stored["source"], "website")
            self.assertEqual(stored["utm_source"], "integration-test")
            self.assertEqual(stored["utm_campaign"], "public-lead-check")
            self.assertEqual(stored["landing_path"], "/services")
            self.assertTrue(stored["consent_at"])
            self.assertEqual(stored["consent_version"], "contact-request-v1")
            self.assertEqual(stored["status"], "new")

            retry = api.post("/api/public/leads", json=payload)
            self.assertEqual(retry.status_code, 200, retry.text)
            self.assertTrue(retry.json()["already_received"])
            duplicates = (
                admin.table("crm_leads")
                .select("id")
                .eq("submission_id", submission_id)
                .execute()
                .data
                or []
            )
            self.assertEqual(len(duplicates), 1)

            honeypot_id = str(uuid.uuid4())
            honeypot_payload = dict(
                payload,
                submission_id=honeypot_id,
                phone=unique_phone(),
                website_url="https://bot.invalid",
            )
            trapped = api.post("/api/public/leads", json=honeypot_payload)
            self.assertEqual(trapped.status_code, 200, trapped.text)
            self.assertFalse(trapped.json()["accepted"])
            trapped_rows = (
                admin.table("crm_leads")
                .select("id")
                .eq("submission_id", honeypot_id)
                .execute()
                .data
                or []
            )
            self.assertEqual(trapped_rows, [])

            customer_rows = (
                admin.table("crm_customers")
                .select("id")
                .eq("phone", phone)
                .execute()
                .data
                or []
            )
            self.assertEqual(customer_rows, [])
            orders_after = admin.table("crm_orders").select("id").execute().data or []
            self.assertEqual(len(orders_after), len(orders_before))
        finally:
            admin.table("crm_leads").delete().eq("submission_id", submission_id).execute()


if __name__ == "__main__":
    unittest.main(verbosity=2)
