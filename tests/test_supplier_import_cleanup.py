import ast
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class SupplierImportCleanupTests(unittest.TestCase):
    def test_cleanup_removes_partial_database_batch_and_uploaded_objects(self):
        source = (ROOT / "supplier_imports.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = {
            node.name: node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
        }
        self.assertIn("cleanup_partial_import", functions)
        cleanup = ast.unparse(functions["cleanup_partial_import"])
        self.assertIn("db.table('crm_supplier_imports').delete()", cleanup)
        self.assertIn('db.storage.from_(bucket).remove([price_path])', cleanup)
        self.assertIn('db.storage.from_(images_bucket).remove(uploaded_paths)', cleanup)
        self.assertIn('logger.exception', cleanup)
        self.assertIn('return cleanup_failures', cleanup)

    def test_both_upload_failure_paths_invoke_cleanup(self):
        source = (ROOT / "supplier_imports.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        upload = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "upload_import"
        )
        handlers = [node for node in ast.walk(upload) if isinstance(node, ast.ExceptHandler)]
        cleanup_handlers = [
            handler for handler in handlers
            if any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "cleanup_partial_import"
                for node in ast.walk(handler)
            )
        ]
        self.assertGreaterEqual(len(cleanup_handlers), 2)

    def test_supplier_import_items_cascade_when_batch_is_deleted(self):
        migration = ROOT / "supabase/migrations/20261228125000_add_supplier_imports.sql"
        source = migration.read_text(encoding="utf-8")
        self.assertIn("references public.crm_supplier_imports(id) on delete cascade", source.lower())


if __name__ == "__main__":
    unittest.main()
