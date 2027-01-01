import ast
import logging
import pathlib
import types
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class FakeQuery:
    def __init__(self, result):
        self.result = result
        self.limit_value = None

    def limit(self, value):
        self.limit_value = value
        return self

    def execute(self):
        return self.result


class FakeAdmin:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []
        self.deleted_users = []

    def list_users(self, page, per_page):
        self.calls.append((page, per_page))
        return types.SimpleNamespace(users=self.pages.get(page, []))

    def delete_user(self, user_id):
        self.deleted_users.append(user_id)


class FakeRegistrationQuery:
    def __init__(self, result):
        self.result = result

    def select(self, _columns):
        return self

    def eq(self, _field, _value):
        return self

    def limit(self, _value):
        return self

    def execute(self):
        return self.result


class FakeDB:
    def __init__(self, pages, registration_result=None):
        self.auth = types.SimpleNamespace(admin=FakeAdmin(pages))
        self.registration_result = registration_result

    def table(self, name):
        if name != "crm_customer_registrations":
            raise AssertionError(f"Unexpected table: {name}")
        return FakeRegistrationQuery(self.registration_result)


def load_helpers(db=None):
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    wanted = {
        "optional_row",
        "is_duplicate_auth_email_error",
        "find_customer_auth_user_by_email",
        "cleanup_unlinked_auth_user",
    }
    helpers = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    if {node.name for node in helpers} != wanted:
        raise AssertionError("Expected customer registration helpers were not found")
    namespace = {"DB": db, "logging": logging}
    module = ast.Module(body=helpers, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), "main.py", "exec"), namespace)
    return namespace


class CustomerRegistrationEdgeCaseTests(unittest.TestCase):
    def test_duplicate_email_error_uses_http_response_code_when_text_is_generic(self):
        class Response:
            status_code = 422
            text = '{"code":"email_exists","msg":"A user with this email address has already been registered"}'

            def json(self):
                return {"code": "email_exists", "msg": "A user with this email address has already been registered"}

        class HttpError(Exception):
            response = Response()

        error = HttpError("Client error '422 Unprocessable Entity'")
        self.assertTrue(load_helpers()["is_duplicate_auth_email_error"](error))

    def test_duplicate_email_detection_rejects_other_422_responses(self):
        class Response:
            status_code = 422
            text = '{"code":"weak_password","msg":"Password is too weak"}'

            def json(self):
                return {"code": "weak_password", "msg": "Password is too weak"}

        class HttpError(Exception):
            response = Response()

        self.assertFalse(load_helpers()["is_duplicate_auth_email_error"](HttpError("422")))

    def test_duplicate_email_detection_rejects_server_errors(self):
        class Response:
            status_code = 500
            text = '{"code":"email_exists","msg":"User already registered"}'

            def json(self):
                return {"code": "email_exists", "msg": "User already registered"}

        class HttpError(Exception):
            response = Response()

        self.assertFalse(load_helpers()["is_duplicate_auth_email_error"](HttpError("server error")))

    def test_optional_row_handles_missing_response(self):
        self.assertIsNone(load_helpers()["optional_row"](FakeQuery(None)))

    def test_optional_row_returns_first_row(self):
        expected = {"id": "customer-1"}
        query = FakeQuery(types.SimpleNamespace(data=[expected, {"id": "customer-2"}]))
        self.assertEqual(load_helpers()["optional_row"](query), expected)
        self.assertEqual(query.limit_value, 1)

    def test_auth_user_lookup_searches_later_supported_pages(self):
        target = types.SimpleNamespace(id="auth-user-123", email="customer-test@accounts.maximum-plus.invalid")
        first_page = [
            types.SimpleNamespace(id=f"user-{index}", email=f"user-{index}@example.invalid")
            for index in range(1000)
        ]
        db = FakeDB({1: first_page, 2: [target]})
        found = load_helpers(db)["find_customer_auth_user_by_email"](
            "customer-test@accounts.maximum-plus.invalid"
        )
        self.assertIs(found, target)
        self.assertEqual(db.auth.admin.calls, [(1, 1000), (2, 1000)])

    def test_auth_user_lookup_stops_after_short_page(self):
        db = FakeDB({1: []})
        found = load_helpers(db)["find_customer_auth_user_by_email"]("missing@accounts.maximum-plus.invalid")
        self.assertIsNone(found)
        self.assertEqual(db.auth.admin.calls, [(1, 1000)])

    def test_cleanup_keeps_auth_user_when_registration_references_it(self):
        db = FakeDB({}, types.SimpleNamespace(data=[{"id": "registration-1"}]))
        load_helpers(db)["cleanup_unlinked_auth_user"]("auth-user-123")
        self.assertEqual(db.auth.admin.deleted_users, [])

    def test_cleanup_deletes_auth_user_only_after_confirming_no_registration(self):
        db = FakeDB({}, types.SimpleNamespace(data=[]))
        load_helpers(db)["cleanup_unlinked_auth_user"]("auth-user-456")
        self.assertEqual(db.auth.admin.deleted_users, ["auth-user-456"])

    def test_cleanup_preserves_auth_user_when_database_cannot_confirm_linkage(self):
        db = FakeDB({}, None)
        load_helpers(db)["cleanup_unlinked_auth_user"]("auth-user-789")
        self.assertEqual(db.auth.admin.deleted_users, [])


    def test_public_registration_creates_pending_request_without_customer_card(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        route = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "create_customer_registration"
        )
        strings = [node.value for node in ast.walk(route) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        self.assertIn("email_confirm", strings)
        self.assertIn("approval_status", strings)
        self.assertNotIn("crm_customers", strings)
        self.assertIn("pending", strings)
        self.assertNotIn("approved", [value for value in strings if value == "approval_status"])
        self.assertIn("reviewed_by", strings)
        self.assertTrue(any(isinstance(node, ast.Constant) and node.value is True for node in ast.walk(route)))
        self.assertTrue(any(isinstance(node, ast.Constant) and node.value is None for node in ast.walk(route)))
        self.assertTrue(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "consume_customer_registration_rate_limit" for node in ast.walk(route)))
        self.assertTrue(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "cleanup_unlinked_auth_user" for node in ast.walk(route)))

    def test_customer_profile_and_orders_still_require_approved_registration(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
        }
        for name in ("customer_account_profile", "customer_account_orders"):
            strings = [node.value for node in ast.walk(functions[name]) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
            self.assertIn("status", strings)
            self.assertIn("approved", strings)


if __name__ == "__main__":
    unittest.main()
