"""Customer-only account linking for MAXIMUM+.

This router deliberately does not use the staff CRM profile table or staff endpoints.
A phone number must be confirmed by Supabase Auth before it can be linked to a CRM
customer record. No browser-visible service-role key is used.
"""
from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field, field_validator


class CustomerProfileIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    city: str = Field(default="Миколаїв", min_length=2, max_length=100)

    @field_validator("full_name", "city")
    @classmethod
    def trim_nonempty_text(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Значення має містити щонайменше два символи.")
        return value


def _public_profile(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "full_name": row["full_name"],
        "phone": row["phone"],
        "city": row.get("city") or "Миколаїв",
    }


def ensure_customer_profile(db: Any, auth_user: Any, body: CustomerProfileIn) -> dict[str, Any]:
    """Idempotently link or create only the authenticated user's customer record."""
    user_id = str(getattr(auth_user, "id", "") or "")
    phone = str(getattr(auth_user, "phone", "") or "")
    if not user_id or not phone or not getattr(auth_user, "phone_confirmed_at", None):
        raise HTTPException(
            status_code=403,
            detail="Потрібне підтвердження номера телефону в Supabase Auth.",
        )

    try:
        linked = (
            db.table("crm_customers")
            .select("id,full_name,phone,city,auth_user_id")
            .eq("auth_user_id", user_id)
            .maybe_single()
            .execute()
            .data
        )
        if linked:
            return _public_profile(linked)

        matches = (
            db.table("crm_customers")
            .select("id,full_name,phone,city,auth_user_id")
            .eq("phone", phone)
            .limit(2)
            .execute()
            .data
            or []
        )
        if len(matches) > 1:
            raise HTTPException(
                status_code=409,
                detail="Знайдено кілька карток із цим номером. Потрібна перевірка менеджера.",
            )

        if matches:
            customer = matches[0]
            owner_id = customer.get("auth_user_id")
            if owner_id and str(owner_id) != user_id:
                raise HTTPException(
                    status_code=409,
                    detail="Ця картка вже пов’язана з іншим обліковим записом.",
                )

            updated = (
                db.table("crm_customers")
                .update({"auth_user_id": user_id})
                .eq("id", customer["id"])
                .is_("auth_user_id", "null")
                .execute()
                .data
                or []
            )
            if updated:
                return _public_profile(updated[0])

            # A concurrent request may have completed the same link.
            linked_after_race = (
                db.table("crm_customers")
                .select("id,full_name,phone,city,auth_user_id")
                .eq("auth_user_id", user_id)
                .maybe_single()
                .execute()
                .data
            )
            if linked_after_race:
                return _public_profile(linked_after_race)
            raise HTTPException(
                status_code=409,
                detail="Картка змінилася під час прив’язки. Зверніться до менеджера.",
            )

        created = (
            db.table("crm_customers")
            .insert({
                "full_name": body.full_name.strip(),
                "phone": phone,
                "city": body.city.strip(),
                "auth_user_id": user_id,
            })
            .execute()
            .data
            or []
        )
        if not created:
            raise RuntimeError("Customer insert returned no row.")
        return _public_profile(created[0])

    except HTTPException:
        raise
    except Exception as exc:
        # The unique partial index on auth_user_id makes concurrent retries safe.
        try:
            linked_after_error = (
                db.table("crm_customers")
                .select("id,full_name,phone,city,auth_user_id")
                .eq("auth_user_id", user_id)
                .maybe_single()
                .execute()
                .data
            )
            if linked_after_error:
                return _public_profile(linked_after_error)
        except Exception:
            pass
        raise HTTPException(
            status_code=503,
            detail="Не вдалося безпечно зберегти профіль клієнта. Спробуйте пізніше.",
        ) from exc


def list_customer_orders(db: Any, auth_user: Any) -> list[dict[str, Any]]:
    """Return only safe, customer-visible fields for the authenticated customer's orders."""
    user_id = str(getattr(auth_user, "id", "") or "")
    if not user_id or not getattr(auth_user, "phone_confirmed_at", None):
        raise HTTPException(status_code=403, detail="Потрібне підтвердження номера телефону.")
    customer = (
        db.table("crm_customers")
        .select("id")
        .eq("auth_user_id", user_id)
        .maybe_single()
        .execute()
        .data
    )
    if not customer:
        raise HTTPException(status_code=404, detail="Профіль клієнта ще не пов’язаний із CRM.")
    return (
        db.table("crm_orders")
        .select("id,order_number,status,total_amount,created_at")
        .eq("customer_id", customer["id"])
        .order("created_at", desc=True)
        .limit(50)
        .execute()
        .data
        or []
    )


def _get_verified_auth_user(supabase_auth: Any, authorization: Optional[str]) -> Any:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Потрібна активна сесія клієнта.")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Потрібна активна сесія клієнта.")
    try:
        auth_user = supabase_auth.auth.get_user(token).user
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Сесія недійсна або завершилась.") from exc
    if not auth_user:
        raise HTTPException(status_code=401, detail="Користувача не знайдено.")
    if not getattr(auth_user, "phone_confirmed_at", None):
        raise HTTPException(
            status_code=403,
            detail="Підтвердіть номер телефону, перш ніж отримувати дані клієнта.",
        )
    return auth_user


def build_customer_account_router(db: Any, supabase_auth: Any) -> APIRouter:
    router = APIRouter()

    @router.post("/api/customer-account/profile")
    def register_customer_profile(
        body: CustomerProfileIn,
        authorization: Optional[str] = Header(default=None),
    ):
        auth_user = _get_verified_auth_user(supabase_auth, authorization)
        return ensure_customer_profile(db, auth_user, body)

    @router.get("/api/customer-account/orders")
    def get_customer_orders(authorization: Optional[str] = Header(default=None)):
        auth_user = _get_verified_auth_user(supabase_auth, authorization)
        return list_customer_orders(db, auth_user)

    return router
