"""Local-Supabase integration checks for idempotent Telegram order creation."""

import concurrent.futures
import os
import secrets
import time

from supabase import create_client


SUPABASE_URL = os.environ["SUPABASE_URL"]
SERVICE_ROLE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
ADMIN = create_client(SUPABASE_URL, SERVICE_ROLE_KEY)


def make_phone():
    return "+380" + f"{secrets.randbelow(1_000_000_000):09d}"


def create_order(update_id, phone, full_name, description, telegram_user_id="123456"):
    return ADMIN.rpc("crm_create_telegram_order", {
        "p_telegram_update_id": update_id,
        "p_telegram_user_id": telegram_user_id,
        "p_full_name": full_name,
        "p_phone": phone,
        "p_city": "Миколаїв",
        "p_address": "Тестова адреса",
        "p_description": description,
    }).execute().data[0]


def main():
    phone = make_phone()
    digits = "".join(ch for ch in phone if ch.isdigit())
    base_id = int(time.time() * 1000) + secrets.randbelow(100_000)
    update_ids = [base_id, base_id + 1, base_id + 2]
    order_ids = []
    customer_id = None
    customer_ids = set()

    try:
        first = create_order(
            update_ids[0], phone, "Тест Telegram", "Первинна заявка"
        )
        order_ids.append(first["order_id"])
        customer_id = first["customer_id"]
        customer_ids.add(customer_id)
        assert first["already_processed"] is False

        replay = create_order(
            update_ids[0], "+380000000000", "Інше ім'я", "Повтор webhook"
        )
        assert replay["already_processed"] is True
        assert replay["order_id"] == first["order_id"]
        assert replay["order_number"] == first["order_number"]
        assert replay["customer_id"] == first["customer_id"]

        replay_events = (
            ADMIN.table("crm_telegram_order_events")
            .select("telegram_update_id,order_id")
            .eq("telegram_update_id", update_ids[0])
            .execute()
            .data
            or []
        )
        assert len(replay_events) == 1
        assert replay_events[0]["order_id"] == first["order_id"]

        # Two distinct Telegram updates for the same phone must reuse one
        # customer card even when the phone formatting differs.
        second = create_order(
            update_ids[1], digits, "Тест Telegram", "Друга заявка"
        )
        order_ids.append(second["order_id"])
        customer_ids.add(second["customer_id"])
        assert second["customer_id"] == customer_id
        assert second["order_id"] != first["order_id"]

        # Concurrent updates for one phone are serialized by the SQL advisory lock.
        concurrent_phone = make_phone()
        concurrent_digits = "".join(ch for ch in concurrent_phone if ch.isdigit())

        def create_concurrent(update_id):
            client = create_client(SUPABASE_URL, SERVICE_ROLE_KEY)
            result = client.rpc("crm_create_telegram_order", {
                "p_telegram_update_id": update_id,
                "p_telegram_user_id": "654321",
                "p_full_name": "Клієнт паралельного тесту",
                "p_phone": concurrent_phone if update_id == update_ids[2] else concurrent_digits,
                "p_city": "Миколаїв",
                "p_address": None,
                "p_description": "Паралельна тестова заявка",
            }).execute().data[0]
            # Track each successful worker result immediately so cleanup still
            # removes it if its sibling request or a later assertion fails.
            order_ids.append(result["order_id"])
            customer_ids.add(result["customer_id"])
            return result

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            concurrent_results = list(pool.map(create_concurrent, [update_ids[2], update_ids[2] + 1]))

        assert concurrent_results[0]["customer_id"] == concurrent_results[1]["customer_id"]

        normalized_matches = [
            row for row in (
                ADMIN.table("crm_customers").select("id,phone").execute().data or []
            )
            if "".join(ch for ch in (row.get("phone") or "") if ch.isdigit()) == digits
        ]
        assert len(normalized_matches) == 1
        assert normalized_matches[0]["id"] == customer_id

        print("PASS: Telegram webhook replay returns the original order; phone variants and concurrent updates reuse one customer card.")
    finally:
        cleanup_update_ids = update_ids + [update_ids[2] + 1]
        ADMIN.table("crm_telegram_order_events").delete().in_(
            "telegram_update_id", cleanup_update_ids
        ).execute()
        if order_ids:
            ADMIN.table("crm_orders").delete().in_("id", list(set(order_ids))).execute()
        if customer_ids:
            ADMIN.table("crm_customers").delete().in_(
                "id", list(customer_ids)
            ).execute()


if __name__ == "__main__":
    main()