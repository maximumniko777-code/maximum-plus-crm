"""Disposable local-Supabase checks for Telegram order idempotency and identity safety."""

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
        "p_telegram_username": "maximum_test",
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
    update_ids = [base_id, base_id + 1, base_id + 2, base_id + 3]
    order_ids = []
    customer_ids = set()

    try:
        first = create_order(update_ids[0], phone, "Тест Telegram", "Первинна заявка")
        order_ids.append(first["order_id"])
        customer_ids.add(first["customer_id"])
        assert first["already_processed"] is False

        replay = create_order(update_ids[0], "+380671112233", "Інше ім'я", "Повтор webhook")
        assert replay["already_processed"] is True
        assert replay["order_id"] == first["order_id"]
        assert replay["order_number"] == first["order_number"]
        assert replay["customer_id"] == first["customer_id"]

        second = create_order(update_ids[1], digits, "Тест Telegram", "Друга заявка")
        order_ids.append(second["order_id"])
        customer_ids.add(second["customer_id"])
        assert second["customer_id"] == first["customer_id"]
        assert second["order_id"] != first["order_id"]

        concurrent_phone = make_phone()
        concurrent_digits = "".join(ch for ch in concurrent_phone if ch.isdigit())

        def create_concurrent(update_id):
            client = create_client(SUPABASE_URL, SERVICE_ROLE_KEY)
            result = client.rpc("crm_create_telegram_order", {
                "p_telegram_update_id": update_id,
                "p_telegram_user_id": "654321",
                "p_telegram_username": "parallel_test",
                "p_full_name": "Клієнт паралельного тесту",
                "p_phone": concurrent_phone if update_id == update_ids[2] else concurrent_digits,
                "p_city": "Миколаїв",
                "p_address": None,
                "p_description": "Паралельна тестова заявка",
            }).execute().data[0]
            order_ids.append(result["order_id"])
            customer_ids.add(result["customer_id"])
            return result

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create_concurrent, update_ids[2:4]))
        assert results[0]["customer_id"] == results[1]["customer_id"]

        conflict_id = update_ids[4-1] + 1
        conflict_phone = make_phone()
        conflict_first = create_order(conflict_id, conflict_phone, "Клієнт конфлікту", "Заявка")
        order_ids.append(conflict_first["order_id"])
        customer_ids.add(conflict_first["customer_id"])
        try:
            create_order(conflict_id + 1, conflict_phone, "Клієнт конфлікту", "Заявка", "999999")
            raise AssertionError("Expected Telegram identity conflict")
        except Exception as exc:
            assert "TELEGRAM_IDENTITY_CONFLICT" in str(exc), str(exc)

        print("PASS: webhook replay is idempotent; phone variants and concurrent updates reuse one customer; conflicting Telegram identity is rejected.")
    finally:
        all_update_ids = update_ids + [update_ids[3] + 1]
        ADMIN.table("crm_telegram_order_events").delete().in_("telegram_update_id", all_update_ids).execute()
        if order_ids:
            ADMIN.table("crm_order_status_history").delete().in_("order_id", list(set(order_ids))).execute()
            ADMIN.table("crm_orders").delete().in_("id", list(set(order_ids))).execute()
        if customer_ids:
            ADMIN.table("crm_customers").delete().in_("id", list(customer_ids)).execute()


if __name__ == "__main__":
    main()
