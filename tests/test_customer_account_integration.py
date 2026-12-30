"""Real Supabase phone/password signup + CRM API integration test against disposable local Supabase."""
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


def create_customer(label: str):
    # E.164 must contain digits only; UUID hex may include a-f and is not a phone number.
    suffix = f"{int(uuid.uuid4().hex[:8], 16) % 10_000_000:07d}"
    phone = f"+1415{suffix}"
    password = "Local-Test-Password-42!"
    auth = create_client(SUPABASE_URL, ANON_KEY)

    # Exercise the same public phone/password signup flow used by the website.
    signed_up = auth.auth.sign_up({
        "phone": phone,
        "password": password,
        "options": {"data": {"full_name": label, "phone": phone}},
    })
    assert signed_up.user and signed_up.user.id
    assert signed_up.session and signed_up.session.access_token
    user_id = signed_up.user.id
    trigger_card = admin.table("crm_customers").select("id,phone").eq("auth_user_id", user_id).single().execute().data
    assert trigger_card["phone"] == phone, trigger_card

    # Then verify a fresh login using the created account credentials.
    signed_in = auth.auth.sign_in_with_password({"phone": phone, "password": password})
    assert signed_in.session and signed_in.session.access_token
    return user_id, signed_in.session.access_token


def main_test():

    # Browser preflight must allow only the public MAXIMUM+ website origin.
    allowed_preflight = api.options(
        "/api/customer-account/profile",
        headers={
            "Origin": "https://maximum-plus-website.onrender.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert allowed_preflight.status_code == 200, allowed_preflight.text
    assert allowed_preflight.headers.get("access-control-allow-origin") == "https://maximum-plus-website.onrender.com"

    denied_preflight = api.options(
        "/api/customer-account/profile",
        headers={
            "Origin": "https://untrusted.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert "access-control-allow-origin" not in denied_preflight.headers
    # Auth validates real JWTs issued by the local Supabase Auth service.
    user_a_id, token_a = create_customer("Тестовий клієнт А")
    user_b_id, token_b = create_customer("Тестовий клієнт Б")

    missing = api.get("/api/customer-account/orders")
    assert missing.status_code == 401, missing.text
    invalid = api.get(
        "/api/customer-account/orders",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert invalid.status_code == 401, invalid.text

    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}
    profile_a = api.post("/api/customer-account/profile", headers=headers_a, json={})
    profile_b = api.post("/api/customer-account/profile", headers=headers_b, json={})
    assert profile_a.status_code == 200, profile_a.text
    assert profile_b.status_code == 200, profile_b.text
    customer_a = profile_a.json()["customer_id"]
    customer_b = profile_b.json()["customer_id"]
    assert customer_a != customer_b

    # Repeated profile sync must update/reuse the same card, not create a duplicate.
    repeat = api.post("/api/customer-account/profile", headers=headers_a, json={})
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["customer_id"] == customer_a
    linked_a = admin.table("crm_customers").select("id").eq("auth_user_id", user_a_id).execute().data
    assert len(linked_a) == 1, linked_a

    admin.table("crm_orders").insert([
        {"customer_id": customer_a, "source": "website", "description": "Order belonging to A", "total_amount": 100},
        {"customer_id": customer_b, "source": "website", "description": "Order belonging to B", "total_amount": 200},
    ]).execute()

    orders_a = api.get("/api/customer-account/orders", headers=headers_a)
    orders_b = api.get("/api/customer-account/orders", headers=headers_b)
    assert orders_a.status_code == 200, orders_a.text
    assert orders_b.status_code == 200, orders_b.text
    assert len(orders_a.json()) == 1, orders_a.json()
    assert len(orders_b.json()) == 1, orders_b.json()
    assert orders_a.json()[0]["description"] == "Order belonging to A"
    assert orders_b.json()[0]["description"] == "Order belonging to B"
    assert orders_a.json()[0]["description"] != orders_b.json()[0]["description"]

    legacy_user_id, legacy_user_token = create_customer("Акаунт старого клієнта")
    profile_legacy = api.post("/api/customer-account/profile", headers={"Authorization": f"Bearer {legacy_user_token}"}, json={})
    assert profile_legacy.status_code == 200, profile_legacy.text
    current_card_id = profile_legacy.json()["customer_id"]

    manager_id, manager_token = create_customer("Менеджер тесту")
    admin.table("crm_profiles").insert({"user_id": manager_id, "role": "manager", "is_active": True}).execute()
    legacy_auth_user = admin.auth.admin.get_user_by_id(legacy_user_id).user
    legacy = admin.table("crm_customers").insert({"full_name": "Старий клієнт", "phone": legacy_auth_user.phone}).execute().data[0]
    legacy_order = admin.table("crm_orders").insert({
        "customer_id": legacy["id"], "source": "legacy", "description": "Історичне замовлення", "total_amount": 75,
    }).execute().data[0]
    linked = api.post("/api/customer-account/legacy-link", headers={"Authorization": f"Bearer {manager_token}"}, json={
        "customer_id": legacy["id"], "auth_user_id": legacy_user_id,
        "verification_method": "in_person", "evidence_reference": "CASE-001",
        "verification_notes": "Identity independently verified", "identity_verified": True,
    })
    assert linked.status_code == 200, linked.text
    assert linked.json()["customer_id"] == current_card_id
    merged_legacy = admin.table("crm_customers").select("merged_into_customer_id").eq("id", legacy["id"]).single().execute().data
    assert merged_legacy["merged_into_customer_id"] == current_card_id
    moved_order = admin.table("crm_orders").select("customer_id").eq("id", legacy_order["id"]).single().execute().data
    assert moved_order["customer_id"] == current_card_id
    history = api.get("/api/customer-account/orders", headers={"Authorization": f"Bearer {legacy_user_token}"})
    assert history.status_code == 200, history.text
    assert any(item["description"] == "Історичне замовлення" for item in history.json())
    reset_issue = api.post("/api/customer-account/password-reset/issue", headers={"Authorization": f"Bearer {manager_token}"}, json={
        "auth_user_id": legacy_user_id, "verification_method": "in_person",
        "evidence_reference": "CASE-RESET-001", "verification_notes": "Identity independently verified",
        "identity_verified": True,
    })
    assert reset_issue.status_code == 200, reset_issue.text
    reset_code = reset_issue.json()["recovery_code"]
    reset_result = api.post("/api/customer-account/password-reset/complete", json={
        "token": reset_code, "new_password": ("Z" * 24) + "a9!",
    })
    assert reset_result.status_code == 200, reset_result.text
    replay = api.post("/api/customer-account/password-reset/complete", json={
        "token": reset_code, "new_password": ("Y" * 24) + "b8!",
    })
    assert replay.status_code == 400, replay.text
    recovered_user = admin.auth.admin.get_user_by_id(legacy_user_id).user
    recovery_login = create_client(SUPABASE_URL, ANON_KEY).auth.sign_in_with_password({
        "phone": recovered_user.phone,
        "password": ("Z" * 24) + "a9!",
    })
    assert recovery_login.user and recovery_login.user.id == legacy_user_id
    print("PASS: phone/password signup, login, JWT, profile idempotency, order isolation, verified legacy linking and one-time password recovery")


if __name__ == "__main__":
    main_test()
