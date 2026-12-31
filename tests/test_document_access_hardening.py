import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

class DocumentAccessHardeningTests(unittest.TestCase):
    def source(self, name):
        return (ROOT / name).read_text(encoding="utf-8")

    def test_receipts_exclude_masters(self):
        self.assertIn('allowed_roles = {"owner", "manager"}', self.source("receipts.py"))

    def test_master_delivery_note_reads_are_creator_scoped(self):
        source = self.source("delivery_notes.py")
        self.assertIn('query = query.eq("created_by", user["user_id"])', source)
        self.assertIn('row.get("created_by") != user.get("user_id")', source)
        self.assertIn('accessible_delivery_note(delivery_note_id, user)', source)
        file_handler = source.split('def delivery_note_file(', 1)[1].split('@router.patch("/api/delivery-notes/{delivery_note_id}")', 1)[0]
        self.assertIn('accessible_delivery_note(delivery_note_id, user)', file_handler)

    def test_delivery_note_mutations_are_manager_only(self):
        source = self.source("delivery_notes.py")
        self.assertIn('def require_document_manager(user):', source)
        self.assertIn('if user.get("role") not in {"owner", "manager"}:', source)
        self.assertIn('require_document_manager(user)', source)
        self.assertIn('editable_delivery_note(delivery_note_id, user)', source)
        self.assertIn('editable_delivery_note(item["delivery_note_id"], user)', source)

    def test_python_modules_parse(self):
        for name in ("receipts.py", "delivery_notes.py"):
            ast.parse(self.source(name), filename=name)

if __name__ == "__main__":
    unittest.main()
