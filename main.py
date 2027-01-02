import os
import hashlib
import hmac
import logging
import json
import re
import secrets
from uuid import UUID, uuid4
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from typing import Optional, Literal

from fastapi import FastAPI, Depends, HTTPException, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from cryptography.fernet import Fernet
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from pydantic import BaseModel, Field
from supabase import create_client, Client
from registration_security import get_direct_client_ip

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_ANON_KEY = os.environ["SUPABASE_ANON_KEY"]
SUPABASE_SERVICE_ROLE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
CRM_WEBHOOK_SECRET = os.getenv("CRM_WEBHOOK_SECRET", "")
TELEGRAM_STATE_API_SECRET = os.getenv("TELEGRAM_STATE_API_SECRET", "")
SUPABASE_AUTH = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)
DB: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)

app = FastAPI(title="MAXIMUM+ CRM", version="0.2.0")
CUSTOMER_ACCOUNT_ALLOWED_ORIGINS = list(dict.fromkeys(
    origin.strip().rstrip("/")
    for origin in (
        os.getenv("CUSTOMER_ACCOUNT_ALLOWED_ORIGINS", "").split(",")
        + [os.getenv("MAXIMUM_PLUS_WEBSITE_ORIGIN", "")]
        + ["https://maximum-plus-website.onrender.com", "https://maximum-plus.onrender.com"]
    )
    if origin.strip()
))
app.add_middleware(
    CORSMiddleware,
    allow_origins=CUSTOMER_ACCOUNT_ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)
app.mount("/static", StaticFiles(directory="static"), name="static")

from receipts import build_receipts_router
from delivery_notes import build_delivery_notes_router
from supplier_imports import build_supplier_imports_router
from accounting import build_accounting_router
app.include_router(build_receipts_router(DB, SUPABASE_AUTH))
app.include_router(build_delivery_notes_router(DB, SUPABASE_AUTH))
app.include_router(build_supplier_imports_router(DB, SUPABASE_AUTH))
GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI", "https://maximum-plus-crm.onrender.com/auth/google/callback")

def gmail_oauth_flow(state=None):
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise HTTPException(503, "Google OAuth ще не налаштований. Додайте GOOGLE_CLIENT_ID та GOOGLE_CLIENT_SECRET у Render.")
    client_config = {"web": {"client_id": client_id, "client_secret": client_secret,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": [GOOGLE_REDIRECT_URI]}}
    flow = Flow.from_client_config(client_config, scopes=GMAIL_SCOPES, state=state)
    flow.redirect_uri = GOOGLE_REDIRECT_URI
    return flow

def gmail_token_cipher():
    key = os.getenv("GMAIL_TOKEN_ENCRYPTION_KEY")
    if not key:
        raise HTTPException(503, "Не налаштовано ключ захисту Gmail-токенів на сервері.")
    try:
        return Fernet(key.encode())
    except Exception as exc:
        raise HTTPException(503, "Невірний формат ключа захисту Gmail-токенів.") from exc
ACTIVE_ROLES = {"owner", "admin", "manager", "master", "accountant"}
STAFF_ROLES = {"owner", "admin", "manager"}
ADMIN_ROLES = {"owner", "admin"}

def current_user(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Потрібен вхід у CRM")
    token = authorization.split(" ", 1)[1].strip()
    try:
        auth_user = SUPABASE_AUTH.auth.get_user(token).user
    except Exception:
        raise HTTPException(401, "Сесія недійсна або завершилась")
    if not auth_user:
        raise HTTPException(401, "Користувача не знайдено")
    try:
        result = DB.table("crm_profiles").select("*").eq("user_id", auth_user.id).eq("is_active", True).maybe_single().execute()
        profile = result.data if result is not None else None
    except Exception as exc:
        raise HTTPException(503, "Не вдалося перевірити профіль CRM. Перевірте підключення до бази даних.") from exc
    if not profile or profile.get("role") not in ACTIVE_ROLES:
        raise HTTPException(403, "Для цього облікового запису ще не налаштовано активний профіль CRM")
    return profile

def require_roles(*roles):
    def check(user=Depends(current_user)):
        if user["role"] not in roles:
            raise HTTPException(403, "Недостатньо прав")
        return user
    return check


app.include_router(build_accounting_router(DB, require_roles))


class AIChatIn(BaseModel):
    messages: list[dict] = Field(min_length=1, max_length=20)

class ProductIn(BaseModel):
    name: str
    sku: Optional[str] = None
    barcode: Optional[str] = None
    category: Optional[str] = None
    description: Optional[str] = None
    purchase_price: float = Field(default=0, ge=0)
    price: float = Field(default=0, ge=0)
    supplier_name: Optional[str] = None
    unit: str = "шт."
    min_stock: int = Field(default=0, ge=0)
    image_url: Optional[str] = None

class StockMovementIn(BaseModel):
    product_id: str
    movement_type: str
    quantity: int
    unit_cost: float = Field(default=0, ge=0)
    reference: Optional[str] = None
    notes: Optional[str] = None

class CustomerIn(BaseModel):
    full_name: str
    phone: str
    email: Optional[str] = None
    city: str = "Миколаїв"
    address: Optional[str] = None
    notes: Optional[str] = None

class CustomerRegistrationIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=7, max_length=25)
    password: str = Field(min_length=12, max_length=128)


class CustomerRegistrationApprovalIn(BaseModel):
    verification_method: Literal["in_person", "video_call", "verified_contact"]
    evidence_reference: str = Field(min_length=3, max_length=160)
    verification_notes: str = Field(min_length=3, max_length=1000)
    identity_verified: Literal[True]


class CustomerOrderItemIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=64)
    quantity: int = Field(ge=1, le=100)


class CustomerOrderIn(BaseModel):
    items: list[CustomerOrderItemIn] = Field(min_length=1, max_length=30)
    notes: Optional[str] = Field(default=None, max_length=2000)
    city: str = Field(default="Миколаїв", min_length=2, max_length=100)
    address: Optional[str] = Field(default=None, max_length=500)


class PublicLeadIn(BaseModel):
    submission_id: UUID = Field(default_factory=uuid4)
    full_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=7, max_length=25)
    city: str = Field(min_length=2, max_length=100)
    request_details: str = Field(min_length=5, max_length=3000)
    consent: Literal[True]
    website_url: Optional[str] = Field(default=None, max_length=200)
    utm_source: Optional[str] = Field(default=None, max_length=120)
    utm_medium: Optional[str] = Field(default=None, max_length=120)
    utm_campaign: Optional[str] = Field(default=None, max_length=160)
    utm_content: Optional[str] = Field(default=None, max_length=160)
    utm_term: Optional[str] = Field(default=None, max_length=160)
    landing_path: Optional[str] = Field(default=None, max_length=300)


class LeadStatusIn(BaseModel):
    status: Literal["contacted", "qualified", "rejected", "converted"]

class LeadLinkIn(BaseModel):
    customer_id: str = Field(min_length=1, max_length=80)
    order_id: str = Field(min_length=1, max_length=80)


class CustomerServiceRequestIn(BaseModel):
    service_type: Literal["delivery", "installation", "both"]
    city: str = Field(default="Миколаїв", min_length=2, max_length=100)
    address: str = Field(min_length=5, max_length=500)
    preferred_date: Optional[str] = Field(default=None, max_length=10)
    preferred_time: Optional[str] = Field(default=None, max_length=40)
    notes: Optional[str] = Field(default=None, max_length=2000)


class OrderIn(BaseModel):
    customer_id: str
    source: str = "crm"
    description: Optional[str] = None
    total_amount: float = Field(default=0, ge=0)

class OrderStatusIn(BaseModel):
    status: Literal["new", "confirmed", "in_progress", "waiting_parts", "completed", "cancelled"]

class TelegramBotStateIn(BaseModel):
    payload: dict = Field(default_factory=dict)


def _authorize_telegram_state(x_crm_webhook_secret: Optional[str]) -> None:
    if (
        not x_crm_webhook_secret
        or not TELEGRAM_STATE_API_SECRET
        or not secrets.compare_digest(x_crm_webhook_secret, TELEGRAM_STATE_API_SECRET)
    ):
        raise HTTPException(401, "Недійсний ключ інтеграції.")


TELEGRAM_STATE_PAGE_SIZE = 500
TELEGRAM_STATE_MAX_PAYLOAD_BYTES = 65536
TELEGRAM_STATE_MAX_NODES = 5000
TELEGRAM_STATE_MAX_DEPTH = 16


def _valid_telegram_state_key(value: str) -> bool:
    return (
        1 <= len(value) <= 220
        and all(char.isascii() and (char.isalnum() or char in ":_-") for char in value)
    )


def _validate_telegram_state_payload(payload: dict) -> None:
    try:
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise HTTPException(400, "Некоректний формат даних стану.") from exc
    if len(encoded) > TELEGRAM_STATE_MAX_PAYLOAD_BYTES:
        raise HTTPException(413, "Дані стану перевищують дозволений розмір.")

    stack = [(payload, 1)]
    nodes = 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > TELEGRAM_STATE_MAX_NODES or depth > TELEGRAM_STATE_MAX_DEPTH:
            raise HTTPException(413, "Структура даних стану завелика.")
        if isinstance(value, dict):
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)


@app.get("/api/internal/telegram-state")
def get_telegram_bot_state(
    prefix: str,
    offset: int = 0,
    limit: int = TELEGRAM_STATE_PAGE_SIZE,
    x_crm_webhook_secret: Optional[str] = Header(default=None),
):
    _authorize_telegram_state(x_crm_webhook_secret)
    if not _valid_telegram_state_key(prefix) or not prefix.endswith(":"):
        raise HTTPException(400, "Неприпустимий префікс стану.")
    if not (prefix.startswith("user:") or prefix.startswith("conversation:")):
        raise HTTPException(400, "Неприпустима область стану.")
    if offset < 0 or not 1 <= limit <= TELEGRAM_STATE_PAGE_SIZE:
        raise HTTPException(400, "Неприпустимі параметри сторінки стану.")

    rows = (
        DB.table("crm_telegram_bot_state")
        .select("state_key,payload")
        .gte("state_key", prefix)
        .lt("state_key", prefix + "\uffff")
        .order("state_key")
        .range(offset, offset + limit - 1)
        .execute()
        .data
        or []
    )
    has_more = len(rows) == limit
    return {
        "items": rows,
        "next_offset": offset + len(rows) if has_more else None,
        "has_more": has_more,
    }


@app.put("/api/internal/telegram-state/{state_key}")
def put_telegram_bot_state(
    state_key: str,
    body: TelegramBotStateIn,
    x_crm_webhook_secret: Optional[str] = Header(default=None),
):
    _authorize_telegram_state(x_crm_webhook_secret)
    if not _valid_telegram_state_key(state_key):
        raise HTTPException(400, "Неприпустимий ключ стану.")
    if not (state_key.startswith("user:") or state_key.startswith("conversation:")):
        raise HTTPException(400, "Неприпустима область стану.")
    _validate_telegram_state_payload(body.payload)
    DB.table("crm_telegram_bot_state").upsert({
        "state_key": state_key,
        "payload": body.payload,
    }, on_conflict="state_key").execute()
    return {"ok": True}


@app.delete("/api/internal/telegram-state/{state_key}")
def delete_telegram_bot_state(
    state_key: str,
    x_crm_webhook_secret: Optional[str] = Header(default=None),
):
    _authorize_telegram_state(x_crm_webhook_secret)
    if not _valid_telegram_state_key(state_key):
        raise HTTPException(400, "Неприпустимий ключ стану.")
    if not (state_key.startswith("user:") or state_key.startswith("conversation:")):
        raise HTTPException(400, "Неприпустима область стану.")
    DB.table("crm_telegram_bot_state").delete().eq("state_key", state_key).execute()
    return {"ok": True}


class TelegramOrderIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=5, max_length=40)
    city: str = Field(default="Миколаїв", max_length=100)
    address: Optional[str] = Field(default=None, max_length=500)
    category: str = Field(min_length=2, max_length=120)
    details: str = Field(min_length=2, max_length=3000)
    product: Optional[str] = Field(default=None, max_length=1000)
    preferences: Optional[str] = Field(default=None, max_length=1000)
    telegram_username: Optional[str] = Field(default=None, max_length=100)
    telegram_user_id: Optional[str] = Field(default=None, max_length=40)
    telegram_update_id: int = Field(gt=0)
    campaign_code: Optional[str] = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]{1,64}$")

class JobIn(BaseModel):
    order_id: str
    title: str
    description: Optional[str] = None
    assigned_master: Optional[str] = None

class CustomerLegacyLinkIn(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64)
    auth_user_id: str = Field(min_length=1, max_length=64)
    verification_method: Literal['in_person', 'video_call', 'verified_contact']
    evidence_reference: str = Field(min_length=3, max_length=160)
    verification_notes: str = Field(min_length=3, max_length=1000)
    identity_verified: bool = False


class CustomerPasswordResetIssueIn(BaseModel):
    auth_user_id: str = Field(min_length=1, max_length=64)
    verification_method: Literal['in_person', 'video_call', 'verified_contact']
    evidence_reference: str = Field(min_length=3, max_length=160)
    verification_notes: str = Field(min_length=3, max_length=1000)
    identity_verified: bool = False


class CustomerPasswordResetCompleteIn(BaseModel):
    token: str = Field(min_length=32, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)

@app.api_route("/health", methods=["GET", "HEAD"])
def health():
    return {"ok": True, "service": "maximum-plus-crm"}


@app.post("/api/ai/chat")
def ai_chat(body: AIChatIn, user=Depends(require_roles("owner"))):
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise HTTPException(503, "AI-помічник ще не активований: власнику потрібно додати OPENAI_API_KEY у Render.")
    safe_messages = []
    for item in body.messages:
        role = item.get("role")
        content = item.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str):
            raise HTTPException(400, "Невірний формат повідомлень.")
        safe_messages.append({"role": role, "content": [{"type": "input_text", "text": content[:6000]}]})
    payload = {
        "model": os.getenv("OPENAI_MODEL", "gpt-5-mini"),
        "instructions": (
            "Ти AI-помічник MAXIMUM+ CRM. Відповідай українською, коротко і практично. "
            "Бізнес MAXIMUM+ у Миколаєві: сантехніка, електрика, побутова техніка, товари для дому, "
            "доставка та професійний монтаж. Слоган: «Усе для дому — від покупки до професійного монтажу!». "
            "Не вигадуй залишки, ціни, постачальників, замовлення чи виконані дії. "
            "Ти поки що не маєш права самостійно змінювати дані CRM; лише консультуй. "
            "Не проси користувача надсилати паролі, API-ключі чи платіжні секрети."
        ),
        "input": safe_messages,
        "max_output_tokens": 700
    }
    request = urllib.request.Request(
        "https://api.openai.com/v1/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            result = json.loads(response.read().decode("utf-8"))
        answer = result.get("output_text")
        if not answer:
            answer = "\\n".join(
                part.get("text", "") for item in result.get("output", [])
                for part in item.get("content", []) if part.get("type") == "output_text"
            )
        if not answer:
            raise ValueError("OpenAI returned no text")
        return {"reply": answer}
    except urllib.error.HTTPError as exc:
        logging.error("OpenAI API HTTP error: %s", exc.code)
        if exc.code == 401:
            raise HTTPException(503, "API-ключ OpenAI не прийнятий. Перевірте ключ у Render.")
        if exc.code == 429:
            raise HTTPException(429, "Досягнуто ліміт або недостатньо коштів API. Перевірте білінг OpenAI.")
        raise HTTPException(502, "Сервіс AI тимчасово повернув помилку.")
    except Exception as exc:
        logging.exception("AI assistant request failed")
        raise HTTPException(502, "Не вдалося отримати відповідь AI-помічника.") from exc

@app.get("/api/config")
def public_config():
    # Publishable/anon key is designed for browser use; never expose the service-role key.
    return {"supabase_url": SUPABASE_URL, "supabase_anon_key": SUPABASE_ANON_KEY}

@app.get("/", response_class=HTMLResponse)
def home():
    with open("static/index.html", encoding="utf-8") as f:
        return f.read()

@app.get("/api/me")
def me(user=Depends(current_user)):
    return user

@app.get("/api/dashboard")
def dashboard(user=Depends(current_user)):
    if user["role"] == "accountant":
        return {"role": user["role"], "orders": [], "customers": [], "jobs": []}
    if user["role"] == "master":
        jobs = DB.table("crm_jobs").select("id,status,title,description,scheduled_at,order_id").eq("assigned_master", user["user_id"]).order("created_at", desc=True).execute().data
        return {"role": user["role"], "jobs": jobs}
    orders = DB.table("crm_orders").select("id,order_number,status,total_amount,source,description,created_at,customer_id").order("created_at", desc=True).limit(100).execute().data
    customers = DB.table("crm_customers").select("id,full_name,phone,city,telegram_user_id,telegram_username").order("created_at", desc=True).limit(100).execute().data
    jobs = DB.table("crm_jobs").select("id,status,title,assigned_master,order_id,scheduled_at").order("created_at", desc=True).limit(100).execute().data
    return {"role": user["role"], "orders": orders, "customers": customers, "jobs": jobs}

def customer_auth_user(authorization: Optional[str] = Header(default=None)):
    """Validate a Supabase Auth session without requiring an internal CRM staff profile."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Потрібен вхід до особистого кабінету.")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(401, "Недійсна сесія.")
    try:
        auth_user = SUPABASE_AUTH.auth.get_user(token).user
    except Exception:
        raise HTTPException(401, "Сесія недійсна або завершилась.")
    if not auth_user:
        raise HTTPException(401, "Користувача не знайдено.")
    return auth_user


@app.post("/api/customer-account/profile")
def customer_account_profile(user=Depends(customer_auth_user)):
    """Create/update only the signed-in customer's own CRM card.

    Never match legacy customer cards by phone: phone auth without OTP does not
    prove ownership of a phone number. Linking existing cards requires a
    separately verified ownership/recovery process.
    """
    auth_user_id = str(user.id)
    metadata = getattr(user, "user_metadata", None) or {}
    full_name = str(metadata.get("full_name") or "Клієнт MAXIMUM+").strip()[:120]
    auth_phone = str(getattr(user, "phone", None) or "").strip()[:40]
    email = str(getattr(user, "email", None) or "").strip().lower()[:254] or None
    if email and email.endswith("@accounts.maximum-plus.invalid"):
        email = None

    try:
        existing = (
            DB.table("crm_customers")
            .select("id,phone,full_name,email")
            .eq("auth_user_id", auth_user_id)
            .maybe_single()
            .execute()
        )
        registration = (
            DB.table("crm_customer_registrations")
            .select("phone,full_name,status")
            .eq("auth_user_id", auth_user_id)
            .maybe_single()
            .execute()
        )
        registration_data = registration.data if registration else None
        existing_data = existing.data if existing else None
        if registration_data and registration_data.get("status") != "approved":
            raise HTTPException(403, "Реєстрація ще очікує підтвердження менеджера MAXIMUM+.")
        if not registration_data and not existing_data:
            raise HTTPException(403, "Цей обліковий запис не зареєстрований як клієнт MAXIMUM+.")
        # Never trust editable user_metadata.phone as proof of phone ownership.
        # Prefer the Auth phone claim, then the server-created registration row,
        # then the already-linked CRM card for manager-linked legacy accounts.
        phone_value = (
            auth_phone
            or (registration_data or {}).get("phone")
            or (existing_data or {}).get("phone")
            or ""
        )
        try:
            phone = normalize_customer_phone(phone_value)
        except HTTPException as exc:
            raise HTTPException(400, "У профілі вказано некоректний номер телефону.") from exc
        if not phone:
            raise HTTPException(400, "У профілі облікового запису не вказано номер телефону.")
        if registration_data and registration_data.get("full_name") and not metadata.get("full_name"):
            full_name = str(registration_data["full_name"]).strip()[:120]
        existing_email = (existing_data or {}).get("email") or None
        if existing_email and existing_email.endswith("@accounts.maximum-plus.invalid"):
            existing_email = None
        email = email or existing_email

        if existing_data:
            DB.table("crm_customers").update(
                {"full_name": full_name, "phone": phone, "email": email}
            ).eq("auth_user_id", auth_user_id).execute()
            return {"ok": True, "customer_id": existing_data["id"], "phone": phone, "full_name": full_name}
        try:
            customer = DB.table("crm_customers").insert({
                "auth_user_id": auth_user_id,
                "full_name": full_name,
                "phone": phone,
                "email": email,
            }).execute().data
            if customer:
                return {"ok": True, "customer_id": customer[0]["id"], "phone": phone, "full_name": full_name}
        except Exception:
            # A concurrent request may have created the same auth_user_id first.
            # Re-read by the unique identity key rather than creating a duplicate.
            concurrent = (
                DB.table("crm_customers")
                .select("id")
                .eq("auth_user_id", auth_user_id)
                .maybe_single()
                .execute()
            )
            if concurrent and concurrent.data:
                return {"ok": True, "customer_id": concurrent.data["id"], "phone": phone, "full_name": full_name}
            raise
        raise RuntimeError("Не вдалося створити картку клієнта.")
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Customer account CRM linking failed")
        raise HTTPException(503, "Не вдалося безпечно пов’язати профіль із CRM.") from exc


@app.get("/api/customer-account/orders")
def customer_account_orders(user=Depends(customer_auth_user)):
    """Return only orders belonging to an approved or manager-verified customer account."""
    try:
        registration = (
            DB.table("crm_customer_registrations")
            .select("status")
            .eq("auth_user_id", str(user.id))
            .maybe_single()
            .execute()
        )
        registration_data = registration.data if registration else None
        if registration_data and registration_data.get("status") != "approved":
            raise HTTPException(403, "Реєстрація ще очікує підтвердження менеджера MAXIMUM+.")

        linked = (
            DB.table("crm_customers")
            .select("id")
            .eq("auth_user_id", str(user.id))
            .maybe_single()
            .execute()
        )
        if not linked or not linked.data:
            return []

        return (
            DB.table("crm_orders")
            .select("id,order_number,status,total_amount,source,description,created_at")
            .eq("customer_id", linked.data["id"])
            .order("created_at", desc=True)
            .limit(100)
            .execute()
            .data
            or []
        )
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Customer account orders lookup failed")
        raise HTTPException(503, "Не вдалося завантажити історію замовлень.") from exc


@app.post("/api/customer-account/service-requests")
def create_customer_service_request(body: CustomerServiceRequestIn, user=Depends(customer_auth_user)):
    """Create a delivery/installation request and an unassigned CRM master task."""
    auth_user_id = str(user.id)
    try:
        registration = optional_row(
            DB.table("crm_customer_registrations")
            .select("status")
            .eq("auth_user_id", auth_user_id)
        )
        if not registration or registration.get("status") != "approved":
            raise HTTPException(403, "Для заявки потрібен підтверджений акаунт MAXIMUM+.")

        customer = optional_row(
            DB.table("crm_customers")
            .select("id,full_name,phone")
            .eq("auth_user_id", auth_user_id)
        )
        if not customer:
            raise HTTPException(403, "Картку клієнта не знайдено. Зверніться до менеджера MAXIMUM+.")

        city = body.city.strip()
        address = body.address.strip()
        preferred_date = (body.preferred_date or "").strip() or None
        preferred_time = (body.preferred_time or "").strip() or None
        notes = (body.notes or "").strip() or None
        if preferred_date:
            try:
                requested_day = datetime.strptime(preferred_date, "%Y-%m-%d").date()
            except ValueError as exc:
                raise HTTPException(400, "Оберіть коректну бажану дату.") from exc
            if requested_day < datetime.now(timezone.utc).date():
                raise HTTPException(400, "Бажана дата не може бути в минулому.")

        service_labels = {
            "delivery": "Доставка",
            "installation": "Монтаж",
            "both": "Доставка та монтаж",
        }
        service_label = service_labels[body.service_type]
        details = [
            "ЗАЯВКА НА ДОСТАВКУ ТА МОНТАЖ",
            f"Послуга: {service_label}",
            f"Клієнт: {customer.get('full_name') or '—'}",
            f"Телефон: {customer.get('phone') or '—'}",
            f"Місто: {city}",
            f"Адреса: {address}",
            f"Бажана дата: {preferred_date or 'Узгодити з менеджером'}",
            f"Бажаний час: {preferred_time or 'Узгодити з менеджером'}",
        ]
        if notes:
            details.append(f"Коментар клієнта: {notes}")
        description = "\n".join(details)

        rpc_rows = (
            DB.rpc("crm_create_customer_service_request", {
                "p_customer_id": customer["id"],
                "p_title": f"Заявка клієнта: {service_label.lower()}",
                "p_description": description,
                "p_customer_visible_notes": "Заявку отримано. Менеджер MAXIMUM+ зв’яжеться для узгодження деталей.",
            })
            .execute()
            .data
            or []
        )
        if isinstance(rpc_rows, dict):
            rpc_rows = [rpc_rows]
        if not rpc_rows:
            raise RuntimeError("CRM did not return the created service request.")
        created = rpc_rows[0]

        return {
            "ok": True,
            "request_id": created["job_id"],
            "order_number": created.get("order_number"),
            "status": created.get("status") or "unassigned",
            "message": "Заявку прийнято та передано менеджеру MAXIMUM+.",
        }
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Customer delivery/installation request creation failed")
        raise HTTPException(503, "Не вдалося надіслати заявку. Спробуйте пізніше.") from exc


@app.get("/api/customer-account/service-requests")
def customer_service_requests(user=Depends(customer_auth_user)):
    """Return delivery/installation tasks linked only to the signed-in customer's CRM card."""
    try:
        auth_user_id = str(user.id)
        registration = optional_row(
            DB.table("crm_customer_registrations")
            .select("status")
            .eq("auth_user_id", auth_user_id)
        )
        if not registration or registration.get("status") != "approved":
            raise HTTPException(403, "Реєстрація ще очікує підтвердження менеджера MAXIMUM+.")

        customer = optional_row(
            DB.table("crm_customers")
            .select("id")
            .eq("auth_user_id", auth_user_id)
        )
        if not customer:
            return []

        orders = (
            DB.table("crm_orders")
            .select("id,order_number,description,created_at")
            .eq("customer_id", customer["id"])
            .eq("source", "website")
            .order("created_at", desc=True)
            .limit(100)
            .execute()
            .data
            or []
        )
        request_orders = [
            row for row in orders
            if str(row.get("description") or "").startswith("ЗАЯВКА НА ДОСТАВКУ ТА МОНТАЖ")
        ]
        if not request_orders:
            return []
        order_ids = [row["id"] for row in request_orders]
        tasks = (
            DB.table("crm_jobs")
            .select("id,order_id,title,status,scheduled_at,customer_visible_notes,created_at")
            .in_("order_id", order_ids)
            .order("created_at", desc=True)
            .limit(100)
            .execute()
            .data
            or []
        )
        order_by_id = {row["id"]: row for row in request_orders}
        return [
            {
                "id": task["id"],
                "order_number": order_by_id.get(task["order_id"], {}).get("order_number"),
                "title": task.get("title"),
                "status": task.get("status"),
                "scheduled_at": task.get("scheduled_at"),
                "customer_visible_notes": task.get("customer_visible_notes"),
                "created_at": task.get("created_at"),
                "description": order_by_id.get(task["order_id"], {}).get("description"),
            }
            for task in tasks
            if task.get("order_id") in order_by_id
        ]
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Customer service request lookup failed")
        raise HTTPException(503, "Не вдалося завантажити ваші заявки.") from exc


@app.post("/api/customer-account/legacy-link")
def link_legacy_customer(body: CustomerLegacyLinkIn, user=Depends(require_roles(*STAFF_ROLES))):
    """Manager-assisted legacy linking. The manager must independently verify identity."""
    if not body.identity_verified:
        raise HTTPException(400, "Потрібно підтвердити незалежну перевірку особи клієнта.")
    try:
        target = DB.auth.admin.get_user_by_id(body.auth_user_id)
        if not getattr(target, "user", None):
            raise HTTPException(404, "Обліковий запис клієнта не знайдено.")
        result = DB.rpc("crm_link_legacy_customer", {
            "p_actor_user_id": user["user_id"],
            "p_customer_id": body.customer_id,
            "p_auth_user_id": body.auth_user_id,
            "p_verification_method": body.verification_method,
            "p_evidence_reference": body.evidence_reference,
            "p_verification_notes": body.verification_notes,
        }).execute()
        if not result.data:
            raise RuntimeError("CRM не підтвердила прив’язування.")
        return {"ok": True, "customer_id": str(result.data), "legacy_customer_id": body.customer_id, "auth_user_id": body.auth_user_id}
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Manager-verified legacy customer link failed")
        raise HTTPException(409, "Не вдалося прив’язати картку. Перевірте, чи вона або акаунт ще не прив’язані.") from exc


@app.post("/api/customer-account/password-reset/issue")
def issue_customer_password_reset(body: CustomerPasswordResetIssueIn, user=Depends(require_roles(*STAFF_ROLES))):
    """Issue a short-lived one-time recovery code after manager identity verification."""
    if not body.identity_verified:
        raise HTTPException(400, "Потрібно підтвердити незалежну перевірку особи клієнта.")
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        result = DB.rpc("crm_issue_customer_password_reset", {
            "p_actor_user_id": user["user_id"],
            "p_auth_user_id": body.auth_user_id,
            "p_token_hash": token_hash,
            "p_verification_method": body.verification_method,
            "p_evidence_reference": body.evidence_reference,
            "p_verification_notes": body.verification_notes,
        }).execute()
        if not result.data:
            raise RuntimeError("CRM не видала код відновлення.")
        return {
            "ok": True,
            "recovery_code": token,
            "expires_in_minutes": 15,
            "delivery_instruction": "Передайте код клієнту лише через канал, підтверджений під час перевірки особи. Не зберігайте код у нотатках CRM.",
        }
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Manager-assisted password reset issue failed")
        raise HTTPException(409, "Не вдалося видати код відновлення. Перевірте акаунт клієнта та повторіть після перевірки.") from exc


@app.post("/api/customer-account/password-reset/complete")
def complete_customer_password_reset(body: CustomerPasswordResetCompleteIn):
    """Consume a one-time manager-issued code and change the password server-side."""
    token_hash = hashlib.sha256(body.token.encode("utf-8")).hexdigest()
    try:
        claimed = DB.rpc("crm_consume_customer_password_reset", {"p_token_hash": token_hash}).execute()
        auth_user_id = claimed.data
        if isinstance(auth_user_id, list):
            auth_user_id = auth_user_id[0] if auth_user_id else None
        if isinstance(auth_user_id, dict):
            auth_user_id = auth_user_id.get("crm_consume_customer_password_reset") or auth_user_id.get("auth_user_id")
        if not auth_user_id:
            raise HTTPException(400, "Код відновлення недійсний, уже використаний або прострочений.")
        DB.auth.admin.update_user_by_id(str(auth_user_id), {"password": body.new_password})
        DB.rpc("crm_record_customer_password_reset_completed", {"p_auth_user_id": str(auth_user_id)}).execute()
        return {"ok": True, "message": "Пароль оновлено. Увійдіть із новим паролем."}
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Customer password reset completion failed")
        raise HTTPException(503, "Не вдалося завершити відновлення. Зверніться до менеджера для нового одноразового коду.") from exc

@app.post("/api/public/leads")
def create_public_lead(body: PublicLeadIn, request: Request):
    """Accept an explicitly consented enquiry; trusted source is assigned by the server."""
    phone = normalize_customer_phone(body.phone)
    full_name, details, city = body.full_name.strip(), body.request_details.strip(), body.city.strip()
    if len(full_name) < 2 or len(details) < 5 or len(city) < 2:
        raise HTTPException(400, "Перевірте ім’я, місто та опис звернення.")
    client_ip = get_direct_client_ip(request)
    consume_public_lead_rate_limit(phone, client_ip)

    # Keep the honeypot decision server-side. Return a generic success to avoid
    # teaching automated submitters whether the hidden field was detected.
    if body.website_url and body.website_url.strip():
        return {"ok": True, "accepted": False, "status": "received", "already_received": False}

    landing_path = (body.landing_path or "").strip()
    if landing_path and (
        not landing_path.startswith("/") or "?" in landing_path or "#" in landing_path
        or len(landing_path) > 300
    ):
        raise HTTPException(400, "Некоректна адреса сторінки звернення.")

    def clean_tag(value: Optional[str], limit: int) -> Optional[str]:
        return (value or "").strip()[:limit] or None

    lead_data = {
        "submission_id": str(body.submission_id),
        "full_name": full_name,
        "phone": phone,
        "city": city,
        "request_details": details,
        "source": "website",
        "utm_source": clean_tag(body.utm_source, 120),
        "utm_medium": clean_tag(body.utm_medium, 120),
        "utm_campaign": clean_tag(body.utm_campaign, 160),
        "utm_content": clean_tag(body.utm_content, 160),
        "utm_term": clean_tag(body.utm_term, 160),
        "landing_path": landing_path or None,
        "consent_at": datetime.now(timezone.utc).isoformat(),
        "consent_version": "contact-request-v1",
        "status": "new",
    }
    try:
        saved = DB.table("crm_leads").insert(lead_data).execute().data or []
        if saved:
            return {"ok": True, "lead_id": saved[0]["id"], "status": "new", "already_received": False}
        raise RuntimeError("CRM did not return the created lead.")
    except Exception as exc:
        # A retry with the same client submission ID cannot create a second lead.
        try:
            existing = (
                DB.table("crm_leads").select("id,status")
                .eq("submission_id", str(body.submission_id))
                .maybe_single().execute().data
            )
            if existing:
                return {
                    "ok": True, "lead_id": existing["id"],
                    "status": existing["status"], "already_received": True,
                }
        except Exception:
            logging.exception("Could not verify public lead idempotency key")
        logging.exception("Public lead creation failed")
        raise HTTPException(503, "Не вдалося зберегти звернення. Спробуйте пізніше.") from exc


@app.get("/api/leads/summary")
def leads_summary(user=Depends(require_roles(*STAFF_ROLES))):
    """Aggregate only approved CRM lead/order attribution fields for staff reporting."""
    leads = DB.table("crm_leads").select("source,status,utm_source,utm_campaign,customer_id,order_id").order("created_at", desc=True).limit(1000).execute().data or []
    orders = DB.table("crm_orders").select("id,source").order("created_at", desc=True).limit(1000).execute().data or []
    converted_leads = [
        lead for lead in leads
        if lead.get("status") == "converted" and lead.get("customer_id") and lead.get("order_id")
    ]
    linked_orders = (
        DB.table("crm_orders").select("id,customer_id")
        .in_("id", list({lead["order_id"] for lead in converted_leads}))
        .execute().data or []
        if converted_leads else []
    )
    valid_conversion_pairs = {
        (str(order.get("id")), str(order.get("customer_id")))
        for order in linked_orders
    }
    campaign_events = DB.table("crm_telegram_order_events").select("campaign_code,order_id").not_.is_("campaign_code", "null").limit(1000).execute().data or []
    status_counts = {}
    source_counts = {}
    campaign_counts = {}
    for lead in leads:
        status = lead.get("status") or "unknown"
        source = lead.get("source") or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
        source_counts[source] = source_counts.get(source, 0) + 1
        campaign = lead.get("utm_campaign")
        if campaign:
            key = f"{lead.get('utm_source') or source}:{campaign}"
            campaign_counts[key] = campaign_counts.get(key, 0) + 1
    order_sources = {}
    for order in orders:
        source = order.get("source") or "unknown"
        order_sources[source] = order_sources.get(source, 0) + 1
    telegram_campaigns = {}
    for event in campaign_events:
        code = event.get("campaign_code")
        if code:
            item = telegram_campaigns.setdefault(code, {"orders": 0})
            if event.get("order_id"):
                item["orders"] += 1
    return {
        "leads_total": len(leads),
        "lead_statuses": status_counts,
        "converted_verified": sum(
            1 for lead in converted_leads
            if (str(lead.get("order_id")), str(lead.get("customer_id"))) in valid_conversion_pairs
        ),
        "lead_sources": source_counts,
        "orders_total": len(orders),
        "order_sources": order_sources,
        "website_campaigns": [{"campaign": k, "leads": v} for k, v in sorted(campaign_counts.items())],
        "telegram_campaigns": [{"campaign": k, **v} for k, v in sorted(telegram_campaigns.items())],
        "truncated": len(leads) >= 1000 or len(orders) >= 1000,
    }


@app.get("/api/leads")
def list_leads(user=Depends(require_roles(*STAFF_ROLES))):
    """Staff-only prospect inbox; never expose this list publicly."""
    return (
        DB.table("crm_leads").select("*")
        .is_("anonymized_at", "null")
        .order("created_at", desc=True).limit(200).execute().data or []
    )


@app.get("/api/leads/{lead_id}/history")
def lead_status_history(lead_id: str, user=Depends(require_roles(*STAFF_ROLES))):
    exists = DB.table("crm_leads").select("id").eq("id", lead_id).maybe_single().execute().data
    if not exists:
        raise HTTPException(404, "Звернення не знайдено.")
    return (
        DB.table("crm_lead_status_history")
        .select("id,old_status,new_status,changed_by,changed_at")
        .eq("lead_id", lead_id).order("changed_at", desc=True).limit(100)
        .execute().data or []
    )


@app.patch("/api/leads/{lead_id}/link")
def link_lead_to_crm_records(lead_id: str, body: LeadLinkIn, user=Depends(require_roles(*STAFF_ROLES))):
    """Link a prospect to an existing customer and that customer's existing order."""
    lead = DB.table("crm_leads").select("id,customer_id,order_id,anonymized_at").eq("id", lead_id).maybe_single().execute().data
    if not lead:
        raise HTTPException(404, "Звернення не знайдено.")
    if lead.get("anonymized_at"):
        raise HTTPException(410, "Строк зберігання звернення завершився; персональні дані знеособлено.")
    customer = DB.table("crm_customers").select("id").eq("id", body.customer_id).maybe_single().execute().data
    if not customer:
        raise HTTPException(404, "Картку клієнта не знайдено.")
    order = DB.table("crm_orders").select("id,customer_id").eq("id", body.order_id).maybe_single().execute().data
    if not order:
        raise HTTPException(404, "Замовлення не знайдено.")
    if str(order.get("customer_id")) != str(body.customer_id):
        raise HTTPException(400, "Замовлення не належить вибраній картці клієнта.")
    updated = DB.table("crm_leads").update({
        "customer_id": body.customer_id,
        "order_id": body.order_id,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", lead_id).select("id").execute().data or []
    if not updated:
        raise HTTPException(409, "Не вдалося пов’язати звернення із CRM-записами.")
    return {"ok": True, "lead_id": lead_id, "customer_id": body.customer_id, "order_id": body.order_id}


@app.patch("/api/leads/{lead_id}/status")
def update_lead_status(lead_id: str, body: LeadStatusIn, user=Depends(require_roles(*STAFF_ROLES))):
    """Record staff review; conversion requires links to a real customer and order."""
    existing = (
        DB.table("crm_leads").select("id,status,customer_id,order_id,anonymized_at")
        .eq("id", lead_id).maybe_single().execute().data
    )
    if not existing:
        raise HTTPException(404, "Звернення не знайдено.")
    if existing.get("anonymized_at"):
        raise HTTPException(410, "Строк зберігання звернення завершився; персональні дані знеособлено.")
    if body.status == "converted":
        if not (existing.get("customer_id") and existing.get("order_id")):
            raise HTTPException(409, "Спочатку пов’яжіть звернення з реальною карткою клієнта та замовленням.")
        linked_order = (
            DB.table("crm_orders").select("id,customer_id")
            .eq("id", existing["order_id"]).maybe_single().execute().data
        )
        if not linked_order or str(linked_order.get("customer_id")) != str(existing["customer_id"]):
            raise HTTPException(409, "Пов’язане замовлення більше не належить вибраній картці клієнта. Перевірте зв’язок із CRM.")
    unchanged = existing.get("status") == body.status
    review_at = datetime.now(timezone.utc).isoformat()
    updated = (
        DB.table("crm_leads").update({
            "status": body.status,
            "reviewed_at": review_at,
            "reviewed_by": user["user_id"],
            "updated_at": review_at,
        }).eq("id", lead_id).select("id").execute().data or []
    )
    if not updated:
        raise HTTPException(409, "Не вдалося оновити звернення. Оновіть список і повторіть.")
    return {"ok": True, "status": body.status, "unchanged": unchanged}


@app.post("/api/leads/{lead_id}/touch")
def record_lead_interaction(lead_id: str, user=Depends(require_roles(*STAFF_ROLES))):
    """Record a meaningful staff follow-up without changing the lead status."""
    existing = (
        DB.table("crm_leads").select("id,anonymized_at")
        .eq("id", lead_id).maybe_single().execute().data
    )
    if not existing:
        raise HTTPException(404, "Звернення не знайдено.")
    if existing.get("anonymized_at"):
        raise HTTPException(410, "Строк зберігання звернення завершився; персональні дані знеособлено.")
    review_at = datetime.now(timezone.utc).isoformat()
    updated = (
        DB.table("crm_leads").update({
            "reviewed_at": review_at,
            "reviewed_by": user["user_id"],
            "updated_at": review_at,
        }).eq("id", lead_id).select("id").execute().data or []
    )
    if not updated:
        raise HTTPException(409, "Не вдалося зафіксувати взаємодію. Оновіть список і повторіть.")
    return {"ok": True, "reviewed_at": review_at}


@app.get("/api/customers")
def customers(user=Depends(require_roles(*STAFF_ROLES))):
    return DB.table("crm_customers").select("*").is_("merged_into_customer_id", "null").order("created_at", desc=True).limit(500).execute().data

@app.post("/api/customers")
def add_customer(body: CustomerIn, user=Depends(require_roles(*STAFF_ROLES))):
    data = body.model_dump()
    data["created_by"] = user["user_id"]
    return DB.table("crm_customers").insert(data).execute().data[0]

@app.get("/api/orders")
def orders(user=Depends(require_roles(*STAFF_ROLES))):
    return DB.table("crm_orders").select("*").order("created_at", desc=True).limit(500).execute().data

@app.post("/api/orders")
def add_order(body: OrderIn, user=Depends(require_roles(*STAFF_ROLES))):
    data = body.model_dump()
    data["created_by"] = user["user_id"]
    data["assigned_manager"] = user["user_id"] if user["role"] == "manager" else None
    return DB.table("crm_orders").insert(data).execute().data[0]


@app.patch("/api/orders/{order_id}/status")
def update_order_status(order_id: str, body: OrderStatusIn, user=Depends(require_roles(*STAFF_ROLES))):
    current = (
        DB.table("crm_orders")
        .select("id,status")
        .eq("id", order_id)
        .maybe_single()
        .execute()
        .data
    )
    if not current:
        raise HTTPException(404, "Замовлення не знайдено.")
    if current["status"] == body.status:
        return {"ok": True, "status": body.status, "unchanged": True}
    try:
        result = DB.rpc("crm_update_order_status", {
            "p_order_id": order_id,
            "p_status": body.status,
            "p_actor_user_id": user["user_id"],
        }).execute()
        if not result.data:
            raise HTTPException(409, "Не вдалося оновити статус замовлення.")
        return {"ok": True, "order_id": order_id, "status": body.status}
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Order status update failed")
        raise HTTPException(400, "Не вдалося змінити статус замовлення.") from exc


@app.get("/api/orders/{order_id}/history")
def order_status_history(order_id: str, user=Depends(require_roles(*STAFF_ROLES))):
    exists = DB.table("crm_orders").select("id").eq("id", order_id).maybe_single().execute().data
    if not exists:
        raise HTTPException(404, "Замовлення не знайдено.")
    return (
        DB.table("crm_order_status_history")
        .select("id,previous_status,new_status,changed_by,changed_at,source")
        .eq("order_id", order_id)
        .order("changed_at")
        .execute()
        .data
        or []
    )


def normalize_customer_phone(value: str) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if digits.startswith("0"):
        digits = "38" + digits
    if not digits.startswith("380") or len(digits) != 12:
        raise HTTPException(400, "Введіть український номер у форматі +380XXXXXXXXX.")
    return "+" + digits


def customer_registration_rate_key(kind: str, value: str) -> str:
    """Create a keyed, non-reversible identifier for the persistent rate-limit store."""
    message = f"maximum-plus:customer-registration:{kind}:{value}".encode("utf-8")
    return hmac.new(SUPABASE_SERVICE_ROLE_KEY.encode("utf-8"), message, hashlib.sha256).hexdigest()


def consume_customer_registration_rate_limit(phone: str, client_ip: str) -> None:
    """Apply shared global, visitor-IP, and phone limits; fail closed."""
    try:
        result = DB.rpc("consume_customer_registration_rate_limit", {
            "p_keys": [
                customer_registration_rate_key("global", "all"),
                customer_registration_rate_key("ip", client_ip),
                customer_registration_rate_key("phone", phone),
            ],
            "p_limits": [10000, 25, 5],
            "p_window_seconds": [86400, 900, 3600],
        }).execute()
        allowed = result.data
    except Exception as exc:
        logging.exception("Customer registration rate limiter unavailable")
        raise HTTPException(
            503,
            "Захист реєстрації тимчасово недоступний. Спробуйте пізніше.",
        ) from exc

    if allowed is False:
        raise HTTPException(
            429,
            "Забагато спроб реєстрації. Спробуйте пізніше.",
        )
    if allowed is not True:
        logging.error("Customer registration phone rate limiter returned an unexpected result")
        raise HTTPException(
            503,
            "Не вдалося перевірити ліміт реєстрації. Спробуйте пізніше.",
        )


def consume_public_lead_rate_limit(phone: str, client_ip: str) -> None:
    """Apply isolated, persistent limits to anonymous lead intake; fail closed."""
    secret = SUPABASE_SERVICE_ROLE_KEY.encode("utf-8")

    def key(kind: str, value: str) -> str:
        message = f"maximum-plus:public-lead:{kind}:{value}".encode("utf-8")
        return hmac.new(secret, message, hashlib.sha256).hexdigest()

    try:
        result = DB.rpc("consume_customer_registration_rate_limit", {
            "p_keys": [key("global", "all"), key("ip", client_ip), key("phone", phone)],
            "p_limits": [5000, 20, 5],
            "p_window_seconds": [86400, 900, 3600],
        }).execute()
        allowed = result.data
    except Exception as exc:
        logging.exception("Public lead rate limiter unavailable")
        raise HTTPException(503, "Захист форми звернення тимчасово недоступний. Спробуйте пізніше.") from exc
    if allowed is False:
        raise HTTPException(429, "Забагато звернень. Спробуйте пізніше.")
    if allowed is not True:
        logging.error("Public lead rate limiter returned an unexpected result")
        raise HTTPException(503, "Не вдалося перевірити ліміт звернень. Спробуйте пізніше.")


def customer_auth_email(phone: str) -> str:
    digest = hashlib.sha256(phone.encode("utf-8")).hexdigest()
    return f"customer-{digest}@accounts.maximum-plus.invalid"


def optional_row(query):
    """Return one row without assuming the Supabase client always returns a response object."""
    response = query.limit(1).execute()
    if response is None:
        return None
    data = getattr(response, "data", None)
    if isinstance(data, list):
        return data[0] if data else None
    return data


def is_duplicate_auth_email_error(exc: Exception) -> bool:
    """Recognize Supabase duplicate-email responses without masking unrelated failures."""
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    if status_code is not None and status_code != 422:
        return False

    response_payload = {}
    response_text = ""
    if response is not None:
        try:
            payload = response.json()
            if isinstance(payload, dict):
                response_payload = payload
        except Exception:
            pass
        try:
            response_text = response.text or ""
        except Exception:
            pass

    error_code = str(response_payload.get("code") or response_payload.get("error_code") or "").lower()
    error_message = str(response_payload.get("msg") or response_payload.get("message") or "")
    combined = f"{exc} {error_message} {response_text}".lower()
    if status_code == 422 and error_code == "email_exists":
        return True
    return "already been registered" in combined or "already registered" in combined


def find_customer_auth_user_by_email(auth_email: str):
    """Search all supported Auth pages only after create_user reports an email collision."""
    for page in range(1, 101):
        listed_users = DB.auth.admin.list_users(page=page, per_page=1000)
        page_users = getattr(listed_users, "users", None)
        if page_users is None:
            page_users = listed_users if isinstance(listed_users, list) else []
        matching_user = next(
            (item for item in page_users
             if (getattr(item, "email", None) or "").lower() == auth_email.lower()),
            None,
        )
        if matching_user:
            return matching_user
        if len(page_users) < 1000:
            break
    return None


def cleanup_unlinked_auth_user(auth_user_id: str) -> None:
    """Delete a new Auth user only after confirming no CRM registration references it."""
    if not auth_user_id:
        return
    try:
        response = (
            DB.table("crm_customer_registrations")
            .select("id")
            .eq("auth_user_id", auth_user_id)
            .limit(1)
            .execute()
        )
        if response is None or getattr(response, "data", None) is None:
            logging.error("Could not verify customer registration before Auth cleanup; leaving user intact")
            return
        if response.data:
            logging.warning(
                "Skipping Auth cleanup for %s because a CRM registration already references it",
                auth_user_id,
            )
            return
        DB.auth.admin.delete_user(auth_user_id)
    except Exception:
        logging.exception("Could not safely clean up unlinked pending Auth user %s", auth_user_id)


@app.post("/api/public/customer-registration")
def create_customer_registration(body: CustomerRegistrationIn, request: Request):
    """Create a pending customer account; manager approval is required before CRM access."""
    phone = normalize_customer_phone(body.phone)
    full_name = body.full_name.strip()
    if len(full_name) < 2:
        raise HTTPException(400, "Вкажіть ім’я та прізвище.")
    client_ip = get_direct_client_ip(request)
    consume_customer_registration_rate_limit(phone, client_ip)

    auth_user_id = None
    try:
        previous_rows = (
            DB.table("crm_customer_registrations")
            .select("id,status")
            .eq("phone", phone)
            .limit(1)
            .execute()
            .data
            or []
        )
        previous = previous_rows[0] if previous_rows else None
        if previous and previous.get("status") in {"pending", "approved"}:
            raise HTTPException(409, "Цей номер уже зареєстрований або заявка очікує перевірки.")

        auth_email = customer_auth_email(phone)
        try:
            created_user = DB.auth.admin.create_user({
                "email": auth_email,
                "password": body.password,
                # This is an internal synthetic email, not customer email verification.
                # Customer access is gated by crm_customer_registrations.status.
                "email_confirm": True,
                "user_metadata": {
                    "full_name": full_name,
                    "phone": phone,
                    "account_type": "customer",
                    "approval_status": "pending",
                },
            })
        except Exception as create_exc:
            if is_duplicate_auth_email_error(create_exc):
                raise HTTPException(
                    409,
                    "Обліковий запис для цього номера вже існує. Увійдіть або зверніться до підтримки для відновлення доступу.",
                ) from create_exc
            raise

        auth_user = getattr(created_user, "user", None) or created_user
        auth_user_id = getattr(auth_user, "id", None)
        if not auth_user_id:
            raise RuntimeError("Supabase Admin user operation did not return a user id")

        now = datetime.now(timezone.utc).isoformat()
        registration_data = {
            "auth_user_id": auth_user_id,
            "full_name": full_name,
            "phone": phone,
            "status": "pending",
            "customer_id": None,
            "reviewed_at": None,
            "reviewed_by": None,
            "created_at": now,
        }
        if previous:
            saved = (
                DB.table("crm_customer_registrations")
                .update(registration_data)
                .eq("id", previous["id"])
                .eq("status", "rejected")
                .execute()
                .data
                or []
            )
        else:
            saved = (
                DB.table("crm_customer_registrations")
                .insert(registration_data)
                .execute()
                .data
                or []
            )
        if not saved:
            raise RuntimeError("Не вдалося зберегти заявку на перевірку.")

        return {
            "ok": True,
            "status": "pending",
            "message": "Заявку прийнято. Після перевірки менеджером MAXIMUM+ ви зможете увійти до особистого кабінету.",
        }
    except HTTPException:
        if auth_user_id:
            cleanup_unlinked_auth_user(str(auth_user_id))
        raise
    except Exception as exc:
        logging.exception("Customer registration request failed")
        if auth_user_id:
            cleanup_unlinked_auth_user(str(auth_user_id))
        raise HTTPException(400, "Не вдалося надіслати заявку. Перевірте номер або спробуйте пізніше.") from exc


@app.get("/api/customer-registrations")
def customer_registrations(user=Depends(require_roles("owner", "admin", "manager"))):
    rows = DB.table("crm_customer_registrations").select("id,full_name,phone,status,created_at,auth_user_id").eq("status", "pending").order("created_at").limit(200).execute().data or []
    for row in rows:
        row["existing_matches"] = DB.table("crm_customers").select("id,full_name,auth_user_id").eq("phone", row["phone"]).limit(5).execute().data or []
    return rows


@app.post("/api/customer-registrations/{registration_id}/approve")
def approve_customer_registration(registration_id: str, body: CustomerRegistrationApprovalIn, user=Depends(require_roles("owner", "admin", "manager"))):
    # Fetch by ID regardless of status so repeated clicks are safe and explainable.
    registration = optional_row(
        DB.table("crm_customer_registrations").select("*").eq("id", registration_id)
    )
    if not registration:
        raise HTTPException(404, "Заявку не знайдено.")
    if registration["status"] == "approved":
        if registration.get("customer_id"):
            return {
                "ok": True,
                "status": "approved",
                "customer_id": registration["customer_id"],
                "already_processed": True,
            }
        raise HTTPException(409, "Заявка вже має статус підтвердженої, але картку клієнта не знайдено. Потрібна перевірка адміністратором.")
    if registration["status"] == "rejected":
        raise HTTPException(409, "Цю заявку вже відхилено. Створіть нову заявку, якщо клієнт звернувся повторно.")

    phone, auth_user_id = registration["phone"], registration["auth_user_id"]
    # Atomically claim this pending request. A short lease allows recovery if a
    # worker dies, while preventing two managers from activating the same user.
    claim_time = datetime.now(timezone.utc)
    stale_claim_before = (claim_time - timedelta(minutes=30)).isoformat()
    try:
        DB.table("crm_customer_registrations").update({"approval_claimed_at": None}) \
            .eq("id", registration_id).eq("status", "pending") \
            .lt("approval_claimed_at", stale_claim_before).execute()
        claimed = (
            DB.table("crm_customer_registrations")
            .update({"approval_claimed_at": claim_time.isoformat()})
            .eq("id", registration_id).eq("status", "pending")
            .is_("approval_claimed_at", "null")
            .select("id")
            .execute().data or []
        )
    except Exception as exc:
        logging.exception("Could not claim customer registration approval")
        raise HTTPException(503, "Не вдалося безпечно зарезервувати заявку. Спробуйте ще раз.") from exc
    if not claimed:
        raise HTTPException(409, "Заявку вже опрацьовує інший менеджер. Оновіть список і перевірте її статус.")

    # Record the independently completed identity check before granting access.
    # This append-only audit event is retained even if a later activation step fails.
    # Keep evidence references concise; never store copies of identity documents here.
    # Never claim a legacy CRM card by phone/name alone. Reuse only a card
    # already tied to this exact Auth identity; legacy linking is a separate,
    # manager-audited workflow with independent identity verification.
    customer_id, created_customer = None, False
    try:
        existing_rows = (
            DB.table("crm_customers")
            .select("id")
            .eq("auth_user_id", auth_user_id)
            .limit(1)
            .execute()
            .data
            or []
        )
        existing_customer = existing_rows[0] if existing_rows else None
        DB.table("crm_audit_logs").insert({
            "actor_user_id": user["user_id"],
            "action": "customer_registration_identity_verified",
            "entity_type": "customer_registration",
            "entity_id": registration_id,
            "details": {
                "verification_method": body.verification_method,
                "evidence_reference": body.evidence_reference,
                "verification_notes": body.verification_notes,
                "identity_verified": True,
            },
        }).execute()
        if existing_customer:
            customer_id = existing_customer["id"]
        else:
            customer_rows = DB.table("crm_customers").insert({
                "full_name": registration["full_name"], "phone": phone, "city": "Миколаїв",
                "notes": "Особистий кабінет MAXIMUM+: підтверджено менеджером.", "auth_user_id": auth_user_id,
            }).execute().data or []
            if not customer_rows:
                raise RuntimeError("Не вдалося створити картку клієнта.")
            customer_id, created_customer = customer_rows[0]["id"], True
        DB.auth.admin.update_user_by_id(auth_user_id, {
            "email_confirm": True,
            "user_metadata": {"full_name": registration["full_name"], "phone": phone, "account_type": "customer", "approval_status": "approved"},
        })
        updated = (
            DB.table("crm_customer_registrations")
            .update({
                "status": "approved", "reviewed_at": datetime.now(timezone.utc).isoformat(),
                "reviewed_by": user["user_id"], "customer_id": customer_id,
                "approval_claimed_at": None,
            })
            .eq("id", registration_id)
            .eq("status", "pending")
            .eq("approval_claimed_at", claim_time.isoformat())
            .select("id")
            .execute()
            .data
            or []
        )
        if not updated:
            # Another manager may have completed the same request while this
            # request was running. Treat that as success only if it is approved.
            latest = optional_row(
                DB.table("crm_customer_registrations")
                .select("status,customer_id")
                .eq("id", registration_id)
            )
            if latest and latest.get("status") == "approved" and latest.get("customer_id"):
                return {
                    "ok": True,
                    "status": "approved",
                    "customer_id": latest["customer_id"],
                    "already_processed": True,
                }
            raise RuntimeError("Заявка змінилася під час підтвердження.")
        return {"ok": True, "status": "approved", "customer_id": customer_id}
    except Exception as exc:
        logging.exception("Customer registration approval failed")
        # Keep any created customer row for a safe retry: it is still inaccessible
        # while the registration is pending. Do not revoke email confirmation here;
        # another request may already have completed the Auth-side operation.
        try:
            DB.table("crm_customer_registrations").update({"approval_claimed_at": None}) \
                .eq("id", registration_id).eq("status", "pending") \
                .eq("approval_claimed_at", claim_time.isoformat()).execute()
        except Exception:
            logging.exception("Could not release customer registration approval claim")
        raise HTTPException(500, "Не вдалося підтвердити реєстрацію. Заявка залишиться на перевірці.") from exc


@app.post("/api/customer-registrations/{registration_id}/reject")
def reject_customer_registration(registration_id: str, user=Depends(require_roles("owner", "admin", "manager"))):
    registration = optional_row(
        DB.table("crm_customer_registrations")
        .select("id,auth_user_id,status")
        .eq("id", registration_id)
        .eq("status", "pending")
    )
    if not registration:
        raise HTTPException(404, "Заявку не знайдено або її вже опрацьовано.")
    DB.auth.admin.delete_user(registration["auth_user_id"])
    DB.table("crm_customer_registrations").update({
        "status": "rejected", "reviewed_at": datetime.now(timezone.utc).isoformat(), "reviewed_by": user["user_id"],
    }).eq("id", registration_id).execute()
    return {"ok": True, "status": "rejected"}


@app.post("/api/public/telegram-order")
def create_telegram_order(body: TelegramOrderIn, x_crm_webhook_secret: Optional[str] = Header(default=None)):
    if not CRM_WEBHOOK_SECRET:
        raise HTTPException(503, "Інтеграція Telegram із CRM ще не налаштована.")
    if not x_crm_webhook_secret or not secrets.compare_digest(x_crm_webhook_secret, CRM_WEBHOOK_SECRET):
        raise HTTPException(401, "Недійсний ключ інтеграції.")

    try:
        phone = normalize_customer_phone(body.phone)
        address = (body.address or "").strip().strip(" \t\r\n\"'«»“”„") or None
        telegram_user_id = str(body.telegram_user_id or "").strip() or None
        telegram_username = str(body.telegram_username or "").strip().lstrip("@") or None
        if telegram_user_id and not re.fullmatch(r"[0-9]{1,20}", telegram_user_id):
            raise HTTPException(400, "Недійсний Telegram ID.")

        description = "\n".join([
            f"Напрям: {body.category.strip()}",
            f"Запит: {body.details.strip()}",
            f"Товар / обладнання: {(body.product or 'Не вказано').strip()}",
            f"Побажання: {(body.preferences or 'Не вказано').strip()}",
            f"Адреса: {address or 'Не вказано'}",
            f"Telegram: @{telegram_username}" if telegram_username else "Telegram: не вказано",
            f"Telegram ID: {telegram_user_id or 'не вказано'}",
        ])
        rows = DB.rpc("crm_create_telegram_order", {
            "p_telegram_update_id": body.telegram_update_id,
            "p_telegram_user_id": telegram_user_id,
            "p_telegram_username": telegram_username,
            "p_full_name": body.full_name.strip(),
            "p_phone": phone,
            "p_city": body.city.strip(),
            "p_address": address,
            "p_description": description,
        }).execute().data or []
        if not rows:
            raise RuntimeError("Telegram order RPC returned no result.")
        order = rows[0]
        # Campaign attribution is keyed by Telegram update ID; replay-safe retries
        # can restore metadata if the first post-RPC attribution write failed.
        if body.campaign_code:
            DB.table("crm_telegram_order_events").update({
                "campaign_code": body.campaign_code,
                "campaign_source": "telegram",
            }).eq("telegram_update_id", body.telegram_update_id).execute()
        return {
            "ok": True,
            "order_id": order["order_id"],
            "order_number": order["order_number"],
            "already_processed": bool(order["already_processed"]),
        }
    except HTTPException:
        raise
    except Exception as exc:
        if "TELEGRAM_IDENTITY_CONFLICT" in str(exc):
            raise HTTPException(409, "Telegram-акаунт або номер уже пов’язаний з іншою карткою. Потрібна перевірка менеджера.") from exc
        logging.exception("Telegram-to-CRM order registration failed")
        raise HTTPException(502, "Не вдалося зареєструвати заявку в CRM.") from exc


@app.get("/api/public/products")
def public_products(q: Optional[str] = None, category: Optional[str] = None):
    """Read-only public catalog: expose active products only, never staff-only fields."""
    try:
        query = (
            DB.table("crm_products")
            .select("id,sku,name,description,price,stock_quantity,category,unit,image_url")
            .eq("is_active", True)
            .order("name")
            .limit(300)
        )
        rows = query.execute().data or []
        needle = (q or "").strip().casefold()
        category_filter = (category or "").strip().casefold()
        if needle:
            rows = [
                row for row in rows
                if needle in " ".join(str(row.get(key) or "") for key in ("name", "sku", "description", "category")).casefold()
            ]
        if category_filter:
            rows = [row for row in rows if str(row.get("category") or "").casefold() == category_filter]
        return rows
    except Exception as exc:
        logging.exception("Public catalog lookup failed")
        raise HTTPException(503, "Каталог тимчасово недоступний. Спробуйте пізніше.") from exc


@app.post("/api/customer-account/orders")
def create_customer_web_order(body: CustomerOrderIn, user=Depends(customer_auth_user)):
    """Create a new CRM order for the authenticated customer's own linked card."""
    try:
        registration = (
            DB.table("crm_customer_registrations")
            .select("status")
            .eq("auth_user_id", str(user.id))
            .maybe_single()
            .execute()
        )
        registration_data = registration.data if registration else None
        if not registration_data or registration_data.get("status") != "approved":
            raise HTTPException(403, "Для оформлення замовлення потрібен активний акаунт MAXIMUM+.")

        linked = (
            DB.table("crm_customers")
            .select("id")
            .eq("auth_user_id", str(user.id))
            .maybe_single()
            .execute()
        )
        if not linked or not linked.data:
            raise HTTPException(403, "Картку клієнта не знайдено. Зверніться до менеджера MAXIMUM+.")

        quantities = {}
        for item in body.items:
            quantities[item.product_id] = quantities.get(item.product_id, 0) + item.quantity
        if len(quantities) > 30:
            raise HTTPException(400, "Забагато позицій у замовленні.")

        products = (
            DB.table("crm_products")
            .select("id,name,sku,price,is_active,stock_quantity")
            .in_("id", list(quantities.keys()))
            .eq("is_active", True)
            .execute()
            .data
            or []
        )
        if len(products) != len(quantities):
            raise HTTPException(400, "Один із товарів більше недоступний. Оновіть каталог.")

        from decimal import Decimal, InvalidOperation
        total = Decimal("0")
        lines = ["Замовлення із сайту MAXIMUM+:"]
        for product in products:
            quantity = quantities[product["id"]]
            try:
                price = Decimal(str(product.get("price") or "0"))
            except InvalidOperation as exc:
                raise HTTPException(503, "Не вдалося перевірити ціну товару.") from exc
            if price < 0:
                raise HTTPException(503, "Для товару налаштована некоректна ціна.")
            total += price * quantity
            stock = int(product.get("stock_quantity") or 0)
            availability = "є залишок" if stock >= quantity else "потрібно підтвердити наявність"
            lines.append(
                f"- {product['name']} (артикул: {product.get('sku') or '—'}) × {quantity}; "
                f"{price:.2f} грн/од.; {availability}"
            )
        lines.append(f"Місто: {body.city.strip()}")
        lines.append(f"Адреса: {(body.address or 'Уточнити з менеджером').strip()}")
        if body.notes and body.notes.strip():
            lines.append(f"Побажання клієнта: {body.notes.strip()}")

        created = (
            DB.table("crm_orders")
            .insert({
                "customer_id": linked.data["id"],
                "source": "website",
                "status": "new",
                "description": "\n".join(lines),
                "total_amount": float(total),
            })
            .execute()
            .data
            or []
        )
        if not created:
            raise RuntimeError("CRM did not return the created order.")
        order = created[0]
        return {
            "ok": True,
            "order_id": order["id"],
            "order_number": order.get("order_number"),
            "status": order.get("status") or "new",
            "total_amount": float(total),
            "message": "Замовлення передано менеджеру MAXIMUM+ для підтвердження."
        }
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("Website customer order creation failed")
        raise HTTPException(503, "Не вдалося оформити замовлення. Спробуйте ще раз або зверніться до менеджера.") from exc


@app.get("/api/products")
def products(user=Depends(require_roles(*STAFF_ROLES))):
    return DB.table("crm_products").select("*").order("name").limit(1000).execute().data

@app.post("/api/products")
def add_product(body: ProductIn, user=Depends(require_roles(*STAFF_ROLES))):
    data = body.model_dump()
    data["stock_quantity"] = 0
    data["is_active"] = True
    result = DB.table("crm_products").insert(data).execute().data
    return result[0]

@app.get("/api/stock-movements")
def stock_movements(user=Depends(require_roles(*STAFF_ROLES))):
    return DB.table("crm_stock_movements").select("*").order("created_at", desc=True).limit(300).execute().data

@app.post("/api/stock-movements")
def add_stock_movement(body: StockMovementIn, user=Depends(require_roles("owner", "manager"))):
    # Manual movements are restricted to owner/manager and cannot bypass
    # the controlled receipt and delivery-note approval workflows.
    allowed = {"writeoff", "return", "adjustment"}
    if body.movement_type not in allowed:
        raise HTTPException(
            403,
            "Прихід оформлюється через Прихідні накладні, а видача/продаж — через Видаткові накладні",
        )
    if body.quantity == 0:
        raise HTTPException(400, "Кількість не може дорівнювати нулю")
    if body.movement_type == "return" and body.quantity < 0:
        raise HTTPException(400, "Для повернення вкажіть додатну кількість")
    if body.movement_type in {"writeoff", "adjustment"} and body.quantity < 0:
        raise HTTPException(400, "Кількість для ручного списання/коригування має бути додатною")
    delta = -body.quantity if body.movement_type == "writeoff" else body.quantity
    try:
        result = DB.rpc("crm_record_stock_movement", {
            "p_product_id": body.product_id,
            "p_movement_type": body.movement_type,
            "p_quantity_delta": delta,
            "p_unit_cost": body.unit_cost,
            "p_reference": body.reference,
            "p_notes": body.notes,
            "p_created_by": user["user_id"],
        }).execute()
        return result.data
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc

@app.get("/api/jobs")
def jobs(user=Depends(require_roles("owner", "admin", "manager", "master"))):
    query = DB.table("crm_jobs").select("*").order("created_at", desc=True)
    if user["role"] == "master":
        query = query.eq("assigned_master", user["user_id"])
    return query.limit(500).execute().data

@app.post("/api/jobs")
def add_job(body: JobIn, user=Depends(require_roles(*STAFF_ROLES))):
    data = body.model_dump()
    data["created_by"] = user["user_id"]
    return DB.table("crm_jobs").insert(data).execute().data[0]

@app.patch("/api/jobs/{job_id}/status")
def update_job_status(job_id: str, status: str, user=Depends(require_roles("owner", "admin", "manager", "master"))):
    allowed = {"assigned", "accepted", "in_progress", "blocked", "completed", "cancelled"}
    if status not in allowed:
        raise HTTPException(400, "Невідомий статус")
    q = optional_row(DB.table("crm_jobs").select("id,assigned_master").eq("id", job_id))
    if not q or (user["role"] == "master" and q["assigned_master"] != user["user_id"]):
        raise HTTPException(404, "Завдання не знайдено")
    if user["role"] == "master" and status not in {"accepted", "in_progress", "blocked", "completed"}:
        raise HTTPException(403, "Цей статус недоступний майстру")
    patch = {"status": status, "updated_at": datetime.now(timezone.utc).isoformat()}
    if status == "completed":
        patch["completed_at"] = datetime.now(timezone.utc).isoformat()
    return DB.table("crm_jobs").update(patch).eq("id", job_id).execute().data

@app.get("/api/team")
def team(user=Depends(require_roles(*ADMIN_ROLES))):
    return DB.table("crm_profiles").select("user_id,full_name,phone,role,is_active,created_at").order("created_at").execute().data

@app.get("/api/masters")
def masters(user=Depends(require_roles(*STAFF_ROLES))):
    return DB.table("crm_profiles").select("user_id,full_name,phone").eq("role", "master").eq("is_active", True).order("full_name").execute().data

@app.post("/api/team/{user_id}/deactivate")
def deactivate(user_id: str, user=Depends(require_roles("owner"))):
    if user_id == user["user_id"]:
        raise HTTPException(400, "Власник не може вимкнути власний доступ")
    return DB.table("crm_profiles").update({"is_active": False}).eq("user_id", user_id).execute().data

@app.post("/api/gmail/connect")
def gmail_connect(user=Depends(require_roles(*ADMIN_ROLES))):
    flow = gmail_oauth_flow()
    state = secrets.token_urlsafe(32)
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    DB.table("crm_gmail_oauth_states").insert({"state_hash": state_hash, "user_id": user["user_id"], "expires_at": expires_at}).execute()
    authorization_url, _ = flow.authorization_url(state=state, access_type="offline",
        include_granted_scopes="true", prompt="select_account consent")
    return {"authorization_url": authorization_url}

@app.get("/auth/google/callback")
def google_callback(code: Optional[str] = None, state: Optional[str] = None, error: Optional[str] = None):
    if not state:
        return RedirectResponse("/?gmail=error", status_code=303)
    state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
    try:
        state_row = optional_row(DB.table("crm_gmail_oauth_states").select("*").eq("state_hash", state_hash))
        if not state_row:
            return RedirectResponse("/?gmail=expired", status_code=303)
        DB.table("crm_gmail_oauth_states").delete().eq("state_hash", state_hash).execute()
        expiry = datetime.fromisoformat(state_row["expires_at"].replace("Z", "+00:00"))
        if expiry <= datetime.now(timezone.utc):
            return RedirectResponse("/?gmail=expired", status_code=303)
        if error or not code:
            return RedirectResponse("/?gmail=denied", status_code=303)
        owner = optional_row(DB.table("crm_profiles").select("user_id,role,is_active").eq("user_id", state_row["user_id"]))
        if not owner or not owner.get("is_active") or owner.get("role") not in ADMIN_ROLES:
            return RedirectResponse("/?gmail=error", status_code=303)
        flow = gmail_oauth_flow(state=state)
        flow.fetch_token(code=code)
        credentials = flow.credentials
        if not credentials.refresh_token:
            return RedirectResponse("/?gmail=reauthorize", status_code=303)
        gmail = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        mailbox = gmail.users().getProfile(userId="me").execute().get("emailAddress")
        if not mailbox:
            return RedirectResponse("/?gmail=error", status_code=303)
        encrypted_credentials = gmail_token_cipher().encrypt(credentials.to_json().encode("utf-8")).decode("utf-8")
        DB.table("crm_gmail_accounts").upsert({
            "mailbox": mailbox, "google_user_id": mailbox, "connected_by": state_row["user_id"],
            "connected_at": datetime.now(timezone.utc).isoformat(), "sync_state": "connected",
            "credentials_encrypted": encrypted_credentials, "scopes": GMAIL_SCOPES,
            "token_expiry": credentials.expiry.isoformat() if credentials.expiry else None,
        }, on_conflict="mailbox").execute()
        return RedirectResponse("/?gmail=connected", status_code=303)
    except HTTPException:
        raise
    except Exception:
        logging.exception("Gmail OAuth callback failed")
        return RedirectResponse("/?gmail=error", status_code=303)

@app.get("/api/gmail/status")
def gmail_status(user=Depends(require_roles(*ADMIN_ROLES))):
    return DB.table("crm_gmail_accounts").select("mailbox,connected_at,last_sync_at,sync_state").execute().data

def list_gmail_messages(service, user_id="me", query="newer_than:30d", limit=500):
    """Return Gmail message IDs, following page tokens but enforcing a safe cap."""
    messages = []
    page_token = None
    while len(messages) < limit:
        page_size = min(100, limit - len(messages))
        response = service.users().messages().list(
            userId=user_id, q=query, pageToken=page_token, maxResults=page_size
        ).execute()
        messages.extend(response.get("messages", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return messages[:limit]

def gmail_header(headers, name):
    for item in headers or []:
        if item.get("name", "").lower() == name.lower():
            return item.get("value", "")
    return ""

@app.post("/api/gmail/sync")
def gmail_sync(user=Depends(require_roles(*ADMIN_ROLES))):
    accounts = (
        DB.table("crm_gmail_accounts")
        .select("*")
        .order("connected_at")
        .execute()
        .data
        or []
    )
    if not accounts:
        raise HTTPException(409, "Спочатку підключіть Gmail через Google.")

    cipher = gmail_token_cipher()
    results = []
    for account in accounts:
        try:
            encrypted = account.get("credentials_encrypted")
            if not encrypted:
                raise RuntimeError("Для цієї пошти немає збереженого OAuth-дозволу. Підключіть Gmail повторно.")
            credentials_json = cipher.decrypt(encrypted.encode("utf-8")).decode("utf-8")
            credentials = Credentials.from_authorized_user_info(json.loads(credentials_json), scopes=GMAIL_SCOPES)
            service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
            message_refs = list_gmail_messages(service, query="newer_than:30d", limit=500)
            rows = []
            for ref in message_refs:
                msg = service.users().messages().get(
                    userId="me", id=ref["id"], format="metadata",
                    metadataHeaders=["From", "To", "Subject", "Date"]
                ).execute()
                payload = msg.get("payload", {})
                headers = payload.get("headers", [])
                recipients = [v.strip() for v in gmail_header(headers, "To").split(",") if v.strip()]
                internal_ms = msg.get("internalDate")
                received_at = datetime.fromtimestamp(int(internal_ms) / 1000, tz=timezone.utc).isoformat() if internal_ms else datetime.now(timezone.utc).isoformat()
                rows.append({
                    "gmail_account_id": account["id"],
                    "provider_message_id": msg["id"],
                    "thread_id": msg.get("threadId"),
                    "sender": gmail_header(headers, "From"),
                    "recipients": recipients,
                    "subject": gmail_header(headers, "Subject"),
                    "snippet": msg.get("snippet", ""),
                    "received_at": received_at,
                    "attachment_metadata": [],
                })
            if rows:
                DB.table("crm_emails").upsert(rows, on_conflict="provider_message_id").execute()
            encrypted_updated = cipher.encrypt(credentials.to_json().encode("utf-8")).decode("utf-8")
            DB.table("crm_gmail_accounts").update({
                "credentials_encrypted": encrypted_updated,
                "token_expiry": credentials.expiry.isoformat() if credentials.expiry else None,
                "last_sync_at": datetime.now(timezone.utc).isoformat(),
                "sync_state": "synced",
            }).eq("id", account["id"]).execute()
            results.append({
                "mailbox": account["mailbox"],
                "fetched": len(message_refs),
                "saved": len(rows),
                "status": "synced",
            })
        except Exception as exc:
            logging.exception("Gmail synchronization failed for one mailbox")
            DB.table("crm_gmail_accounts").update({"sync_state": "error"}).eq("id", account["id"]).execute()
            results.append({
                "mailbox": account.get("mailbox", "невідома скринька"),
                "fetched": 0,
                "saved": 0,
                "status": "error",
                "message": str(exc)[:300],
            })

    return {
        "accounts": results,
        "fetched": sum(item["fetched"] for item in results),
        "saved": sum(item["saved"] for item in results),
        "query": "newer_than:30d",
    }


@app.get("/api/gmail/emails")
def gmail_emails(user=Depends(require_roles(*ADMIN_ROLES))):
    return DB.table("crm_emails").select("id,sender,recipients,subject,snippet,received_at,linked_order_id").order("received_at", desc=True).limit(50).execute().data
