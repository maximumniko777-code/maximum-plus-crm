"""Static route-authentication contracts; no production credentials or database needed."""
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
    ("main.py", "/api/public/products"),
    ("main.py", "/api/public/leads"),
}
SECRET_AUTH_ROUTES = {
    ("main.py", "/api/public/telegram-order"),
    ("main.py", "/api/internal/telegram-state"),
    ("main.py", "/api/internal/telegram-state/{state_key}"),
}
OAUTH_STATE_ROUTES = {("main.py", "/auth/google/callback")}
TOKEN_AUTH_ROUTES = {("main.py", "/api/customer-account/password-reset/complete")}
AUTH_HELPERS = {
    "current_user",
    "current_receipt_user",
    "current_delivery_note_user",
    "customer_auth_user",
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


def has_call(function, name):
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == name
        for node in ast.walk(function)
    )


class RouteAuthenticationContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.routes = {}
        for relative in ROUTE_FILES:
            tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"), filename=relative)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in node.decorator_list:
                    path = route_path(decorator)
                    if path is not None:
                        cls.routes[(relative, path)] = node

    def test_every_route_is_authenticated_or_explicitly_classified(self):
        classified = PUBLIC_ROUTES | SECRET_AUTH_ROUTES | OAUTH_STATE_ROUTES | TOKEN_AUTH_ROUTES
        for key, function in self.routes.items():
            if key in PUBLIC_ROUTES:
                continue
            if key in SECRET_AUTH_ROUTES:
                self.assertTrue(
                    has_call(function, "_authorize_telegram_state")
                    or ("secrets.compare_digest" in ast.unparse(function)),
                    f"{key} must enforce a shared secret",
                )
                continue
            if key in OAUTH_STATE_ROUTES:
                source = ast.unparse(function)
                self.assertIn("state_hash", source)
                self.assertIn("expires_at", source)
                continue
            if key in TOKEN_AUTH_ROUTES:
                source = ast.unparse(function)
                self.assertIn("token", source)
                self.assertIn("hashlib.sha256", source)
                continue
            self.assertTrue(
                has_auth_dependency(function),
                f"{key} has no recognized auth dependency",
            )

        discovered_classified = {key for key in self.routes if key in classified}
        self.assertEqual(discovered_classified, classified)

    def test_public_customer_registration_uses_ip_and_phone_rate_limits(self):
        function = self.routes[("main.py", "/api/public/customer-registration")]
        self.assertTrue(has_call(function, "get_direct_client_ip"))
        self.assertTrue(has_call(function, "consume_customer_registration_rate_limit"))

    def test_telegram_webhook_uses_constant_time_secret_comparison(self):
        function = self.routes[("main.py", "/api/public/telegram-order")]
        source = ast.unparse(function)
        self.assertIn("secrets.compare_digest", source)
        self.assertIn("CRM_WEBHOOK_SECRET", source)

    def test_telegram_state_routes_use_dedicated_secret(self):
        for key in SECRET_AUTH_ROUTES - {("main.py", "/api/public/telegram-order")}:
            function = self.routes[key]
            self.assertTrue(has_call(function, "_authorize_telegram_state"))

    def test_gmail_oauth_callback_hashes_and_expires_one_time_state(self):
        function = self.routes[("main.py", "/auth/google/callback")]
        source = ast.unparse(function)
        self.assertIn("hashlib.sha256", source)
        self.assertIn("state_hash", source)
        self.assertIn("expires_at", source)


if __name__ == "__main__":
    unittest.main()
