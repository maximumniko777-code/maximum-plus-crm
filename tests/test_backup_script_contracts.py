"""Static safety contracts for MAXIMUM+ CORE backup helper scripts."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DB_SCRIPT = ROOT / "scripts/backup-supabase.ps1"
STORAGE_SCRIPT = ROOT / "scripts/backup-storage.ps1"
EXPECTED_PROJECT = "wzunentagaoebloccxyk"
EXPECTED_BUCKETS = {
    "crm-receipts",
    "crm-delivery-notes",
    "crm-supplier-imports",
    "crm-product-images",
}


class BackupScriptContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = DB_SCRIPT.read_text(encoding="utf-8")
        cls.storage = STORAGE_SCRIPT.read_text(encoding="utf-8")

    def test_database_dump_targets_explicit_production_ref(self):
        self.assertIn(f'ProjectRef = "{EXPECTED_PROJECT}"', self.db)
        self.assertIn('"--remote=$ProjectRef"', self.db)
        self.assertIn('"--role-only"', self.db)
        self.assertIn('"--data-only"', self.db)
        self.assertIn('"--use-copy"', self.db)

    def test_database_dump_exports_roles_schema_and_data(self):
        for name in ("roles.sql", "schema.sql", "data.sql"):
            with self.subTest(name=name):
                self.assertIn(f'Name = "{name}"', self.db)

    def test_storage_script_covers_exactly_the_four_known_buckets(self):
        block = self.storage.split("$buckets = @(", 1)[1].split(")", 1)[0]
        found = set(re.findall(r'"([^"]+)"', block))
        self.assertEqual(found, EXPECTED_BUCKETS)

    def test_storage_copy_is_recursive_remote_and_checksumd(self):
        self.assertIn('"storage", "cp", "-r"', self.storage)
        self.assertIn('"--remote=$ProjectRef"', self.storage)
        self.assertIn('"--experimental"', self.storage)
        self.assertIn('-Algorithm SHA256', self.storage)
        self.assertIn("local_file_count", self.storage)
        self.assertIn("local_total_bytes", self.storage)

    def test_scripts_fail_fast_and_refuse_overwrite(self):
        for name, script in (("database", self.db), ("storage", self.storage)):
            with self.subTest(script=name):
                self.assertIn('$ErrorActionPreference = "Stop"', script)
                self.assertIn("refusing to overwrite", script)
                self.assertIn("if ($LASTEXITCODE -ne 0)", script)

    def test_scripts_do_not_contain_destructive_cli_commands(self):
        combined = (self.db + "\n" + self.storage).lower()
        for pattern in (
            r"supabase\s+db\s+(reset|push|repair)",
            r"supabase\s+storage\s+(rm|mv)",
        ):
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, combined))


if __name__ == "__main__":
    unittest.main()
