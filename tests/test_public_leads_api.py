import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_ANON_KEY", "test-anon-key")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")

from fastapi.testclient import TestClient
import main


class FakeQuery:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.mode, self.payload, self.filters = "select", None, []
        self.returning = False

    def select(self, *_args, **_kwargs):
        if self.mode == "update":
            self.returning = True
        else:
            self.mode = "select"
        return self

    def insert(self, payload):
        self.mode, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.mode, self.payload = "update", payload
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def maybe_single(self):
        return self

    def in_(self, key, values):
        self.filters.append((key, set(values)))
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        selected = [
            row for row in rows
            if all(row.get(k) in v if isinstance(v, set) else row.get(k) == v for k, v in self.filters)
        ]
        if self.mode == "insert":
            if any(row.get("submission_id") == self.payload["submission_id"] for row in rows):
                raise RuntimeError("duplicate submission_id")
            row = dict(self.payload, id=f"lead-{len(rows)+1}")
            rows.append(row)
            return SimpleNamespace(data=[row])
        if self.mode == "update":
            for row in selected:
                row.update(self.payload)
            return SimpleNamespace(data=selected if self.returning else [])
        return SimpleNamespace(data=selected[0] if self.filters and selected else selected)


class FakeDB:
    def __init__(self):
        self.tables = {"crm_leads": []}

    def table(self, name):
        return FakeQuery(self, name)


class PublicLeadApiTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        for item in (
            patch.object(main, "DB", self.db),
            patch.object(main, "get_direct_client_ip", return_value="203.0.113.10"),
            patch.object(main, "consume_public_lead_rate_limit"),
        ):
            item.start()
            self.addCleanup(item.stop)
        self.client = TestClient(main.app)
        self.payload = {
            "submission_id": "2a1d9c0b-6b0e-4e50-ae16-3a8b4b9f0101",
            "full_name": "Тестовий клієнт",
            "phone": "+380501234567",
            "city": "Миколаїв",
            "request_details": "Потрібна консультація щодо встановлення бойлера",
            "consent": True,
            "utm_source": "google",
            "utm_medium": "organic",
            "utm_campaign": "mykolaiv-home",
            "landing_path": "/services",
        }

    def test_public_request_requires_explicit_consent(self):
        payload = dict(self.payload)
        payload.pop("consent")
        response = self.client.post("/api/public/leads", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.db.tables["crm_leads"], [])

    def test_public_request_stores_lead_and_attribution_without_customer_or_order(self):
        response = self.client.post("/api/public/leads", json=self.payload)
        self.assertEqual(response.status_code, 200, response.text)
        lead = self.db.tables["crm_leads"][0]
        self.assertEqual(lead["source"], "website")
        self.assertEqual(lead["utm_source"], "google")
        self.assertEqual(lead["utm_campaign"], "mykolaiv-home")
        self.assertEqual(lead["status"], "new")
        self.assertTrue(lead["consent_at"])
        self.assertEqual(lead["consent_version"], "contact-request-v1")
        self.assertNotIn("crm_customers", self.db.tables)
        self.assertNotIn("crm_orders", self.db.tables)

    def test_invalid_landing_path_is_rejected_and_source_is_server_controlled(self):
        payload = dict(self.payload, source="telegram", landing_path="/services?phone=private")
        response = self.client.post("/api/public/leads", json=payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.db.tables["crm_leads"], [])

    def test_retry_with_same_submission_id_returns_existing_lead(self):
        first = self.client.post("/api/public/leads", json=self.payload)
        second = self.client.post("/api/public/leads", json=self.payload)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertTrue(second.json()["already_received"])
        self.assertEqual(len(self.db.tables["crm_leads"]), 1)

    def test_lead_inbox_requires_staff_authentication(self):
        response = self.client.get("/api/leads")
        self.assertEqual(response.status_code, 401)

    def test_lead_reporting_requires_staff_authentication(self):
        response = self.client.get("/api/leads/summary")
        self.assertEqual(response.status_code, 401)

    def test_lead_status_change_requires_staff_authentication(self):
        response = self.client.patch(
            "/api/leads/lead-1/status",
            json={"status": "qualified"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.db.tables["crm_leads"], [])

    def test_manager_review_changes_status_without_creating_customer(self):
        self.db.tables["crm_leads"].append({
            "id": "lead-1", "submission_id": self.payload["submission_id"], "status": "new",
        })
        manager = {"user_id": "manager-1", "role": "manager"}
        result = main.update_lead_status("lead-1", main.LeadStatusIn(status="qualified"), manager)
        self.assertEqual(result["status"], "qualified")
        self.assertEqual(self.db.tables["crm_leads"][0]["reviewed_by"], "manager-1")
        self.assertNotIn("crm_customers", self.db.tables)

    def test_manager_can_record_followup_without_changing_status(self):
        self.db.tables["crm_leads"].append({
            "id": "lead-1", "status": "contacted",
            "submission_id": self.payload["submission_id"],
        })
        manager = {"user_id": "manager-1", "role": "manager"}
        result = main.record_lead_interaction("lead-1", manager)
        self.assertTrue(result["ok"])
        self.assertEqual(self.db.tables["crm_leads"][0]["status"], "contacted")
        self.assertIn("reviewed_at", self.db.tables["crm_leads"][0])
        self.assertEqual(self.db.tables["crm_leads"][0]["reviewed_by"], "manager-1")

    def test_manager_cannot_record_followup_for_anonymized_lead(self):
        self.db.tables["crm_leads"].append({
            "id": "lead-expired", "anonymized_at": "2028-01-01T00:00:00+00:00",
        })
        manager = {"user_id": "manager-1", "role": "manager"}
        with self.assertRaises(main.HTTPException) as error:
            main.record_lead_interaction("lead-expired", manager)
        self.assertEqual(error.exception.status_code, 410)

    def test_manager_review_returns_404_for_unknown_lead(self):
        manager = {"user_id": "manager-1", "role": "manager"}
        with self.assertRaises(main.HTTPException) as error:
            main.update_lead_status("missing", main.LeadStatusIn(status="rejected"), manager)
        self.assertEqual(error.exception.status_code, 404)

    def test_manager_cannot_review_an_anonymized_lead(self):
        self.db.tables["crm_leads"].append({
            "id": "lead-expired", "submission_id": None, "status": "new",
            "anonymized_at": "2028-01-01T00:00:00+00:00",
        })
        manager = {"user_id": "manager-1", "role": "manager"}
        with self.assertRaises(main.HTTPException) as error:
            main.update_lead_status("lead-expired", main.LeadStatusIn(status="qualified"), manager)
        self.assertEqual(error.exception.status_code, 410)


    def test_lead_touch_requires_staff_authentication(self):
        response = self.client.post("/api/leads/lead-1/touch")
        self.assertEqual(response.status_code, 401)

    def test_public_request_requires_city(self):
        payload = dict(self.payload)
        payload.pop("city")
        response = self.client.post("/api/public/leads", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.db.tables["crm_leads"], [])

    def test_honeypot_is_checked_server_side_without_persisting_lead(self):
        payload = dict(self.payload, website_url="https://automated.example")
        response = self.client.post("/api/public/leads", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["accepted"])
        self.assertEqual(self.db.tables["crm_leads"], [])

    def test_website_origin_can_preflight_public_lead_post(self):
        response = self.client.options(
            "/api/public/leads",
            headers={
                "Origin": "https://maximum-plus-website.onrender.com",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.headers.get("access-control-allow-origin"),
            "https://maximum-plus-website.onrender.com",
        )
        self.assertIn("POST", response.headers.get("access-control-allow-methods", ""))

    def test_rate_limit_is_applied_to_normal_public_submission(self):
        with patch.object(main, "consume_public_lead_rate_limit") as limiter:
            response = self.client.post("/api/public/leads", json=self.payload)
        self.assertEqual(response.status_code, 200, response.text)
        limiter.assert_called_once()
        self.assertEqual(limiter.call_args.args[1], "203.0.113.10")

    def test_honeypot_submission_is_rate_limited_before_quiet_rejection(self):
        payload = dict(self.payload, website_url="automated")
        with patch.object(main, "consume_public_lead_rate_limit") as limiter:
            response = self.client.post("/api/public/leads", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["accepted"])
        limiter.assert_called_once()

    def test_untrusted_origin_cannot_read_public_lead_api(self):
        response = self.client.options(
            "/api/public/leads",
            headers={
                "Origin": "https://untrusted.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("access-control-allow-origin", response.headers)

    def test_blank_honeypot_does_not_block_a_real_enquiry(self):
        response = self.client.post("/api/public/leads", json=self.payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(len(self.db.tables["crm_leads"]), 1)



    def test_reviewing_same_status_still_records_interaction(self):
        self.db.tables["crm_leads"].append({
            "id": "lead-1", "status": "contacted",
            "submission_id": self.payload["submission_id"],
        })
        manager = {"user_id": "manager-1", "role": "manager"}
        result = main.update_lead_status(
            "lead-1", main.LeadStatusIn(status="contacted"), manager
        )
        self.assertTrue(result["ok"])
        self.assertTrue(result["unchanged"])
        self.assertEqual(self.db.tables["crm_leads"][0]["status"], "contacted")
        self.assertIn("reviewed_at", self.db.tables["crm_leads"][0])
        self.assertEqual(self.db.tables["crm_leads"][0]["reviewed_by"], "manager-1")

    def test_manager_cannot_review_an_anonymized_lead(self):
        self.db.tables["crm_leads"].append({
            "id": "lead-expired", "submission_id": None, "status": "new",
            "customer_id": None, "order_id": None,
            "anonymized_at": "2028-01-01T00:00:00+00:00",
        })
        manager = {"user_id": "manager-1", "role": "manager"}
        with self.assertRaises(main.HTTPException) as error:
            main.update_lead_status("lead-expired", main.LeadStatusIn(status="qualified"), manager)
        self.assertEqual(error.exception.status_code, 410)

    def test_lead_cannot_be_marked_converted_without_real_customer_and_order_links(self):
        self.db.tables["crm_leads"].append({
            "id": "lead-1", "submission_id": self.payload["submission_id"], "status": "qualified",
        })
        manager = {"user_id": "manager-1", "role": "manager"}
        with self.assertRaises(main.HTTPException) as error:
            main.update_lead_status("lead-1", main.LeadStatusIn(status="converted"), manager)
        self.assertEqual(error.exception.status_code, 409)

    def test_lead_cannot_be_converted_if_linked_order_was_reassigned(self):
        self.db.tables["crm_leads"].append({
            "id": "lead-1", "status": "qualified",
            "customer_id": "customer-1", "order_id": "order-1",
        })
        self.db.tables["crm_orders"] = [
            {"id": "order-1", "customer_id": "customer-2"},
        ]
        manager = {"user_id": "manager-1", "role": "manager"}
        with self.assertRaises(main.HTTPException) as error:
            main.update_lead_status("lead-1", main.LeadStatusIn(status="converted"), manager)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.db.tables["crm_leads"][0]["status"], "qualified")

    def test_lead_link_requires_order_to_belong_to_selected_customer(self):
        self.db.tables["crm_leads"].append({"id": "lead-1", "status": "qualified"})
        self.db.tables["crm_customers"] = [{"id": "customer-1"}]
        self.db.tables["crm_orders"] = [{"id": "order-1", "customer_id": "customer-2"}]
        manager = {"user_id": "manager-1", "role": "manager"}
        with self.assertRaises(main.HTTPException) as error:
            main.link_lead_to_crm_records(
                "lead-1", main.LeadLinkIn(customer_id="customer-1", order_id="order-1"), manager
            )
        self.assertEqual(error.exception.status_code, 400)

    def test_lead_link_accepts_matching_existing_customer_and_order(self):
        self.db.tables["crm_leads"].append({"id": "lead-1", "status": "qualified"})
        self.db.tables["crm_customers"] = [{"id": "customer-1"}]
        self.db.tables["crm_orders"] = [{"id": "order-1", "customer_id": "customer-1"}]
        manager = {"user_id": "manager-1", "role": "manager"}
        result = main.link_lead_to_crm_records(
            "lead-1", main.LeadLinkIn(customer_id="customer-1", order_id="order-1"), manager
        )
        self.assertTrue(result["ok"])
        self.assertEqual(self.db.tables["crm_leads"][0]["customer_id"], "customer-1")
        self.assertEqual(self.db.tables["crm_leads"][0]["order_id"], "order-1")

    def test_lead_history_is_staff_only(self):
        response = self.client.get("/api/leads/lead-1/history")
        self.assertEqual(response.status_code, 401)

    def test_lead_link_is_staff_only(self):
        response = self.client.patch(
            "/api/leads/lead-1/link",
            json={"customer_id": "customer-1", "order_id": "order-1"},
        )
        self.assertEqual(response.status_code, 401)

if __name__ == "__main__":
    unittest.main()
