"""End-to-end customer registration, manager approval, account isolation and recovery on disposable local Supabase."""
import os
import sys
import uuid

sys.path.insert(0, os.getcwd())

from fastapi.testclient import TestClient
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
ANON_KEY = os.environ["SUPABASE_ANON_KEY"]
SERVICE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]

admin = create_client(SUPABASE_URL, SERVICE_KEY)
import main  # noqa: E402

api = TestClient(main.app)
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
        "user_metadata": {"full_name": "Тестовий менеджер", "phone": phone},
    })
    manager = getattr(created, "user", None) or created
    admin.table("crm_profiles").insert({
        "user_id": manager.id, "full_name": "Тестовий менеджер",
        "phone": phone, "role": "manager", "is_active": True,
    }).execute()
    auth = create_client(SUPABASE_URL, ANON_KEY)
    signed_in = auth.auth.sign_in_with_password({"email": email, "password": PASSWORD})
    assert signed_in.session and signed_in.session.access_token
    return manager.id, {"Authorization": f"Bearer {signed_in.session.access_token}"}


def create_customer(label, manager_headers, create_legacy_card=False):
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
    registration = (
        admin.table("crm_customer_registrations")
        .select("id,status,auth_user_id")
        .eq("phone", phone)
        .single()
        .execute()
        .data
    )
    assert registration["status"] == "pending"
    approval = api.post(
        f"/api/customer-registrations/{registration['id']}/approve",
        headers=manager_headers,
    )
    assert approval.status_code == 200, approval.text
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
    email = main.customer_auth_email(phone)
    auth = create_client(SUPABASE_URL, ANON_KEY)
    signed_in = auth.auth.sign_in_with_password({"email": email, "password": PASSWORD})
    assert signed_in.session and signed_in.session.access_token
    return {
        "user_id": registration["auth_user_id"],
        "phone": phone,
        "token": signed_in.session.access_token,
        "headers": {"Authorization": f"Bearer {signed_in.session.access_token}"},
        "customer_id": approval.json()["customer_id"],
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

    # The database function enforces a shared IP counter atomically across
    # distinct phone keys; the third request must be denied at a limit of two.
    ip_key = main.customer_registration_rate_key("ip", "198.51.100.77")
    outcomes = []
    for _ in range(3):
        phone_key = main.customer_registration_rate_key("phone", new_phone())
        result = admin.rpc("consume_customer_registration_rate_limit", {
            "p_keys": [phone_key, ip_key],
            "p_limits": [5, 2],
            "p_window_seconds": [3600, 900],
        }).execute().data
        outcomes.append(result)
    assert outcomes == [True, True, False], outcomes

    # Concurrent requests sharing one IP must not exceed the atomic database limit.
    from concurrent.futures import ThreadPoolExecutor
    concurrent_ip_key = main.customer_registration_rate_key("ip", "198.51.100.88")

    def consume_concurrent_ip(_):
        client = create_client(SUPABASE_URL, SERVICE_KEY)
        phone_key = main.customer_registration_rate_key("phone", new_phone())
        return client.rpc("consume_customer_registration_rate_limit", {
            "p_keys": [phone_key, concurrent_ip_key],
            "p_limits": [5, 25],
            "p_window_seconds": [3600, 900],
        }).execute().data

    with ThreadPoolExecutor(max_workers=12) as pool:
        concurrent_outcomes = list(pool.map(consume_concurrent_ip, range(30)))
    assert concurrent_outcomes.count(True) == 25, concurrent_outcomes
    assert concurrent_outcomes.count(False) == 5, concurrent_outcomes

    # X-Forwarded-For is caller-controlled and must not influence the
    # security rate-limit key. Use only the single client-IP header supplied
    # by the trusted Render/Cloudflare ingress.
    from starlette.requests import Request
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

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/public/customer-registration",
        "raw_path": b"/api/public/customer-registration",
        "query_string": b"",
        "headers": [
            (b"x-forwarded-for", b"198.51.100.200, 10.0.0.1"),
            (b"cf-connecting-ip", b"203.0.113.45"),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 443),
    }
    main.DB.rpc = fake_rpc
    try:
        main.consume_customer_registration_rate_limit(new_phone(), Request(scope))
        params = captured["params"]
        expected_ip_key = main.customer_registration_rate_key("ip", "203.0.113.45")
        spoofed_ip_key = main.customer_registration_rate_key("ip", "198.51.100.200")
        assert captured["name"] == "consume_customer_registration_rate_limit"
        assert expected_ip_key in params["p_keys"], params
        assert spoofed_ip_key not in params["p_keys"], params
        assert "203.0.113.45" not in str(params), params
        assert params["p_limits"] == [5, 25], params

        # Without the trusted header, a forged X-Forwarded-For value is ignored.
        scope["headers"] = [
            (b"x-forwarded-for", b"198.51.100.200"),
        ]
        captured.clear()
        main.consume_customer_registration_rate_limit(new_phone(), Request(scope))
        params = captured["params"]
        assert len(params["p_keys"]) == 1, params
        assert params["p_limits"] == [5], params
        assert spoofed_ip_key not in params["p_keys"], params
    finally:
        main.DB.rpc = original_rpc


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

    customer_a = create_customer("Тестовий клієнт А", manager_headers, create_legacy_card=True)
    customer_b = create_customer("Тестовий клієнт Б", manager_headers)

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
    print("PASS: registration, manager approval, phone/password login, profile sync, order isolation, verified legacy merge and one-time recovery")


if __name__ == "__main__":
    main_test()
