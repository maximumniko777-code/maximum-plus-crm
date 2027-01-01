"""Execute the CORE registry migration and verify its database security contracts."""
import os
import pathlib
import unittest
import uuid

import psycopg
from psycopg import errors

ROOT = pathlib.Path(__file__).resolve().parents[1]
SQL = (ROOT / "supabase/migrations/20261230213000_add_maximum_plus_core_tenant_registry.sql").read_text(encoding="utf-8")
DSN = os.environ["TEST_DATABASE_URL"]


class CoreRegistryPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(DSN, autocommit=True)
        cls.conn.execute("CREATE ROLE anon NOLOGIN")
        cls.conn.execute("CREATE ROLE authenticated NOLOGIN")
        cls.conn.execute("CREATE ROLE service_role NOLOGIN BYPASSRLS")
        cls.conn.execute("CREATE SCHEMA auth")
        cls.conn.execute("CREATE TABLE auth.users (id uuid PRIMARY KEY)")
        cls.conn.execute(SQL)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def test_tables_exist_and_rls_enabled(self):
        rows = self.conn.execute("""
            SELECT c.relname, c.relrowsecurity
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relname = ANY(%s)
        """, [[
            "crm_organizations", "crm_branches", "crm_memberships",
            "crm_branch_memberships", "crm_role_permissions", "crm_integrations"
        ]]).fetchall()
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(row[1] for row in rows))

    def test_anon_and_authenticated_have_no_table_privileges(self):
        for role in ("anon", "authenticated"):
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                with self.subTest(role=role, privilege=privilege):
                    allowed = self.conn.execute(
                        "SELECT has_table_privilege(%s, 'public.crm_organizations', %s)",
                        (role, privilege),
                    ).fetchone()[0]
                    self.assertFalse(allowed)

    def test_service_role_has_table_and_identity_sequence_access(self):
        self.assertTrue(self.conn.execute(
            "SELECT has_table_privilege('service_role','public.crm_organizations','SELECT')"
        ).fetchone()[0])
        self.assertTrue(self.conn.execute(
            "SELECT has_sequence_privilege('service_role','public.crm_role_permissions_id_seq','USAGE')"
        ).fetchone()[0])

    def test_service_role_can_write_registry(self):
        org_id = uuid.uuid4()
        self.conn.execute(
            "INSERT INTO public.crm_organizations(id,organization_code,legal_name,display_name) VALUES (%s,%s,%s,%s)",
            (org_id, "test-org-" + org_id.hex[:8], "Test LLC", "Test org"),
        )
        self.assertEqual(self.conn.execute(
            "SELECT count(*) FROM public.crm_organizations WHERE id=%s", (org_id,)
        ).fetchone()[0], 1)

    def test_composite_foreign_keys_block_cross_organization_branch_membership(self):
        org_a, org_b, user_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        branch_id, membership_id = uuid.uuid4(), uuid.uuid4()
        self.conn.execute("INSERT INTO auth.users(id) VALUES (%s)", (user_id,))
        self.conn.execute(
            "INSERT INTO public.crm_organizations(id,organization_code,legal_name,display_name) VALUES (%s,%s,%s,%s)",
            (org_a, "org-a-" + org_a.hex[:8], "A LLC", "A"),
        )
        self.conn.execute(
            "INSERT INTO public.crm_organizations(id,organization_code,legal_name,display_name) VALUES (%s,%s,%s,%s)",
            (org_b, "org-b-" + org_b.hex[:8], "B LLC", "B"),
        )
        self.conn.execute(
            "INSERT INTO public.crm_branches(id,organization_id,branch_code,display_name) VALUES (%s,%s,%s,%s)",
            (branch_id, org_a, "branch-a", "Branch A"),
        )
        self.conn.execute(
            "INSERT INTO public.crm_memberships(id,organization_id,user_id,role) VALUES (%s,%s,%s,'manager')",
            (membership_id, org_b, user_id),
        )
        with self.assertRaises(errors.ForeignKeyViolation):
            self.conn.execute(
                "INSERT INTO public.crm_branch_memberships(organization_id,branch_id,membership_id) VALUES (%s,%s,%s)",
                (org_a, branch_id, membership_id),
            )

    def test_nullable_branch_integration_unique_indexes(self):
        org_id = uuid.uuid4()
        self.conn.execute(
            "INSERT INTO public.crm_organizations(id,organization_code,legal_name,display_name) VALUES (%s,%s,%s,%s)",
            (org_id, "int-org-" + org_id.hex[:8], "Integration LLC", "Integration"),
        )
        args = (org_id, "telegram", "Telegram")
        self.conn.execute(
            "INSERT INTO public.crm_integrations(organization_id,provider_code,display_name) VALUES (%s,%s,%s)", args
        )
        with self.assertRaises(errors.UniqueViolation):
            self.conn.execute(
                "INSERT INTO public.crm_integrations(organization_id,provider_code,display_name) VALUES (%s,%s,%s)", args
            )


if __name__ == "__main__":
    unittest.main()
