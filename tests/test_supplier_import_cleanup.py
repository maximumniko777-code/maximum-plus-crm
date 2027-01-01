import ast
import logging
import pathlib
import types
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_cleanup_helper():
    source = (ROOT / "supplier_imports.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    helper = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "cleanup_partial_import"
    )
    isolated_module = ast.Module(
        body=[
            ast.Import(names=[ast.alias(name="logging")]),
            ast.Assign(
                targets=[ast.Name(id="logger", ctx=ast.Store())],
                value=ast.Call(
                    func=ast.Attribute(
                        value=ast.Name(id="logging", ctx=ast.Load()),
                        attr="getLogger",
                        ctx=ast.Load(),
                    ),
                    args=[ast.Constant(value="supplier_imports")],
                    keywords=[],
                ),
            ),
            helper,
        ],
        type_ignores=[],
    )
    namespace = {"__name__": "supplier_imports"}
    exec(compile(ast.fix_missing_locations(isolated_module), "supplier_imports.py", "exec"), namespace)
    return namespace["cleanup_partial_import"]


class FakeQuery:
    def __init__(self, db):
        self.db = db

    def delete(self):
        return self

    def eq(self, field, value):
        self.db.deleted_batch = (field, value)
        return self

    def execute(self):
        if self.db.fail_database:
            raise RuntimeError("database delete failed")
        self.db.database_delete_called = True
        return type("Result", (), {"data": []})()


class FakeTable:
    def __init__(self, db):
        self.db = db

    def delete(self):
        return FakeQuery(self.db)


class FakeStorageBucket:
    def __init__(self, db, bucket):
        self.db = db
        self.bucket = bucket

    def remove(self, paths):
        self.db.removed_objects.append((self.bucket, list(paths)))
        if self.bucket in self.db.fail_storage_buckets:
            raise RuntimeError(f"storage delete failed: {self.bucket}")
        return []


class FakeStorage:
    def __init__(self, db):
        self.db = db

    def from_(self, bucket):
        return FakeStorageBucket(self.db, bucket)


class FakeDB:
    def __init__(self, fail_database=False, fail_storage_buckets=()):
        self.fail_database = fail_database
        self.fail_storage_buckets = set(fail_storage_buckets)
        self.database_delete_called = False
        self.deleted_batch = None
        self.removed_objects = []
        self.storage = FakeStorage(self)

    def table(self, name):
        if name != "crm_supplier_imports":
            raise AssertionError(f"Unexpected table: {name}")
        return FakeTable(self)


class SupplierImportCleanupTests(unittest.TestCase):
    def test_cleanup_removes_batch_price_file_and_images(self):
        cleanup = load_cleanup_helper()
        db = FakeDB()
        failures = cleanup(
            db, "crm-supplier-imports", "crm-product-images",
            "batch-123", "batch-123/price.xlsx", ["batch-123/images/a.jpg"],
        )

        self.assertEqual(failures, [])
        self.assertTrue(db.database_delete_called)
        self.assertEqual(db.deleted_batch, ("id", "batch-123"))
        self.assertEqual(db.removed_objects, [
            ("crm-supplier-imports", ["batch-123/price.xlsx"]),
            ("crm-product-images", ["batch-123/images/a.jpg"]),
        ])

    def test_cleanup_attempts_all_resources_even_when_deletions_fail(self):
        cleanup = load_cleanup_helper()
        db = FakeDB(
            fail_database=True,
            fail_storage_buckets={"crm-supplier-imports", "crm-product-images"},
        )
        with self.assertLogs("supplier_imports", level="ERROR") as captured:
            failures = cleanup(
                db, "crm-supplier-imports", "crm-product-images",
                "batch-456", "batch-456/price.xlsx", ["batch-456/images/b.jpg"],
            )

        self.assertEqual(failures, ["database_batch", "price_file", "product_images"])
        self.assertEqual(len(db.removed_objects), 2)
        self.assertEqual(len(captured.records), 3)

    def test_cleanup_skips_image_storage_when_no_images_were_uploaded(self):
        cleanup = load_cleanup_helper()
        db = FakeDB()
        failures = cleanup(
            db, "crm-supplier-imports", "crm-product-images",
            "batch-789", "batch-789/price.csv", [],
        )

        self.assertEqual(failures, [])
        self.assertEqual(db.removed_objects, [
            ("crm-supplier-imports", ["batch-789/price.csv"]),
        ])

    def test_optional_row_handles_missing_and_present_supabase_responses(self):
        source = (ROOT / "supplier_imports.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        helper = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_optional_row"
        )
        namespace = {}
        module = ast.Module(body=[helper], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "supplier_imports.py", "exec"), namespace)
        optional_row = namespace["_optional_row"]

        class Query:
            def __init__(self, response):
                self.response = response

            def limit(self, value):
                self.limit_value = value
                return self

            def execute(self):
                return self.response

        self.assertIsNone(optional_row(Query(None)))
        expected = {"id": "batch-123"}
        self.assertEqual(optional_row(Query(types.SimpleNamespace(data=[expected]))), expected)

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

    def test_image_path_is_tracked_before_upload_for_partial_failure(self):
        source = (ROOT / "supplier_imports.py").read_text(encoding="utf-8")
        tracked = source.index("uploaded_paths.append(object_path)")
        uploaded = source.index("db.storage.from_(images_bucket).upload(object_path")
        self.assertLess(tracked, uploaded)

    def test_supplier_import_items_cascade_when_batch_is_deleted(self):
        migration = ROOT / "supabase/migrations/20261228125000_add_supplier_imports.sql"
        source = migration.read_text(encoding="utf-8")
        self.assertIn(
            "references public.crm_supplier_imports(id) on delete cascade",
            source.lower(),
        )


if __name__ == "__main__":
    unittest.main()
