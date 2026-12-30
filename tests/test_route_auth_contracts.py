"""Static security contract tests for FastAPI route authentication.

These tests are intentionally dependency-light and run without production secrets or a database.
They are guardrails, not a substitute for integration tests or tenant-isolation tests.
"""
import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ROUTE_FILES = ("main.py", "receipts.py", "delivery_notes.py", "supplier_imports.py")
PUBLIC_ROUTES = {
    ("main.py", "/health"),
    ("main.py", "/api/config"),
    ("main.py", "/"),
    ("main.py", "/api/public/customer-registration"),
    ("main.py", "/api/public/telegram-order"),
    ("main.py", "/auth/google/callback"),
}
AUTH_HELPERS = {
    "current_user",
    "current_receipt_user",
    "current_delivery_note_user",
    "require_roles",
}


def route_path(decorator):
    if not isinstance(decorator, ast.Call):
        return None
    func = decorator.func
    if not isinstance(func, ast.Attribute) or func.attr not in {
        "get", "post", "put", "patch", "delete", "api_route"
    }:
        return None
    if not decorator.args or not isinstance(decorator.args[0], ast.Constant):
        return None
    return decorator.args[0].value


def has_auth_dependency(function):
    for node in ast.walk(function):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id != "Depends" or not node.args:
            continue
        dependency = node.args[0]
        if isinstance(dependency, ast.Name) and dependency.id in AUTH_HELPERS:
            return True
        if isinstance(dependency, ast.Call) and isinstance(dependency.func, ast.Name):
            if dependency.func.id == "require_roles":
                return True
    return False


class RouteAuthenticationContracts(unittest.TestCase):
    def test_every_api_route_is_authenticated_or_explicitly_public(self):
        discovered_public = set()
        for relative in ROUTE_FILES:
            path = ROOT / relative
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in node.decorator_list:
                    route = route_path(decorator)
                    if route is None:
                        continue
                    if (relative, route) in PUBLIC_ROUTES:
                        discovered_public.add((relative, route))
                        continue
                    self.assertTrue(
                        has_auth_dependency(node),
                        f"{relative}:{node.lineno} route {route} has no recognized auth dependency",
                    )
        self.assertEqual(
            discovered_public,
            PUBLIC_ROUTES,
            "Public route allow-list changed: review each new or removed public endpoint explicitly.",
        )

    def test_telegram_webhook_uses_constant_time_secret_comparison(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("secrets.compare_digest", source)
        self.assertIn("x_crm_webhook_secret", source)
        self.assertIn("CRM_WEBHOOK_SECRET", source)

    def test_gmail_oauth_callback_hashes_and_expires_one_time_state(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('hashlib.sha256(state.encode("utf-8")).hexdigest()', source)
        self.assertIn('DB.table("crm_gmail_oauth_states").delete()', source)
        self.assertIn('if expiry <= datetime.now(timezone.utc):', source)


if __name__ == "__main__":
    unittest.main()
