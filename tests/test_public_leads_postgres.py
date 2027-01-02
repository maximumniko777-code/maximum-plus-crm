"""Apply and verify the public lead migration against a real PostgreSQL instance."""
import os
import pathlib
import unittest
import uuid

import psycopg
from psycopg.errors import CheckViolation, NotNullViolation, UniqueViolation

ROOT = pathlib.Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "supabase/migrations/20270102100000_add_public_lead_intake.sql"


class PublicLeadsPostgresMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database_url = os.environ.get("TEST_DATABASE_URL")
        if not database_url:
            raise RuntimeError("TEST_DATABASE_URL is required for PostgreSQL migration tests")
        cls.connection = psycopg.connect(database_url)
        cls.connection.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    CREATE ROLE anon NOLOGIN;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    CREATE ROLE authenticated NOLOGIN;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
                    CREATE ROLE service_role NOLOGIN BYPASSRLS;
                END IF;
            END
            $$;
            """
        )
        cls.connection.execute(
            "CREATE TABLE IF NOT EXISTS public.crm_profiles (user_id uuid PRIMARY KEY)"
        )
        cls.connection.execute(
            "CREATE TABLE IF NOT EXISTS public.crm_customers (id uuid PRIMARY KEY)"
        )
        cls.connection.execute(
            "CREATE TABLE IF NOT EXISTS public.crm_orders (id uuid PRIMARY KEY, customer_id uuid REFERENCES public.crm_customers(id))"
        )
        cls.connection.execute("DROP TABLE IF EXISTS public.crm_leads CASCADE")
        cls.connection.commit()
        rate_migration = ROOT / "supabase/migrations/20261231121016_add_customer_registration_rate_limit.sql"
        cls.connection.execute(rate_migration.read_text(encoding="utf-8"))
        cls.connection.commit()
        forward_migration = ROOT / "supabase/migrations/20270102130000_allow_three_bucket_rate_limits.sql"
        cls.connection.execute(forward_migration.read_text(encoding="utf-8"))
        cls.connection.commit()
        cls.connection.execute(MIGRATION.read_text(encoding="utf-8"))
        cls.connection.commit()
        lead_history_migration = ROOT / "supabase/migrations/20270102160000_add_lead_history_and_conversion_links.sql"
        cls.connection.execute(lead_history_migration.read_text(encoding="utf-8"))
        cls.connection.commit()
        retention_migration = ROOT / "supabase/migrations/20270102170000_add_crm_lead_retention.sql"
        cls.connection.execute(retention_migration.read_text(encoding="utf-8"))
        cls.connection.commit()
        linked_retention_migration = ROOT / "supabase/migrations/20270102172000_clear_lead_links_during_anonymization.sql"
        cls.connection.execute(linked_retention_migration.read_text(encoding="utf-8"))
        cls.connection.commit()

    @classmethod
    def tearDownClass(cls):
        cls.connection.execute("DROP TABLE IF EXISTS public.crm_leads CASCADE")
        cls.connection.commit()
        cls.connection.close()

    def valid_values(self, submission_id=None):
        return (
            submission_id or str(uuid.uuid4()),
            "Тестовий клієнт",
            "+380501234567",
            "Миколаїв",
            "Потрібна консультація щодо монтажу",
            "website",
            "google",
            "/services",
            "2027-01-02T00:00:00+00:00",
            "contact-request-v1",
        )

    def insert_lead(self, values):
        return self.connection.execute(
            """
            INSERT INTO public.crm_leads (
                submission_id, full_name, phone, city, request_details,
                source, utm_source, landing_path, consent_at, consent_version
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            values,
        )

    def test_table_has_rls_and_public_roles_have_no_table_access(self):
        row = self.connection.execute(
            """
            SELECT c.relrowsecurity,
                   has_table_privilege('anon', 'public.crm_leads', 'SELECT'),
                   has_table_privilege('anon', 'public.crm_leads', 'INSERT'),
                   has_table_privilege('authenticated', 'public.crm_leads', 'SELECT'),
                   has_table_privilege('authenticated', 'public.crm_leads', 'INSERT'),
                   has_table_privilege('service_role', 'public.crm_leads', 'SELECT'),
                   has_table_privilege('service_role', 'public.crm_leads', 'INSERT')
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relname = 'crm_leads'
            """
        ).fetchone()
        self.assertEqual(row, (True, False, False, False, False, True, True))

    def test_submission_id_is_unique_and_source_is_server_constrained(self):
        submission_id = str(uuid.uuid4())
        with self.connection.transaction():
            self.insert_lead(self.valid_values(submission_id))
        with self.assertRaises(UniqueViolation):
            with self.connection.transaction():
                self.insert_lead(self.valid_values(submission_id))
        with self.assertRaises(CheckViolation):
            with self.connection.transaction():
                values = list(self.valid_values())
                values[5] = "telegram"
                self.insert_lead(tuple(values))

    def test_rate_limit_rpc_is_executable_only_by_service_role(self):
        privileges = self.connection.execute(
            """
            SELECT has_function_privilege(
                       'service_role',
                       'public.consume_customer_registration_rate_limit(text[],integer[],integer[])',
                       'EXECUTE'
                   ),
                   has_function_privilege(
                       'anon',
                       'public.consume_customer_registration_rate_limit(text[],integer[],integer[])',
                       'EXECUTE'
                   ),
                   has_function_privilege(
                       'authenticated',
                       'public.consume_customer_registration_rate_limit(text[],integer[],integer[])',
                       'EXECUTE'
                   )
            """
        ).fetchone()
        self.assertEqual(privileges, (True, False, False))

    def test_rate_limit_rpc_accepts_global_ip_and_phone_buckets(self):
        keys = [uuid.uuid4().hex + uuid.uuid4().hex, uuid.uuid4().hex + uuid.uuid4().hex,
                uuid.uuid4().hex + uuid.uuid4().hex]
        args = (keys, [5000, 2, 5], [86400, 900, 3600])
        first = self.connection.execute(
            "SELECT public.consume_customer_registration_rate_limit(%s, %s, %s)", args
        ).fetchone()[0]
        second = self.connection.execute(
            "SELECT public.consume_customer_registration_rate_limit(%s, %s, %s)", args
        ).fetchone()[0]
        third = self.connection.execute(
            "SELECT public.consume_customer_registration_rate_limit(%s, %s, %s)", args
        ).fetchone()[0]
        self.assertIs(first, True)
        self.assertIs(second, True)
        self.assertIs(third, False)

    def test_rate_limit_rpc_preserves_two_bucket_customer_registration_contract(self):
        keys = [uuid.uuid4().hex + uuid.uuid4().hex, uuid.uuid4().hex + uuid.uuid4().hex]
        allowed = self.connection.execute(
            "SELECT public.consume_customer_registration_rate_limit(%s, %s, %s)",
            (keys, [100, 5], [86400, 3600]),
        ).fetchone()[0]
        self.assertIs(allowed, True)

    def test_lead_status_history_is_append_only_and_triggered_by_status_changes(self):
        submission_id = str(uuid.uuid4())
        with self.connection.transaction():
            self.insert_lead(self.valid_values(submission_id))
        lead_id = self.connection.execute(
            "SELECT id FROM public.crm_leads WHERE submission_id = %s", (submission_id,)
        ).fetchone()[0]
        history = self.connection.execute(
            "SELECT old_status, new_status FROM public.crm_lead_status_history WHERE lead_id = %s",
            (lead_id,),
        ).fetchall()
        self.assertEqual(history, [(None, "new")])
        with self.connection.transaction():
            self.connection.execute(
                "UPDATE public.crm_leads SET status = 'contacted' WHERE id = %s", (lead_id,)
            )
        history = self.connection.execute(
            "SELECT old_status, new_status FROM public.crm_lead_status_history WHERE lead_id = %s ORDER BY changed_at",
            (lead_id,),
        ).fetchall()
        self.assertEqual(history, [(None, "new"), ("new", "contacted")])

    def test_lead_status_history_is_read_only_to_service_role(self):
        privileges = self.connection.execute(
            """
            SELECT has_table_privilege('service_role', 'public.crm_lead_status_history', 'SELECT'),
                   has_table_privilege('service_role', 'public.crm_lead_status_history', 'INSERT'),
                   has_table_privilege('service_role', 'public.crm_lead_status_history', 'UPDATE'),
                   has_table_privilege('service_role', 'public.crm_lead_status_history', 'DELETE'),
                   has_table_privilege('anon', 'public.crm_lead_status_history', 'SELECT'),
                   has_table_privilege('authenticated', 'public.crm_lead_status_history', 'SELECT')
            """
        ).fetchone()
        self.assertEqual(privileges, (True, False, False, False, False, False))

    def test_lead_conversion_columns_reference_existing_crm_records(self):
        columns = self.connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='crm_leads'"
        ).fetchall()
        names = {row[0] for row in columns}
        self.assertIn("customer_id", names)
        self.assertIn("order_id", names)

    def test_expired_lead_anonymization_clears_existing_customer_and_order_links(self):
        values = self.valid_values()
        customer_id = uuid.uuid4()
        order_id = uuid.uuid4()
        with self.connection.transaction():
            self.connection.execute(
                "INSERT INTO public.crm_customers(id) VALUES (%s)", (customer_id,)
            )
            self.connection.execute(
                "INSERT INTO public.crm_orders(id, customer_id) VALUES (%s, %s)",
                (order_id, customer_id),
            )
            self.insert_lead(values)
            lead_id = self.connection.execute(
                "SELECT id FROM public.crm_leads WHERE submission_id = %s", (values[0],)
            ).fetchone()[0]
            self.connection.execute(
                """
                UPDATE public.crm_leads
                SET customer_id = %s, order_id = %s
                WHERE id = %s
                """,
                (customer_id, order_id, lead_id),
            )
            last_interaction = self.connection.execute(
                "SELECT last_interaction_at FROM public.crm_leads WHERE id = %s",
                (lead_id,),
            ).fetchone()[0]
            self.assertGreater(last_interaction, self.connection.execute(
                "SELECT now() - interval '1 minute'"
            ).fetchone()[0])
            self.connection.execute(
                "UPDATE public.crm_leads SET last_interaction_at = now() - interval '13 months' WHERE id = %s",
                (lead_id,),
            )
            anonymized = self.connection.execute(
                "SELECT public.anonymize_expired_crm_leads(500)"
            ).fetchone()[0]
            self.assertEqual(anonymized, 1)
            links = self.connection.execute(
                "SELECT customer_id, order_id, full_name, phone, last_interaction_at FROM public.crm_leads WHERE id = %s",
                (lead_id,),
            ).fetchone()
            self.assertEqual(links[:4], (None, None, None, None))
            self.assertLess(
                links[4],
                self.connection.execute("SELECT now() - interval '12 months'").fetchone()[0],
            )

    def test_consent_is_required_by_database(self):
        with self.assertRaises(NotNullViolation):
            with self.connection.transaction():
                self.connection.execute(
                    """
                    INSERT INTO public.crm_leads (
                        submission_id, full_name, phone, city, request_details,
                        source, consent_version
                    ) VALUES (%s, %s, %s, %s, %s, 'website', 'contact-request-v1')
                    """,
                    (str(uuid.uuid4()), "Тестовий клієнт", "+380501234567",
                     "Миколаїв", "Потрібна консультація"),
                )


    def test_expired_lead_is_anonymized_but_aggregate_evidence_remains(self):

    def test_recent_lead_is_not_anonymized_before_twelve_months(self):

    def test_status_review_resets_retention_clock_and_anonymized_rows_are_immutable(self):

    def test_retention_function_rejects_unbounded_batch_sizes(self):

    def test_lead_at_exact_twelve_month_boundary_is_eligible(self):

    def test_retention_function_is_not_callable_by_public_client_roles(self):

if __name__ == "__main__":
    unittest.main()
