from datetime import date, timedelta, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field


ACCOUNTING_ROLES = ("owner", "admin", "accountant")


class ExpenseIn(BaseModel):
    expense_date: date = Field(default_factory=date.today)
    category: Literal["закупівля товару", "доставка", "зарплата", "оренда", "реклама",
                      "комунальні послуги", "монтаж", "податки", "банківські послуги", "інше"]
    description: str = Field(min_length=2, max_length=500)
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    vendor: Optional[str] = Field(default=None, max_length=200)
    payment_method: Literal["cash", "bank_transfer", "card", "other"] = "cash"
    document_reference: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=2000)


class AccountingSettingsIn(BaseModel):
    tax_regime: Literal["not_configured", "general", "single_tax"]
    vat_registered: bool = False
    vat_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100, max_digits=7, decimal_places=4)
    vat_prices_include_tax: bool = True
    single_tax_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100, max_digits=7, decimal_places=4)
    income_tax_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100, max_digits=7, decimal_places=4)
    notes: Optional[str] = Field(default=None, max_length=2000)


def _decimal(value):
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")



def calculate_financial_totals(payments, expenses, movements, settings):
    """Pure management calculations, isolated for deterministic unit testing."""
    revenue = sum((_decimal(row.get("amount")) for row in payments), Decimal("0"))
    expense_total = sum((_decimal(row.get("amount")) for row in expenses), Decimal("0"))
    inventory_purchases = sum(
        (_decimal(row.get("amount")) for row in expenses
         if row.get("category") == "закупівля товару"),
        Decimal("0"),
    )
    operating_expenses = expense_total - inventory_purchases
    cogs = sum(
        (abs(_decimal(row.get("quantity_delta"))) * _decimal(row.get("unit_cost"))
         for row in movements),
        Decimal("0"),
    )
    gross_profit = revenue - cogs
    operating_profit = gross_profit - operating_expenses

    vat_estimate = Decimal("0")
    tax_estimate = Decimal("0")
    tax_regime = settings.get("tax_regime", "not_configured")
    configured = tax_regime in {"general", "single_tax"}

    if configured and settings.get("vat_registered"):
        rate = _decimal(settings.get("vat_rate")) / Decimal("100")
        if rate:
            vat_estimate = (
                revenue * rate / (Decimal("1") + rate)
                if settings.get("vat_prices_include_tax", True)
                else revenue * rate
            )

    if tax_regime == "single_tax":
        tax_estimate = revenue * _decimal(settings.get("single_tax_rate")) / Decimal("100")
    elif tax_regime == "general":
        tax_estimate = max(operating_profit, Decimal("0")) * _decimal(
            settings.get("income_tax_rate")
        ) / Decimal("100")

    return {
        "revenue": revenue,
        "expense_total": expense_total,
        "inventory_purchases": inventory_purchases,
        "operating_expenses": operating_expenses,
        "cogs": cogs,
        "gross_profit": gross_profit,
        "operating_profit": operating_profit,
        "vat_estimate": vat_estimate,
        "tax_estimate": tax_estimate,
        "tax_configured": totals["tax_configured"],
    }


def build_accounting_router(db, require_roles):
    router = APIRouter(prefix="/api/accounting", tags=["accounting"])
    allowed = require_roles(*ACCOUNTING_ROLES)

    @router.get("/settings")
    def get_settings(user=Depends(allowed)):
        result = db.table("crm_accounting_settings").select("*").eq("id", 1).maybe_single().execute()
        return result.data or {"id": 1, "tax_regime": "not_configured", "vat_registered": False,
                               "vat_rate": 0, "vat_prices_include_tax": True,
                               "single_tax_rate": 0, "income_tax_rate": 0, "currency": "UAH"}

    @router.put("/settings")
    def update_settings(body: AccountingSettingsIn, user=Depends(require_roles("owner"))):
        payload = body.model_dump()
        payload["updated_by"] = user["user_id"]
        payload["updated_at"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
        result = db.table("crm_accounting_settings").upsert({"id": 1, **payload}).execute()
        db.table("crm_audit_logs").insert({
            "actor_user_id": user["user_id"], "action": "update",
            "entity_type": "accounting_settings", "details": {
                "tax_regime": body.tax_regime, "vat_registered": body.vat_registered
            }
        }).execute()
        return result.data[0] if result.data else {"ok": True}

    @router.get("/expenses")
    def list_expenses(user=Depends(allowed)):
        return (db.table("crm_expenses").select("*").order("expense_date", desc=True)
                .limit(500).execute().data or [])

    @router.post("/expenses")
    def create_expense(body: ExpenseIn, user=Depends(allowed)):
        payload = body.model_dump(mode="json")
        payload.update({"created_by": user["user_id"], "status": "draft"})
        result = db.table("crm_expenses").insert(payload).execute()
        if not result.data:
            raise HTTPException(500, "Не вдалося зберегти витрату.")
        expense = result.data[0]
        db.table("crm_audit_logs").insert({
            "actor_user_id": user["user_id"], "action": "create",
            "entity_type": "expense", "entity_id": expense["id"],
            "details": {"amount": str(body.amount), "category": body.category}
        }).execute()
        return expense

    @router.post("/expenses/{expense_id}/confirm")
    def confirm_expense(expense_id: str, user=Depends(require_roles("owner", "admin"))):
        result = (db.table("crm_expenses").update({
            "status": "confirmed", "confirmed_by": user["user_id"],
            "confirmed_at": datetime.now(timezone.utc).isoformat(), "updated_at": datetime.now(timezone.utc).isoformat()
        }).eq("id", expense_id).eq("status", "draft").execute())
        if not result.data:
            raise HTTPException(409, "Витрату не знайдено або її вже опрацьовано.")
        db.table("crm_audit_logs").insert({
            "actor_user_id": user["user_id"], "action": "confirm",
            "entity_type": "expense", "entity_id": expense_id, "details": {}
        }).execute()
        return result.data[0]

    @router.get("/dashboard")
    def dashboard(period: Literal["day", "month", "quarter", "year", "all"] = Query(default="month"), user=Depends(allowed)):
        today = date.today()
        if period == "day":
            start_date, end_date = today, today + timedelta(days=1)
        elif period == "quarter":
            quarter_month = ((today.month - 1) // 3) * 3 + 1
            start_date = date(today.year, quarter_month, 1)
            next_month = quarter_month + 3
            end_date = date(today.year + (next_month > 12), next_month - 12 if next_month > 12 else next_month, 1)
        elif period == "year":
            start_date, end_date = date(today.year, 1, 1), date(today.year + 1, 1, 1)
        elif period == "all":
            start_date = end_date = None
        else:
            start_date = date(today.year, today.month, 1)
            end_date = date(today.year + (today.month == 12), 1 if today.month == 12 else today.month + 1, 1)

        settings_result = db.table("crm_accounting_settings").select("*").eq("id", 1).maybe_single().execute()
        settings = settings_result.data or {"tax_regime": "not_configured", "vat_registered": False}
        payments_query = db.table("crm_payments").select("amount,status,paid_at,order_id").eq("status", "paid")
        expenses_query = db.table("crm_expenses").select("amount,status,expense_date,category").eq("status", "confirmed")
        movements_query = db.table("crm_stock_movements").select("quantity_delta,unit_cost,movement_type,created_at").eq("movement_type", "sale")
        if start_date and end_date:
            payments_query = payments_query.gte("paid_at", start_date.isoformat()).lt("paid_at", end_date.isoformat())
            expenses_query = expenses_query.gte("expense_date", start_date.isoformat()).lt("expense_date", end_date.isoformat())
            movements_query = movements_query.gte("created_at", start_date.isoformat()).lt("created_at", end_date.isoformat())
        payments = payments_query.limit(5000).execute().data or []
        expenses = expenses_query.limit(5000).execute().data or []
        movements = movements_query.limit(5000).execute().data or []
        totals = calculate_financial_totals(payments, expenses, movements, settings)
        money = lambda n: str(n.quantize(Decimal("0.01")))
        return {
            "currency": "UAH", "period": period, "period_start": start_date.isoformat() if start_date else None, "period_end_exclusive": end_date.isoformat() if end_date else None, "tax_regime": settings.get("tax_regime", "not_configured"),
            "tax_configured": configured, "paid_revenue": money(totals["revenue"]),
            "cost_of_goods_sold_estimate": money(totals["cogs"]), "gross_profit_estimate": money(totals["gross_profit"]),
            "confirmed_expenses": money(totals["expense_total"]), "inventory_purchases": money(totals["inventory_purchases"]),
            "operating_expenses": money(totals["operating_expenses"]), "operating_profit_estimate": money(totals["operating_profit"]),
            "vat_estimate": money(totals["vat_estimate"]), "income_or_single_tax_estimate": money(totals["tax_estimate"]),
            "tax_reserve_estimate": money(totals["vat_estimate"] + totals["tax_estimate"]),
            "cash_after_confirmed_expenses_estimate": money(totals["revenue"] - totals["expense_total"]),
            "paid_payment_count": len(payments), "confirmed_expense_count": len(expenses),
            "note": "Оціночна управлінська аналітика, не податкова декларація. Закупівлі товару показані окремо, щоб не дублювати собівартість проданих товарів. Перевірте налаштування з бухгалтером."
        }

    return router
