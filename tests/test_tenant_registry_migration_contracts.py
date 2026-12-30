"""Static contract checks for the additive MAXIMUM+ CORE tenant registry migration.

These checks do not replace applying the migration to an isolated PostgreSQL database.
They protect key design invariants while hosted database access is unavailable.
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "supabase/migrations/20261230213000_add_maximum_plus_core_tenant_registry.sql"
TABLES = (
    "crm_organizations",
    "crm_branches",
    "crm_memberships",
    "crm_branch_memberships",
    "crm_role_permissions",
    "crm_integrations",
)


class TenantRegistryMigrationContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = MIGRATION.read_text(encoding="utf-8")
        cls.normalized = re.sub(r"\s+", " ", cls.sql.lower())

    def test_all_registry_tables_are_created(self):
        for table in TABLES:
            with self.subTest(table=table):
                self.assertRegex(
                    self.normalized,
                    rf"create table if not exists public\.{table}\b",
                )

    def test_registry_tables_are_server_managed(self):
        self.assertIn("foreach table_name in array array[", self.normalized)
        for table in TABLES:
            with self.subTest(table=table):
                self.assertIn(f"'{table}'", self.normalized)
        self.assertIn(
            "execute format('alter table public.%i enable row level security', table_name)",
            self.normalized,
        )
        self.assertIn(
            "execute format('revoke all on public.%i from anon, authenticated', table_name)",
            self.normalized,
        )
        self.assertIn(
            "execute format('grant all on public.%i to service_role', table_name)",
            self.normalized,
        )

    def test_cross_organization_references_use_composite_foreign_keys(self):
        self.assertIn(
            "constraint crm_branch_memberships_branch_org_fk foreign key (organization_id, branch_id) references public.crm_branches(organization_id, id)",
            self.normalized,
        )
        self.assertIn(
            "constraint crm_branch_memberships_member_org_fk foreign key (organization_id, membership_id) references public.crm_memberships(organization_id, id)",
            self.normalized,
        )
        self.assertIn(
            "constraint crm_integrations_branch_org_fk foreign key (organization_id, branch_id) references public.crm_branches(organization_id, id)",
            self.normalized,
        )

    def test_membership_is_unique_per_organization_and_user(self):
        self.assertIn(
            "unique (organization_id, user_id)",
            self.normalized,
        )

    def test_nullable_branch_integration_uniqueness_is_explicit(self):
        self.assertIn(
            "where branch_id is null",
            self.normalized,
        )
        self.assertIn(
            "where branch_id is not null",
            self.normalized,
        )

    def test_migration_does_not_seed_or_rewrite_existing_business_data(self):
        forbidden = (
            r"\binsert\s+into\s+public\.crm_(?!organizations|branches|memberships|branch_memberships|role_permissions|integrations)",
            r"\bupdate\s+public\.crm_(?!organizations|branches|memberships|branch_memberships|role_permissions|integrations)",
            r"\bdelete\s+from\s+public\.crm_",
            r"\bdrop\s+(table|column|schema)\b",
            r"\btruncate\b",
        )
        for pattern in forbidden:
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, self.normalized))

    def test_integration_table_stores_secret_reference_not_secret_value(self):
        self.assertIn("secret_reference text null", self.normalized)
        self.assertIn("safe_settings jsonb not null", self.normalized)
        self.assertNotIn("api_secret text", self.normalized)
        self.assertNotIn("access_token text", self.normalized)


if __name__ == "__main__":
    unittest.main()
