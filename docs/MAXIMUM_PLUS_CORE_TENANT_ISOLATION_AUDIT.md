# MAXIMUM+ CORE — tenant isolation audit (read-only findings)

Audit date: 2026-12-30  
Scope: current CRM API route code, Supabase grants/RLS metadata, Storage bucket metadata.  
Mode: read-only. No production data or configuration was changed.

## Executive result

The existing CRM is a single-organization application with global data queries and global staff roles. It is **not yet safe to expose branch selection or operate multiple independent businesses in the same database**.

This is an architecture gap to close before multi-branch launch, not evidence that unauthenticated internet users can currently read CRM records.

## Database access boundary

Observed:
- RLS is enabled on 19 current `public.crm_*` tables.
- Supabase Advisor reports 19 `rls_enabled_no_policy` findings: no RLS policies are defined on those tables.
- Effective privilege checks confirmed `anon` and `authenticated` have no SELECT or INSERT privilege on any of the 19 CRM tables; `service_role` has SELECT privilege on all 19. The check also confirmed no browser-role direct grants were effective.
- The CRM server uses a service-role database client. The service role bypasses RLS.
- Therefore browser clients do not have direct table access through the inspected grants, but server API code must enforce every authorization and data-scope rule. RLS being enabled without policies does not scope the service-role queries.

Do not add broad RLS policies as a blanket fix. The intended policy design must be based on authenticated organization/branch membership and tested using non-service roles. Server-side service-role queries must independently apply the same membership-derived scope.

## Current API scope observations

The current routes authenticate staff with global roles such as owner/admin/manager/master. Those roles are not associated with an organization or branch.

| API area | Current behavior observed | Multi-branch requirement |
| --- | --- | --- |
| Dashboard | Master job list is filtered by assigned master; non-master dashboard reads recent orders globally | Resolve membership first; scope every order and job query |
| Customers | Staff list reads customer rows globally | Scope by organization/branch and define explicit customer-sharing rules |
| Orders | Staff list reads order rows globally | Scope reads, inserts, updates, related items, payments and exports |
| Products | Product list reads global catalogue | Decide organization-wide catalogue vs branch-specific products and enforce it |
| Stock movements | Staff list reads global movements | Scope movements and validate the product belongs to the same tenant/branch |
| Jobs | Masters are filtered by assigned master; other staff see global jobs | Apply branch scope in addition to role/assignee restrictions |
| Team / masters | Lists are based on global profile roles | Return only members of the authorized organization/branch |
| Receipts | Authenticated receipt routes query receipt records by ID/list without organization/branch predicates | Scope list, detail, edit, file URL, item and confirmation paths |
| Delivery notes | Authenticated delivery-note routes query by ID/list without organization/branch predicates | Scope list, detail, edit, file URL, item and confirmation paths |
| Supplier imports | Authenticated and role-checked routes query imports by ID/list without organization/branch predicates | Scope list, detail, upload, reject, confirm and child rows |
| Gmail | Admin/owner routes access central mailbox records | Decide whether integration is organization-level or branch-level and enforce it |

These observations are based on route code inspection. They do not claim that the application currently exposes these records to unauthenticated users.

## Storage

Current buckets observed:
- `crm-receipts` — private.
- `crm-delivery-notes` — private.
- `crm-supplier-imports` — private.
- `crm-product-images` — public-read.

No policies were found in the inspected `pg_policies` listing for the `storage` schema. The current server signs short-lived URLs after checking CRM permissions. Before multi-branch rollout:
- verify the object record belongs to an authorized receipt/note/import and that parent row is tenant-scoped;
- never accept an arbitrary bucket/path from the client as authorization;
- consider tenant/branch-prefixed object paths and validate the prefix server-side;
- retain public-read only for product images that are intentionally public;
- add tested Storage policies only where direct client access is intentionally required.

## Supabase Advisor findings

Security:
- 19 RLS-enabled tables have no policies (INFO).
- Leaked-password protection is disabled (WARN). Review the Auth setting and enable it after confirming the expected customer/staff sign-in impact.

Performance:
- 10 foreign keys are missing covering indexes (INFO). The exact columns reported are:
  - `crm_customer_registrations.customer_id`
  - `crm_customer_registrations.reviewed_by`
  - `crm_delivery_note_items.product_id`
  - `crm_delivery_notes.confirmed_by`, `created_by`, `customer_id`
  - `crm_receipts.confirmed_by`, `created_by`
  - `crm_supplier_imports.confirmed_by`, `created_by`
- 19 indexes are reported unused. Do not remove them solely from this snapshot; usage may be low because the project is new or lightly loaded.

Do not add all indexes blindly. Validate query patterns, existing composite indexes and write overhead before creating indexes. Any index migration must be reviewed and tested on an isolated copy first, then scheduled for a low-traffic window with a rollback plan.

## Required implementation order

1. Complete a verified database + Storage backup and an isolated restore drill.
2. Keep existing global production behavior unchanged while implementing tenant logic on a feature branch or isolated environment.
3. Add a single server-side membership resolver based on the authenticated user and active membership records. Never trust a client-supplied organization or branch ID by itself.
4. Require explicit organization/branch context for every staff API request; reject missing, inactive, or unauthorized memberships.
5. Add repository/query helpers that apply tenant scope to every read, update, delete, and insert. Validate parent-child ownership on every nested resource and file access.
6. Add database constraints and tenant-aware foreign keys to prevent cross-tenant relationships.
7. Add least-privilege RLS policies for direct client access only if needed; test `anon`, `authenticated`, and `service_role` behavior separately.
8. Add negative integration tests: tenant A cannot read, change, delete, attach files to, or infer tenant B's records, including by guessing IDs.
9. Run regression tests for current single-organization flows, then migrate existing records only with a separately reviewed mapping plan.
10. Enable branch controls only after every relevant route and background task passes tenant-isolation tests.

## Release gates

A branch is not ready for real users until:
- every protected API endpoint has a membership-derived scope;
- background jobs, Telegram webhook ingestion, Gmail sync and file operations carry a trusted organization/branch context;
- all child records are constrained to the same tenant as their parent;
- negative cross-tenant tests pass;
- restore drill and rollback plan are proven;
- current MAXIMUM+ website, CRM, and Telegram bot regression tests pass.

## Explicitly not done

- No RLS policy, grant, index, schema, row, secret, or Auth setting was changed.
- No production migration was applied.
- No branch or organization was created in production.
- No branch-level operation is enabled.
- No production deploy or restart was requested or performed as part of this audit.
