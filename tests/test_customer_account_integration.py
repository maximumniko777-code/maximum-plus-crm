"""Real Supabase Auth + CRM API integration test against disposable local Supabase."""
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
    created = admin.auth.admin.create_user({
        "phone": phone,
        "password": password,
        "phone_confirm": True,
        "user_metadata": {"full_name": label},
    })
    user_id = created.user.id
    auth = create_client(SUPABASE_URL, ANON_KEY)
    signed_in = auth.auth.sign_in_with_password({"phone": phone, "password": password})
    assert signed_in.session and signed_in.session.access_token
    return user_id, signed_in.session.access_token


def main_test():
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

    print("PASS: real phone/password Auth, JWT validation, profile idempotency and two-user order isolation")


if __name__ == "__main__":
    main_test()
