"""End-to-end customer registration, manager approval, account isolation and recovery on disposable local Supabase."""
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.getcwd())

from fastapi.testclient import TestClient
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
ANON_KEY = os.environ["SUPABASE_ANON_KEY"]
SERVICE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]

admin = create_client(SUPABASE_URL, SERVICE_KEY)
import main  # noqa: E402

api = TestClient(main.app, client=("10.231.26.181", 12345), headers={"CF-Connecting-IP": "8.8.8.8"})
PASSWORD = "Local-Test-Password-42!"


def new_phone():
    suffix = f"{uuid.uuid4().int % 1_000_000_000:09d}"
    return "+380" + suffix


def create_manager():
    phone = new_phone()
    email = f"manager-{uuid.uuid4().hex[:12]}@test.invalid"
    created = admin.auth.admin.create_user({
        "email": email,
        "password": PASSWORD,
        "email_confirm": True,
        # Simulate a direct Auth signup with client-controlled customer
        # metadata. It must not create a CRM card outside the trusted CRM API.
        "user_metadata": {
            "full_name": "Тестовий менеджер",
            "phone": phone,
            "account_type": "customer",
        },
    })
    manager = getattr(created, "user", None) or created
    accidental_customer = (
        admin.table("crm_customers")
        .select("id")
        .eq("auth_user_id", manager.id)
        .limit(1)
        .execute()
        .data
        or []
    )
    assert not accidental_customer, accidental_customer
    admin.table("crm_profiles").insert({
        "user_id": manager.id, "full_name": "Тестовий менеджер",
        "phone": phone, "role": "manager", "is_active": True,
    }).execute()
    auth = create_client(SUPABASE_URL, ANON_KEY)
    signed_in = auth.auth.sign_in_with_password({"email": email, "password": PASSWORD})
    assert signed_in.session and signed_in.session.access_token
    return manager.id, {"Authorization": f"Bearer {signed_in.session.access_token}"}



def test_concurrent_registration_approval(manager_headers):
    phone = new_phone()
    response = api.post("/api/public/customer-registration", json={
        "full_name": "Concurrent Approval Test", "phone": phone, "password": PASSWORD,
    })
    assert response.status_code == 200, response.text
    registration = (
        admin.table("crm_customer_registrations")
        .select("id,auth_user_id")
        .eq("phone", phone)
        .single()
        .execute()
        .data
    )
    payload = {
        "verification_method": "in_person",
        "evidence_reference": "CASE-CONCURRENT-001",
        "verification_notes": "Concurrent approval integration test",
        "identity_verified": True,
    }

    def approve():
        return api.post(
            f"/api/customer-registrations/{registration['id']}/approve",
            headers=manager_headers,
            json=payload,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _n: approve(), range(2)))
    assert all(item.status_code in (200, 409) for item in responses), [
        (item.status_code, item.text) for item in responses
    ]

    final_registration = (
        admin.table("crm_customer_registrations")
        .select("status,customer_id,approval_claimed_at")
        .eq("id", registration["id"])
        .single()
        .execute()
        .data
    )
    assert final_registration["status"] == "approved", final_registration
    assert final_registration["customer_id"], final_registration
    assert final_registration["approval_claimed_at"] is None, final_registration

    customer_rows = (
        admin.table("crm_customers")
        .select("id")
        .eq("auth_user_id", registration["auth_user_id"])
        .execute()
        .data
        or []
    )
    assert len(customer_rows) == 1, customer_rows
    audit_events = (
        admin.table("crm_audit_logs")
        .select("id")
        .eq("entity_type", "customer_registration")
        .eq("entity_id", registration["id"])
        .eq("action", "customer_registration_identity_verified")
        .execute()
        .data
        or []
    )
    assert len(audit_events) == 1, audit_events


def create_customer(label, create_legacy_card=False):
    phone = new_phone()
    legacy = None
    if create_legacy_card:
        legacy = admin.table("crm_customers").insert({
            "full_name": label, "phone": phone, "city": "Миколаїв",
            "notes": "Legacy record; must not be auto-linked by phone.",
        }).execute().data[0]

    response = api.post("/api/public/customer-registration", json={
        "full_name": label, "phone": phone, "password": PASSWORD,
    })
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "pending", response.json()
    registration = (
        admin.table("crm_customer_registrations")
        .select("id,status,auth_user_id,customer_id")
        .eq("phone", phone)
        .single()
        .execute()
        .data
    )
    assert registration["status"] == "pending", registration
    assert registration["customer_id"] is None, registration
    no_customer_yet = (
        admin.table("crm_customers")
        .select("id")
        .eq("auth_user_id", registration["auth_user_id"])
        .limit(1)
        .execute()
        .data
        or []
    )
    assert not no_customer_yet, no_customer_yet

    # Pending accounts must not access customer data before manager review.
    email = main.customer_auth_email(phone)
    auth = create_client(SUPABASE_URL, ANON_KEY)
    signed_in = auth.auth.sign_in_with_password({"email": email, "password": PASSWORD})
    assert signed_in.session and signed_in.session.access_token
    pending_headers = {"Authorization": f"Bearer {signed_in.session.access_token}"}
    pending_profile = api.post("/api/customer-account/profile", headers=pending_headers, json={})
    assert pending_profile.status_code in (401, 403), pending_profile.text

    _, manager_headers = create_manager()
    invalid_approval = api.post(
        f"/api/customer-registrations/{registration['id']}/approve",
        headers=manager_headers,
        json={
            "verification_method": "in_person",
            "evidence_reference": "CASE-REG-INVALID",
            "verification_notes": "Identity check attempted",
            "identity_verified": False,
        },
    )
    assert invalid_approval.status_code == 422, invalid_approval.text
    still_pending = (
        admin.table("crm_customer_registrations")
        .select("status")
        .eq("id", registration["id"])
        .single()
        .execute()
        .data
    )
    assert still_pending["status"] == "pending", still_pending

    approved = api.post(
        f"/api/customer-registrations/{registration['id']}/approve",
        headers=manager_headers,
        json={
            "verification_method": "in_person",
            "evidence_reference": "CASE-REG-VERIFIED-001",
            "verification_notes": "Identity independently checked in person",
            "identity_verified": True,
        },
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved", approved.json()

    registration = (
        admin.table("crm_customer_registrations")
        .select("id,status,auth_user_id,customer_id")
        .eq("phone", phone)
        .single()
        .execute()
        .data
    )
    assert registration["status"] == "approved", registration
    assert registration["customer_id"], registration
    identity_events = (
        admin.table("crm_audit_logs")
        .select("action,actor_user_id,entity_id,details")
        .eq("entity_type", "customer_registration")
        .eq("entity_id", registration["id"])
        .execute()
        .data
        or []
    )
    assert any(
        event["action"] == "customer_registration_identity_verified"
        and event["actor_user_id"]
        and event["details"].get("verification_method") == "in_person"
        and event["details"].get("evidence_reference") == "CASE-REG-VERIFIED-001"
        for event in identity_events
    ), identity_events
    if legacy:
        still_unlinked = (
            admin.table("crm_customers")
            .select("auth_user_id")
            .eq("id", legacy["id"])
            .single()
            .execute()
            .data
        )
        assert still_unlinked["auth_user_id"] is None, still_unlinked
    signed_in = auth.auth.sign_in_with_password({"email": email, "password": PASSWORD})
    assert signed_in.session and signed_in.session.access_token
    return {
        "user_id": registration["auth_user_id"],
        "phone": phone,
        "token": signed_in.session.access_token,
        "headers": {"Authorization": f"Bearer {signed_in.session.access_token}"},
        "customer_id": registration["customer_id"],
        "legacy": legacy,
    }


def test_registration_rate_limits():
    # The public endpoint counts attempts by normalized phone number, even
    # when duplicate-registration validation rejects the subsequent attempts.
    phone = new_phone()
    for attempt in range(6):
        response = api.post("/api/public/customer-registration", json={
            "full_name": "Rate Limit Test",
            "phone": phone,
            "password": PASSWORD,
        })
        if attempt == 0:
            assert response.status_code == 200, response.text
        elif attempt < 5:
            assert response.status_code == 409, response.text
        else:
            assert response.status_code == 429, response.text

    # The limiter receives the normalized phone and the validated visitor IP.
    captured = {}
    original_rpc = main.DB.rpc

    class FakeResult:
        data = True

    class FakeCall:
        def execute(self):
            return FakeResult()

    def fake_rpc(name, params):
        captured["name"] = name
        captured["params"] = params
        return FakeCall()

    main.DB.rpc = fake_rpc
    try:
        main.consume_customer_registration_rate_limit(new_phone(), "8.8.8.8")
        params = captured["params"]
        assert captured["name"] == "consume_customer_registration_rate_limit"
        assert len(params["p_keys"]) == 3, params
        assert params["p_limits"] == [10000, 25, 5], params
        assert params["p_window_seconds"] == [86400, 900, 3600], params
    finally:
        main.DB.rpc = original_rpc

    global_key = main.customer_registration_rate_key("global-test", uuid.uuid4().hex)
    phone_key = main.customer_registration_rate_key("phone-test", uuid.uuid4().hex)
    quota_args = {
        "p_keys": [global_key, phone_key],
        "p_limits": [2, 5],
        "p_window_seconds": [86400, 3600],
    }
    assert admin.rpc("consume_customer_registration_rate_limit", quota_args).execute().data is True
    assert admin.rpc("consume_customer_registration_rate_limit", quota_args).execute().data is True
    assert admin.rpc("consume_customer_registration_rate_limit", quota_args).execute().data is False

def test_registration_limiter_fails_closed():
    original_rpc = main.DB.rpc

    class FakeResult:
        def __init__(self, data):
            self.data = data

    class FakeCall:
        def __init__(self, data=None, error=None):
            self.data = data
            self.error = error

        def execute(self):
            if self.error:
                raise self.error
            return FakeResult(self.data)

    try:
        main.DB.rpc = lambda *_args, **_kwargs: FakeCall(error=RuntimeError("simulated database outage"))
        unavailable = api.post("/api/public/customer-registration", json={
            "full_name": "Unavailable Limiter",
            "phone": new_phone(),
            "password": PASSWORD,
        })
        assert unavailable.status_code == 503, unavailable.text

        main.DB.rpc = lambda *_args, **_kwargs: FakeCall(data=False)
        limited = api.post("/api/public/customer-registration", json={
            "full_name": "Rate Limited",
            "phone": new_phone(),
            "password": PASSWORD,
        })
        assert limited.status_code == 429, limited.text
    finally:
        main.DB.rpc = original_rpc


def main_test():
    test_registration_rate_limits()
    test_registration_limiter_fails_closed()
    manager_id, manager_headers = create_manager()
    test_concurrent_registration_approval(manager_headers)

    allowed = api.options(
        "/api/customer-account/profile",
        headers={
            "Origin": "https://maximum-plus-website.onrender.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.headers.get("access-control-allow-origin") == "https://maximum-plus-website.onrender.com"

    denied = api.options(
        "/api/customer-account/profile",
        headers={
            "Origin": "https://untrusted.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert "access-control-allow-origin" not in denied.headers

    customer_a = create_customer("Тестовий клієнт А", create_legacy_card=True)
    customer_b = create_customer("Тестовий клієнт Б")

    missing = api.get("/api/customer-account/orders")
    assert missing.status_code == 401, missing.text
    invalid = api.get("/api/customer-account/orders", headers={"Authorization": "Bearer invalid-token"})
    assert invalid.status_code == 401, invalid.text

    profile_a = api.post("/api/customer-account/profile", headers=customer_a["headers"], json={})
    profile_b = api.post("/api/customer-account/profile", headers=customer_b["headers"], json={})
    assert profile_a.status_code == 200, profile_a.text
    assert profile_b.status_code == 200, profile_b.text
    assert profile_a.json()["customer_id"] == customer_a["customer_id"]
    assert profile_b.json()["customer_id"] == customer_b["customer_id"]
    assert profile_a.json()["customer_id"] != profile_b.json()["customer_id"]
    assert profile_a.json()["phone"] == customer_a["phone"]

    repeat = api.post("/api/customer-account/profile", headers=customer_a["headers"], json={})
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["customer_id"] == customer_a["customer_id"]

    admin.table("crm_orders").insert([
        {"customer_id": customer_a["customer_id"], "source": "website", "description": "Order A", "total_amount": 100},
        {"customer_id": customer_b["customer_id"], "source": "website", "description": "Order B", "total_amount": 200},
    ]).execute()

    pending_phone = new_phone()
    pending_email = main.customer_auth_email(pending_phone)
    pending_user = admin.auth.admin.create_user({
        "email": pending_email, "password": PASSWORD, "email_confirm": True,
        "user_metadata": {"full_name": "Pending Customer", "phone": pending_phone},
    })
    pending_user = getattr(pending_user, "user", None) or pending_user
    admin.table("crm_customer_registrations").insert({
        "auth_user_id": pending_user.id, "full_name": "Pending Customer",
        "phone": pending_phone, "status": "pending",
    }).execute()
    pending_auth = create_client(SUPABASE_URL, ANON_KEY)
    pending_session = pending_auth.auth.sign_in_with_password({
        "email": pending_email, "password": PASSWORD,
    })
    assert pending_session.session
    pending_orders = api.get("/api/customer-account/orders", headers={
        "Authorization": f"Bearer {pending_session.session.access_token}",
    })
    assert pending_orders.status_code == 403, pending_orders.text

    orders_a = api.get("/api/customer-account/orders", headers=customer_a["headers"])
    orders_b = api.get("/api/customer-account/orders", headers=customer_b["headers"])
    assert orders_a.status_code == 200 and orders_b.status_code == 200
    assert [x["description"] for x in orders_a.json()] == ["Order A"]
    assert [x["description"] for x in orders_b.json()] == ["Order B"]

    service_request = api.post("/api/customer-account/service-requests", headers=customer_a["headers"], json={
        "service_type": "both",
        "city": "Миколаїв",
        "address": "Вулиця Інтеграційна, 15",
        "preferred_time": "після 15:00",
        "notes": "Інтеграційна перевірка доставки та монтажу",
    })
    assert service_request.status_code == 200, service_request.text
    service_payload = service_request.json()
    assert service_payload["ok"] is True, service_payload
    assert service_payload["status"] == "unassigned", service_payload
    assert service_payload["order_number"], service_payload
    requests_a = api.get("/api/customer-account/service-requests", headers=customer_a["headers"])
    requests_b = api.get("/api/customer-account/service-requests", headers=customer_b["headers"])
    assert requests_a.status_code == 200 and requests_b.status_code == 200
    assert len(requests_a.json()) == 1, requests_a.text
    assert requests_a.json()[0]["id"] == service_payload["request_id"]
    assert "Вулиця Інтеграційна, 15" in requests_a.json()[0]["description"]
    assert requests_b.json() == [], requests_b.text
    manager_jobs = api.get("/api/jobs", headers=manager_headers)
    assert manager_jobs.status_code == 200, manager_jobs.text
    created_task = next((job for job in manager_jobs.json() if job["id"] == service_payload["request_id"]), None)
    assert created_task is not None, manager_jobs.text
    assert created_task["status"] == "unassigned", created_task
    assert "Інтеграційна перевірка доставки та монтажу" in created_task["description"]
    
    legacy = customer_a["legacy"]
    legacy_order = admin.table("crm_orders").insert({
        "customer_id": legacy["id"], "source": "legacy",
        "description": "Historical order", "total_amount": 75,
    }).execute().data[0]
    delivery = admin.table("crm_delivery_notes").insert({"customer_id": legacy["id"]}).execute().data[0]
    legacy_registration = admin.table("crm_customer_registrations").insert({
        "auth_user_id": manager_id, "full_name": "Legacy reference",
        "phone": new_phone(), "status": "legacy", "customer_id": legacy["id"],
    }).execute().data[0]

    linked = api.post("/api/customer-account/legacy-link", headers=manager_headers, json={
        "customer_id": legacy["id"], "auth_user_id": customer_a["user_id"],
        "verification_method": "in_person", "evidence_reference": "CASE-LEGACY-001",
        "verification_notes": "Identity independently verified", "identity_verified": True,
    })
    assert linked.status_code == 200, linked.text
    assert linked.json()["customer_id"] == customer_a["customer_id"]

    merged = admin.table("crm_customers").select("merged_into_customer_id").eq("id", legacy["id"]).single().execute().data
    assert merged["merged_into_customer_id"] == customer_a["customer_id"]
    moved_order = admin.table("crm_orders").select("customer_id").eq("id", legacy_order["id"]).single().execute().data
    assert moved_order["customer_id"] == customer_a["customer_id"]
    moved_delivery = admin.table("crm_delivery_notes").select("customer_id").eq("id", delivery["id"]).single().execute().data
    assert moved_delivery["customer_id"] == customer_a["customer_id"]
    moved_registration = admin.table("crm_customer_registrations").select("customer_id").eq("id", legacy_registration["id"]).single().execute().data
    assert moved_registration["customer_id"] == customer_a["customer_id"]
    history = api.get("/api/customer-account/orders", headers=customer_a["headers"])
    assert any(item["description"] == "Historical order" for item in history.json())

    reset_issue = api.post("/api/customer-account/password-reset/issue", headers=manager_headers, json={
        "auth_user_id": customer_a["user_id"], "verification_method": "in_person",
        "evidence_reference": "CASE-RESET-001", "verification_notes": "Identity independently verified",
        "identity_verified": True,
    })
    assert reset_issue.status_code == 200, reset_issue.text
    code = reset_issue.json()["recovery_code"]
    new_password = "New-Local-Password-42!"
    completed = api.post("/api/customer-account/password-reset/complete", json={
        "token": code, "new_password": new_password,
    })
    assert completed.status_code == 200, completed.text
    replay = api.post("/api/customer-account/password-reset/complete", json={
        "token": code, "new_password": "Another-Local-Password-42!",
    })
    assert replay.status_code == 400, replay.text

    auth = create_client(SUPABASE_URL, ANON_KEY)
    recovered = auth.auth.sign_in_with_password({
        "email": main.customer_auth_email(customer_a["phone"]),
        "password": new_password,
    })
    assert recovered.user and recovered.user.id == customer_a["user_id"]
    print("PASS: automatic registration approval, phone/password login, profile sync, order isolation, verified legacy merge and one-time recovery")


if __name__ == "__main__":
    main_test()
