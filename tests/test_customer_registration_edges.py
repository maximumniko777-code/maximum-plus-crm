import ast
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

    def list_users(self, page, per_page):
        self.calls.append((page, per_page))
        return types.SimpleNamespace(users=self.pages.get(page, []))


class FakeDB:
    def __init__(self, pages):
        self.auth = types.SimpleNamespace(admin=FakeAdmin(pages))


def load_helpers(db=None):
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    wanted = {"optional_row", "find_customer_auth_user_by_email"}
    helpers = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    if {node.name for node in helpers} != wanted:
        raise AssertionError("Expected customer registration helpers were not found")
    namespace = {"DB": db}
    module = ast.Module(body=helpers, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), "main.py", "exec"), namespace)
    return namespace


class CustomerRegistrationEdgeCaseTests(unittest.TestCase):
    def test_optional_row_handles_empty_supabase_response(self):
        helpers = load_helpers()
        self.assertIsNone(helpers["optional_row"](FakeQuery(None)))

    def test_optional_row_returns_first_row_from_list_response(self):
        helpers = load_helpers()
        expected = {"id": "customer-1"}
        query = FakeQuery(types.SimpleNamespace(data=[expected, {"id": "customer-2"}]))
        self.assertEqual(helpers["optional_row"](query), expected)
        self.assertEqual(query.limit_value, 1)

    def test_auth_user_lookup_uses_supported_page_size_and_searches_later_pages(self):
        target = types.SimpleNamespace(
            id="auth-user-123",
            email="customer-test@accounts.maximum-plus.invalid",
        )
        first_page = [
            types.SimpleNamespace(id=f"user-{index}", email=f"user-{index}@example.invalid")
            for index in range(1000)
        ]
        db = FakeDB({1: first_page, 2: [target]})
        helpers = load_helpers(db)

        found = helpers["find_customer_auth_user_by_email"](
            "customer-test@accounts.maximum-plus.invalid"
        )

        self.assertIs(found, target)
        self.assertEqual(db.auth.admin.calls, [(1, 1000), (2, 1000)])

    def test_auth_user_lookup_stops_after_short_empty_page(self):
        db = FakeDB({1: []})
        helpers = load_helpers(db)

        found = helpers["find_customer_auth_user_by_email"](
            "missing@accounts.maximum-plus.invalid"
        )

        self.assertIsNone(found)
        self.assertEqual(db.auth.admin.calls, [(1, 1000)])


if __name__ == "__main__":
    unittest.main()
