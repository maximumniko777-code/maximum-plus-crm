import ast
import pathlib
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

    def test_master_retains_read_access_to_invoice_documents(self):
        for filename in MUTATING_ENDPOINTS:
            with self.subTest(module=filename):
                tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
                role_sets = [
                    node.value
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == "allowed_roles" for target in node.targets)
                ]
                self.assertEqual(len(role_sets), 1)
                roles = {element.value for element in role_sets[0].elts if isinstance(element, ast.Constant)}
                self.assertEqual(roles, {"owner", "manager", "master"})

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
