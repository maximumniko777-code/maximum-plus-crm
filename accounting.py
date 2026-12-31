from datetime import date, timedelta, datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
from typing import Optional, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field


ACCOUNTING_ROLES = ("owner", "admin", "accountant")
KYIV_TZ = ZoneInfo("Europe/Kyiv")
# Tax estimates remain disabled until the owner explicitly approves registration and regime settings.
TAX_CALCULATIONS_ENABLED = False


class ExpenseIn(BaseModel):
    expense_date: date = Field(default_factory=lambda: datetime.now(KYIV_TZ).date())
    category: Literal["закупівля товару", "доставка", "зарплата", "оренда", "реклама",
                      "комунальні послуги", "монтаж", "податки", "банківські послуги", "інше"]
    description: str = Field(min_length=2, max_length=500)
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    vendor: Optional[str] = Field(default=None, max_length=200)
    payment_method: Literal["cash", "bank_transfer", "card", "other"] = "cash"
    document_reference: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=2000)


def _decimal(value):
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")



def _fetch_all(query, page_size=1000):
    """Fetch every matching Supabase row in bounded pages, not just the API default cap."""
    rows = []
    offset = 0
    while True:
        result = query.range(offset, offset + page_size - 1).execute()
        page = result.data or []
        rows.extend(page)
        if len(page) < page_size:
            return rows
        offset += page_size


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
    # Missing sale costs must be visible: otherwise gross/operating profit can be overstated.
    unpriced_sale_movement_count = sum(
        1 for row in movements if row.get("unit_cost") is None or row.get("unit_cost") == ""
    )
    gross_profit = revenue - cogs
    operating_profit = gross_profit - operating_expenses

    vat_estimate = Decimal("0")
    tax_estimate = Decimal("0")
    tax_regime = settings.get("tax_regime", "not_configured")
    configured = TAX_CALCULATIONS_ENABLED and tax_regime in {"general", "single_tax"}

    if configured and settings.get("vat_registered"):
        rate = _decimal(settings.get("vat_rate")) / Decimal("100")
        if rate:
            vat_estimate = (
                revenue * rate / (Decimal("1") + rate)
                if settings.get("vat_prices_include_tax", True)
                else revenue * rate
            )

    if configured and tax_regime == "single_tax":
        tax_estimate = revenue * _decimal(settings.get("single_tax_rate")) / Decimal("100")
    elif configured and tax_regime == "general":
        tax_estimate = max(operating_profit, Decimal("0")) * _decimal(
            settings.get("income_tax_rate")
        ) / Decimal("100")

    return {
        "revenue": revenue,
        "expense_total": expense_total,
        "inventory_purchases": inventory_purchases,
        "operating_expenses": operating_expenses,
        "cogs": cogs,
        "unpriced_sale_movement_count": unpriced_sale_movement_count,
        "gross_profit": gross_profit,
        "operating_profit": operating_profit,
        "vat_estimate": vat_estimate,
        "tax_estimate": tax_estimate,
        "tax_configured": configured,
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


    @router.get("/expenses")
    def list_expenses(user=Depends(allowed)):
        query = db.table("crm_expenses").select("*").order("expense_date", desc=True)
        return _fetch_all(query)

    @router.post("/expenses")
    def create_expense(body: ExpenseIn, user=Depends(allowed)):
        payload = body.model_dump(mode="json")
        payload.update({"created_by": user["user_id"], "status": "draft"})
        try:
            result = db.rpc("crm_create_accounting_expense", {
                "p_expense_date": payload["expense_date"],
                "p_category": payload["category"],
                "p_description": payload["description"],
                "p_amount": str(body.amount),
                "p_vendor": payload.get("vendor"),
                "p_payment_method": payload["payment_method"],
                "p_document_reference": payload.get("document_reference"),
                "p_notes": payload.get("notes"),
                "p_created_by": user["user_id"],
            }).execute()
            if not result.data:
                raise RuntimeError("RPC returned no expense")
            return result.data
        except Exception as exc:
            raise HTTPException(500, "Не вдалося атомарно зберегти витрату та запис аудиту.") from exc

    @router.post("/expenses/{expense_id}/confirm")
    def confirm_expense(expense_id: str, user=Depends(require_roles("owner", "admin"))):
        try:
            result = db.rpc("crm_confirm_accounting_expense", {
                "p_expense_id": expense_id,
                "p_confirmed_by": user["user_id"],
            }).execute()
            if not result.data:
                raise HTTPException(409, "Витрату не знайдено або її вже опрацьовано.")
            return result.data
        except HTTPException:
            raise
        except Exception as exc:
            message = str(exc).lower()
            if "не знайдено" in message or "already processed" in message or "draft" in message:
                raise HTTPException(409, "Витрату не знайдено або її вже опрацьовано.") from exc
            raise HTTPException(500, "Не вдалося атомарно підтвердити витрату та записати аудит.") from exc

    @router.get("/dashboard")
    def dashboard(period: Literal["day", "month", "quarter", "year", "all"] = Query(default="month"), user=Depends(allowed)):
        today = datetime.now(KYIV_TZ).date()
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
            start_utc = datetime.combine(start_date, datetime.min.time(), tzinfo=KYIV_TZ).astimezone(timezone.utc).isoformat()
            end_utc = datetime.combine(end_date, datetime.min.time(), tzinfo=KYIV_TZ).astimezone(timezone.utc).isoformat()
            payments_query = payments_query.gte("paid_at", start_utc).lt("paid_at", end_utc)
            expenses_query = expenses_query.gte("expense_date", start_date.isoformat()).lt("expense_date", end_date.isoformat())
            movements_query = movements_query.gte("created_at", start_utc).lt("created_at", end_utc)
        payments = _fetch_all(payments_query)
        expenses = _fetch_all(expenses_query)
        movements = _fetch_all(movements_query)
        totals = calculate_financial_totals(payments, expenses, movements, settings)
        money = lambda n: str(n.quantize(Decimal("0.01")))
        return {
            "currency": "UAH", "period": period, "period_start": start_date.isoformat() if start_date else None, "period_end_exclusive": end_date.isoformat() if end_date else None, "tax_regime": settings.get("tax_regime", "not_configured"),
            "tax_configured": totals["tax_configured"], "paid_revenue": money(totals["revenue"]),
            "cost_of_goods_sold_estimate": money(totals["cogs"]), "gross_profit_estimate": money(totals["gross_profit"]),
            "unpriced_sale_movement_count": totals["unpriced_sale_movement_count"],
            "confirmed_expenses": money(totals["expense_total"]), "inventory_purchases": money(totals["inventory_purchases"]),
            "operating_expenses": money(totals["operating_expenses"]), "operating_profit_estimate": money(totals["operating_profit"]),
            "vat_estimate": money(totals["vat_estimate"]), "income_or_single_tax_estimate": money(totals["tax_estimate"]),
            "tax_reserve_estimate": money(totals["vat_estimate"] + totals["tax_estimate"]),
            "cash_after_confirmed_expenses_estimate": money(totals["revenue"] - totals["expense_total"]),
            "paid_payment_count": len(payments), "confirmed_expense_count": len(expenses),
            "note": "Оціночна управлінська аналітика, не податкова декларація. Закупівлі товару показані окремо, щоб не дублювати собівартість проданих товарів. Перевірте налаштування з бухгалтером."
        }

    return router
