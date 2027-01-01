import ast
import pathlib
import types
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MUTATING_ENDPOINTS = {
    "receipts.py": {
        "upload_receipt",
        "update_receipt",
        "add_receipt_item",
        "update_receipt_item",
        "delete_receipt_item",
    },
    "delivery_notes.py": {
        "upload_delivery_note",
        "update_delivery_note",
        "add_delivery_note_item",
        "update_delivery_note_item",
        "delete_delivery_note_item",
    },
}


class InvoiceRolePermissionTests(unittest.TestCase):
    def test_every_invoice_mutation_endpoint_checks_editor_role(self):
        for filename, expected_functions in MUTATING_ENDPOINTS.items():
            with self.subTest(module=filename):
                tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
                functions = {
                    node.name: node
                    for node in ast.walk(tree)
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                }
                for name in expected_functions:
                    with self.subTest(endpoint=name):
                        self.assertIn(name, functions)
                        calls = {
                            node.func.id
                            for node in ast.walk(functions[name])
                            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        }
                        self.assertIn("require_invoice_editor", calls)

    def test_receipts_remain_finance_only_while_masters_can_read_own_delivery_notes(self):
        receipts = ast.parse((ROOT / "receipts.py").read_text(encoding="utf-8"))
        delivery = ast.parse((ROOT / "delivery_notes.py").read_text(encoding="utf-8"))

        def allowed_roles(tree):
            assignments = [
                node.value for node in ast.walk(tree)
                if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "allowed_roles" for target in node.targets)
            ]
            self.assertEqual(len(assignments), 1)
            return {element.value for element in assignments[0].elts if isinstance(element, ast.Constant)}

        self.assertEqual(allowed_roles(receipts), {"owner", "manager"})
        self.assertEqual(allowed_roles(delivery), {"owner", "manager", "master"})

        delivery_source = (ROOT / "delivery_notes.py").read_text(encoding="utf-8")
        self.assertIn('query = query.eq("created_by", user["user_id"])', delivery_source)
        self.assertIn('user.get("role") == "master" and row.get("created_by") != user.get("user_id")', delivery_source)

    def test_optional_row_handles_missing_and_present_supabase_responses(self):
        class Query:
            def __init__(self, response):
                self.response = response

            def limit(self, value):
                self.asserted_limit = value
                return self

            def execute(self):
                return self.response

        for filename in ("receipts.py", "delivery_notes.py"):
            with self.subTest(module=filename):
                tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
                helper = next(
                    node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "_optional_row"
                )
                namespace = {}
                module = ast.Module(body=[helper], type_ignores=[])
                exec(compile(ast.fix_missing_locations(module), filename, "exec"), namespace)
                optional_row = namespace["_optional_row"]
                self.assertIsNone(optional_row(Query(None)))
                expected = {"id": "row-1"}
                self.assertEqual(optional_row(Query(types.SimpleNamespace(data=[expected]))), expected)

    def test_editor_guard_allows_only_owner_and_manager(self):
        for filename in MUTATING_ENDPOINTS:
            with self.subTest(module=filename):
                tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
                guards = [
                    node for node in ast.walk(tree)
                    if isinstance(node, ast.FunctionDef) and node.name == "require_invoice_editor"
                ]
                self.assertEqual(len(guards), 1)
                source = ast.unparse(guards[0])
                self.assertIn("user.get('role') not in {'owner', 'manager'}", source)
                self.assertIn("HTTPException(403", source)


if __name__ == "__main__":
    unittest.main()
