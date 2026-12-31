import unittest
from decimal import Decimal

from accounting import calculate_financial_totals, _fetch_all


class AccountingTotalsTests(unittest.TestCase):
    def test_inventory_purchases_are_separated_from_operating_expenses(self):
        totals = calculate_financial_totals(
            payments=[{"amount": "1000.00"}],
            expenses=[
                {"amount": "300.00", "category": "закупівля товару"},
                {"amount": "100.00", "category": "доставка"},
                {"amount": "50.00", "category": "реклама"},
            ],
            movements=[{"quantity_delta": -2, "unit_cost": "200.00"}],
            settings={"tax_regime": "not_configured"},
        )
        self.assertEqual(totals["expense_total"], Decimal("450.00"))
        self.assertEqual(totals["inventory_purchases"], Decimal("300.00"))
        self.assertEqual(totals["operating_expenses"], Decimal("150.00"))
        self.assertEqual(totals["cogs"], Decimal("400.00"))
        self.assertEqual(totals["gross_profit"], Decimal("600.00"))
        self.assertEqual(totals["operating_profit"], Decimal("450.00"))

    def test_fetch_all_reads_multiple_pages_without_truncation(self):
        class Result:
            def __init__(self, data):
                self.data = data

        class Query:
            def __init__(self, rows):
                self.rows = rows
                self.start = 0
                self.end = 0

            def range(self, start, end):
                self.start, self.end = start, end
                return self

            def execute(self):
                return Result(self.rows[self.start:self.end + 1])

        rows = [{"id": index} for index in range(2501)]
        fetched = _fetch_all(Query(rows), page_size=1000)
        self.assertEqual(len(fetched), 2501)
        self.assertEqual(fetched[0]["id"], 0)
        self.assertEqual(fetched[-1]["id"], 2500)

    def test_unregistered_business_has_no_automatic_tax_estimate(self):
        totals = calculate_financial_totals(
            payments=[{"amount": "1200"}],
            expenses=[],
            movements=[],
            settings={
                "tax_regime": "not_configured",
                "vat_registered": True,
                "vat_rate": "20",
                "single_tax_rate": "5",
            },
        )
        self.assertFalse(totals["tax_configured"])
        self.assertEqual(totals["vat_estimate"], Decimal("0"))
        self.assertEqual(totals["tax_estimate"], Decimal("0"))

    def test_tax_calculations_remain_disabled_until_owner_approval(self):
        totals = calculate_financial_totals(
            payments=[{"amount": "1200"}],
            expenses=[],
            movements=[],
            settings={
                "tax_regime": "single_tax",
                "vat_registered": True,
                "vat_rate": "20",
                "vat_prices_include_tax": True,
                "single_tax_rate": "5",
            },
        )
        self.assertFalse(totals["tax_configured"])
        self.assertEqual(totals["vat_estimate"], Decimal("0"))
        self.assertEqual(totals["tax_estimate"], Decimal("0"))

    def test_general_tax_is_not_estimated_on_a_loss(self):
        totals = calculate_financial_totals(
            payments=[{"amount": "100"}],
            expenses=[{"amount": "250", "category": "оренда"}],
            movements=[],
            settings={"tax_regime": "general", "income_tax_rate": "18"},
        )
        self.assertEqual(totals["operating_profit"], Decimal("-150"))
        self.assertEqual(totals["tax_estimate"], Decimal("0"))

    def test_accounting_permissions_are_scoped_and_tax_settings_are_read_only(self):
        from accounting import build_accounting_router

        required_roles = []

        def require_roles(*roles):
            required_roles.append(tuple(roles))
            return lambda: {"user_id": "test-user", "role": roles[0]}

        router = build_accounting_router(db=None, require_roles=require_roles)
        route_methods = {
            (route.path, method)
            for route in router.routes
            for method in (route.methods or set())
        }

        self.assertIn(("/api/accounting/settings", "GET"), route_methods)
        self.assertNotIn(("/api/accounting/settings", "PUT"), route_methods)
        self.assertIn(("/api/accounting/expenses", "POST"), route_methods)
        self.assertIn(("/api/accounting/expenses/{expense_id}/confirm", "POST"), route_methods)
        self.assertIn(("owner", "admin", "accountant"), required_roles)
        self.assertIn(("owner", "admin"), required_roles)


    def test_sale_movements_without_unit_cost_are_counted_as_incomplete_cogs(self):
        totals = calculate_financial_totals(
            payments=[{"amount": "1000.00"}],
            expenses=[],
            movements=[
                {"quantity_delta": -2, "unit_cost": "200.00"},
                {"quantity_delta": -1, "unit_cost": None},
                {"quantity_delta": -3, "unit_cost": "0"},
                {"quantity_delta": -1, "unit_cost": ""},
            ],
            settings={"tax_regime": "not_configured"},
        )
        self.assertEqual(totals["cogs"], Decimal("400.00"))
        self.assertEqual(totals["unpriced_sale_movement_count"], 3)
        # The dashboard must surface the missing cost count rather than silently
        # presenting the partial COGS as a complete figure.

if __name__ == "__main__":
    unittest.main()
