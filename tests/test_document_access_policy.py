import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_tree(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


def find_function(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"Function {name!r} not found")


class DocumentAccessPolicyTests(unittest.TestCase):
    def test_supplier_receipts_are_owner_manager_only(self):
        tree = load_tree("receipts.py")
        router = find_function(tree, "build_receipts_router")
        role_sets = [
            node.value for node in ast.walk(router)
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "allowed_roles" for target in node.targets)
        ]
        self.assertTrue(role_sets, "Receipt role allow-list is missing")
        self.assertTrue(any(
            isinstance(value, ast.Set)
            and {elt.value for elt in value.elts if isinstance(elt, ast.Constant)} == {"owner", "manager"}
            for value in role_sets
        ), "Masters must not have access to supplier receipt documents")

    def test_masters_only_list_their_own_delivery_notes(self):
        tree = load_tree("delivery_notes.py")
        listing = find_function(tree, "list_delivery_notes")
        source = ast.get_source_segment((ROOT / "delivery_notes.py").read_text(encoding="utf-8"), listing)
        self.assertIn('user.get("role") == "master"', source)
        self.assertIn('query.eq("created_by", user["user_id"])', source)

    def test_masters_cannot_open_another_workers_delivery_note(self):
        tree = load_tree("delivery_notes.py")
        getter = find_function(tree, "get_delivery_note")
        self.assertIn("user", [arg.arg for arg in getter.args.args])
        source = ast.get_source_segment((ROOT / "delivery_notes.py").read_text(encoding="utf-8"), getter)
        self.assertIn('row.get("created_by") != user.get("user_id")', source)
        self.assertIn('user.get("role") == "master"', source)

    def test_delivery_note_edits_use_scoped_owner_check(self):
        source = (ROOT / "delivery_notes.py").read_text(encoding="utf-8")
        self.assertIn('editable_delivery_note(delivery_note_id, user)', source)
        self.assertIn('editable_delivery_note(item["delivery_note_id"], user)', source)
        self.assertIn('get_delivery_note(delivery_note_id, user)', source)


if __name__ == "__main__":
    unittest.main()
