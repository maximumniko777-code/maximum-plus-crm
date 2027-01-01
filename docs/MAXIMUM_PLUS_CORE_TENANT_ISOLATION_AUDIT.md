# MAXIMUM+ CORE — security and tenant-isolation audit

Audit date: 2027-01-01  
Scope: production CRM API, Render CRM/Telegram services, Supabase grants/RLS metadata, Storage buckets, and current GitHub main.  
Mode: read-only review plus explicitly authorized additive migrations and controlled deployments. No production business records were created or edited during this hardening work.

## Executive result

MAXIMUM+ remains a **single-organization application** with global staff roles and global data queries. It is **not ready to host multiple independent businesses or branches in the same database**. Keep MAXIMUM+, MAXIMUM MIX, and MAXIMUM DESIGN in separate projects until tenant membership and row scoping are designed, implemented, and tested.

This is an architecture boundary, not evidence that unauthenticated internet users can currently read CRM records. Browser roles have no direct grants on the inspected CRM tables; the server uses a service-role database client, so API authorization and data-scope checks remain critical.

## Production hardening completed on 2027-01-01

The following changes are on current `main`, passed their relevant CI checks, and were deployed through Render auto-deploy:

1. **Atomic Telegram order intake and idempotency**
   - Added `crm_telegram_order_events` and `crm_create_telegram_order(...)`.
   - Telegram `update_id` is the idempotency key; customer and order creation happen atomically.
   - Duplicate phone/Telegram identity conflicts are rejected rather than silently linking unrelated accounts.
   - The RPC uses invoker rights and is executable only by `service_role`.

2. **Protected Telegram conversation persistence**
   - Added `crm_telegram_bot_state`, RLS, and service-role-only table grants.
   - CRM exposes bounded, paginated state endpoints protected by a dedicated shared secret.
   - The same secret is configured on the CRM and Telegram Render services; its value is not stored in the repository.
   - Bot startup successfully called both CRM state-read endpoints and received HTTP 200.

3. **Customer registration rate limiting**
   - Global ceiling: 10,000 attempts per day.
   - Visitor IP: 25 attempts per 15 minutes.
   - Normalized phone: 5 attempts per hour.
   - IPs are HMAC-keyed before reaching the database; raw IP addresses are not stored.
   - The app trusts `CF-Connecting-IP` only when the direct TCP peer is in Render's private 10/8 ingress range. It ignores caller-controlled `X-Forwarded-For` and fails closed if the proxy or visitor IP cannot be validated.
   - The database function remains compatible with the previous two-bucket call during migration-before-deploy.

4. **Invoice and document permissions**
   - Receipt and delivery-note mutations require owner or manager.
   - Receipts remain owner/manager-only.
   - Masters can read only their own delivery notes.

5. **Supplier import rollback**
   - Failed uploads attempt to remove the partial import batch, uploaded price file, and any product images already tracked.
   - Cleanup failures are logged for investigation; image paths are tracked before upload so partial storage failures are also cleaned up.

6. **Route-authentication regression contracts**
   - Static tests classify deliberately public, webhook-secret, OAuth-state, one-time-token, and staff-authenticated routes.
   - The tests explicitly cover public registration rate limits and Telegram state/webhook secret checks.

7. **Backup/restore runbook**
   - Current-main Windows PowerShell scripts export database roles/schema/data and Storage objects, with SHA-256 manifests.
   - The scripts are read-only exports; they do not run database resets, migrations, storage deletions, or production restores.
   - The runbook is documentation and tooling only. No production backup or restore drill has yet been executed.

## Database access boundary — current production

Observed through Supabase SQL and Advisor:

- **26** `public.crm_*` tables exist; all **26** have RLS enabled.
- **0** RLS policies exist on those CRM tables. Supabase Advisor also reports one private `maximum_plus_internal.customer_registration_rate_limits` table with RLS enabled and no policies.
- Effective table-grant inspection returned **zero** grants to `anon`, `authenticated`, or `PUBLIC` on the 26 CRM tables.
- The CRM server uses the Supabase service-role client; service role bypasses RLS. The absence of policies therefore does not scope server-side queries.
- The new Telegram order-event and bot-state tables are RLS-enabled and granted only to `service_role`. The internal rate-limit table is inaccessible to browser roles; its narrowly scoped RPC is service-role-only.

Do not add broad RLS policies as a blanket fix. Any future direct-client policy design must be based on authenticated organization/branch membership and tested separately for `anon`, `authenticated`, and `service_role`. Server-side service-role queries must independently apply the same membership-derived scope.

## Current API scope observations

Staff roles remain global and are not associated with an organization or branch.

| API area | Current behavior observed | Multi-business requirement |
| --- | --- | --- |
| Dashboard | Master job list is filtered by assigned master; non-master dashboard reads recent orders globally | Resolve membership first; scope every order and job query |
| Customers | Staff list reads customer rows globally | Scope by organization/branch and define explicit customer-sharing rules |
| Orders | Staff list reads order rows globally; Telegram creation is atomic/idempotent | Scope reads, inserts, updates, items, payments, exports and webhook ingestion |
| Products | Product list reads global catalogue | Decide organization-wide catalogue vs business-specific products |
| Stock movements | Staff list reads global movements | Scope movements and verify the product belongs to the same tenant/branch |
| Jobs | Masters are filtered by assigned master; other staff see global jobs | Apply branch scope in addition to role/assignee restrictions |
| Team / masters | Lists are based on global profile roles | Return only members of the authorized organization/branch |
| Receipts | Owner/manager only; all mutations have explicit owner/manager checks | Add tenant scope to list, detail, file, item and confirmation paths |
| Delivery notes | Masters can read only their own notes; owner/manager can mutate | Add tenant scope to list, detail, file, item and confirmation paths |
| Supplier imports | Authenticated and role-checked; failed partial uploads now have cleanup | Scope list, detail, upload, reject, confirm and child rows |
| Gmail | Admin/owner routes access central mailbox records | Decide whether integration is organization-level or business-level and enforce it |
| Telegram state | Dedicated shared-secret API; private RLS-backed table | Carry trusted organization context if this ever becomes multi-tenant |

These observations are based on route code and database grants. They do not claim that unauthenticated users can access protected CRM records.

## Storage

Current buckets and visibility, verified from `storage.buckets`:

- `crm-receipts` — private.
- `crm-delivery-notes` — private.
- `crm-supplier-imports` — private.
- `crm-product-images` — public-read.

The inspected `storage` schema currently has **0 policies**. The server signs short-lived URLs after checking CRM permissions. Before multi-business rollout:

- verify the object record belongs to an authorized parent record and that parent is tenant-scoped;
- never accept an arbitrary bucket/path from the client as authorization;
- consider tenant/business-prefixed object paths and validate the prefix server-side;
- retain public-read only for product images that are intentionally public;
- add tested Storage policies only where direct client access is intentionally required.

## Supabase Advisor findings — current snapshot

Security:
- 26 public CRM tables have RLS enabled but no policies (INFO); one private rate-limit table has the same lint.
- Leaked-password protection is **disabled** (WARN). It has not been changed; assess plan availability and sign-in impact before enabling.

Performance:
- **18** foreign keys are missing covering indexes (INFO):
  - `crm_accounting_settings.updated_by`
  - `crm_customer_identity_audit.actor_user_id`, `auth_user_id`
  - `crm_customer_password_resets.customer_id`, `issued_by`
  - `crm_customer_registrations.customer_id`, `reviewed_by`
  - `crm_delivery_note_items.product_id`
  - `crm_delivery_notes.confirmed_by`, `created_by`, `customer_id`
  - `crm_expenses.confirmed_by`, `created_by`
  - `crm_order_status_history.changed_by`
  - `crm_receipts.confirmed_by`, `created_by`
  - `crm_supplier_imports.confirmed_by`, `created_by`
- **23** indexes are reported unused. Do not remove them solely from this snapshot; the project is new/lightly loaded and usage may not yet be representative.

Do not add all indexes blindly. Validate query patterns, existing composite indexes and write overhead before creating indexes. Any index migration must be reviewed and tested on an isolated copy first, then scheduled for a low-traffic window with a rollback plan.

## Current data and migration safety

Read-only count check after the hardening migrations:

- `crm_orders`: 1
- `crm_customers`: 1
- `crm_telegram_order_events`: 0
- `crm_telegram_bot_state`: 0

The three production database changes applied during this work were additive/compatibility-safe:

- `add_telegram_order_idempotency`
- `create_telegram_bot_state`
- `add_customer_registration_ip_rate_limit`

No production order or customer rows were created as part of these changes. No tax mode, VAT rate, or business registration setting was configured.

## Required implementation order before multi-business use

1. Run the documented database + Storage export and complete an isolated restore drill; verify checksums and object counts.
2. Keep current single-organization production behavior unchanged while implementing tenant logic on a feature branch or isolated environment.
3. Add a server-side membership resolver based on the authenticated user and active membership records. Never trust a client-supplied organization or branch ID by itself.
4. Require explicit organization/business context for every staff API request; reject missing, inactive, or unauthorized memberships.
5. Add query helpers that apply tenant scope to every read, update, delete, and insert. Validate parent-child ownership on nested resources and file access.
6. Add database constraints and tenant-aware foreign keys to prevent cross-tenant relationships.
7. Add least-privilege RLS policies for direct client access only if needed; test all database roles separately.
8. Add negative integration tests: business A cannot read, change, delete, attach files to, or infer business B's records, including by guessing IDs.
9. Run regression tests for current single-organization flows, then migrate existing records only with a separately reviewed mapping plan.
10. Enable branch/business selection only after every relevant route, background task, Telegram webhook, Gmail sync, and file operation passes tenant-isolation tests.

## Release gates

A multi-business branch is not ready for real users until:

- every protected API endpoint has a membership-derived scope;
- background jobs, Telegram webhook ingestion, Gmail sync and file operations carry trusted business context;
- all child records are constrained to the same tenant as their parent;
- negative cross-tenant tests pass;
- a backup and restore drill and rollback plan are proven;
- current MAXIMUM+ website, CRM, and Telegram bot regression tests pass.

## Explicitly not done

- No organization/branch membership schema or tenant-aware data migration has been implemented.
- No broad RLS policies were added.
- Leaked-password protection remains disabled.
- The 18 missing foreign-key indexes have not been added; the 23 unused indexes have not been removed.
- No production backup or restore drill has been executed.
- No branch or organization was created in production; branch-level operations remain disabled.
- The security work did not alter MAXIMUM+ branding, business tax settings, or business registration status.
