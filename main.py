import os
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, Depends, HTTPException, Header
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from supabase import create_client, Client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_ANON_KEY = os.environ["SUPABASE_ANON_KEY"]
SUPABASE_SERVICE_ROLE_KEY = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
SUPABASE_AUTH = create_client(SUPABASE_URL, SUPABASE_ANON_KEY)
DB: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)

app = FastAPI(title="MAXIMUM+ CRM", version="0.1.0")
ACTIVE_ROLES = {"owner", "admin", "manager", "master"}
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

class CustomerIn(BaseModel):
    full_name: str
    phone: str
    email: Optional[str] = None
    city: str = "Миколаїв"
    address: Optional[str] = None
    notes: Optional[str] = None

class OrderIn(BaseModel):
    customer_id: str
    source: str = "crm"
    description: Optional[str] = None
    total_amount: float = Field(default=0, ge=0)

class JobIn(BaseModel):
    order_id: str
    title: str
    description: Optional[str] = None
    assigned_master: Optional[str] = None

@app.get("/health")
def health():
    return {"ok": True, "service": "maximum-plus-crm"}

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
    if user["role"] == "master":
        jobs = DB.table("crm_jobs").select("id,status,title,description,scheduled_at,order_id").eq("assigned_master", user["user_id"]).order("created_at", desc=True).execute().data
        return {"role": user["role"], "jobs": jobs}
    orders = DB.table("crm_orders").select("id,order_number,status,total_amount,source,created_at,customer_id").order("created_at", desc=True).limit(100).execute().data
    customers = DB.table("crm_customers").select("id,full_name,phone,city").order("created_at", desc=True).limit(100).execute().data
    jobs = DB.table("crm_jobs").select("id,status,title,assigned_master,order_id,scheduled_at").order("created_at", desc=True).limit(100).execute().data
    return {"role": user["role"], "orders": orders, "customers": customers, "jobs": jobs}

@app.get("/api/customers")
def customers(user=Depends(require_roles(*STAFF_ROLES))):
    return DB.table("crm_customers").select("*").order("created_at", desc=True).limit(500).execute().data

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

@app.get("/api/jobs")
def jobs(user=Depends(current_user)):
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
def update_job_status(job_id: str, status: str, user=Depends(current_user)):
    allowed = {"assigned", "accepted", "in_progress", "blocked", "completed", "cancelled"}
    if status not in allowed:
        raise HTTPException(400, "Невідомий статус")
    q = DB.table("crm_jobs").select("id,assigned_master").eq("id", job_id).maybe_single().execute().data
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

@app.get("/api/gmail/status")
def gmail_status(user=Depends(require_roles(*ADMIN_ROLES))):
    return DB.table("crm_gmail_accounts").select("mailbox,connected_at,last_sync_at,sync_state").execute().data
