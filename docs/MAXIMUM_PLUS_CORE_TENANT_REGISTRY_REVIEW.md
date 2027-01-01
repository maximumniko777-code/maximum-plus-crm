# MAXIMUM+ CORE — tenant registry migration review

This migration is the first additive database scaffold for the organization / branch control plane.

## What it creates
- Organization registry.
- Branch registry with composite organization ownership.
- User-to-organization memberships.
- User-to-branch assignments with composite foreign keys that enforce same-organization membership.
- Permission catalogue.
- Integration registry with a secret reference field, not secret values.

## What it deliberately does not do
- It does not insert an organization or branch.
- It does not assign existing customers, orders, products, stock, jobs, payments, invoices, receipts, supplier imports or staff to a branch.
- It does not change existing `crm_profiles`, role enum, APIs, login, Telegram bot, website, storage buckets or production configuration.
- It does not add permissive RLS policies. Registry tables are server-managed only and deny direct browser access.
- It does not make current CRM multi-tenant. The application does not yet read these tables.

## Review requirements before applying
1. Verify the project backup and restore procedure.
2. Apply only in an isolated staging database first.
3. Inspect all created constraints, indexes, grants and RLS state.
4. Test that anon/authenticated cannot select/insert/update/delete registry tables.
5. Test that service_role can access them.
6. Confirm owner membership and initial organization/branch mapping separately before any data backfill.
7. Build and test server-side membership resolution before allowing any branch selection in UI/API.

## Important
A service-role key bypasses RLS. Any future API code using the service-role client must derive organization and branch scope from verified membership on the server and apply that scope to every query. The schema scaffold alone is not a security boundary.
