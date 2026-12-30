# MAXIMUM+ CORE — Architecture Blueprint

**Status:** design baseline; not a production implementation.
**Scope:** evolve the existing MAXIMUM+ website, CRM, Telegram bot and Supabase project into a centrally governed, multi-branch business network without disrupting current operations.

## 1. Mission and non-negotiable principles

MAXIMUM+ CORE is the control plane for a network of businesses and branches. It owns organization structure, identity, authorization, configuration, integration registry, audit, monitoring and cross-branch reporting. Operational modules (sales, customers, inventory, purchasing, delivery, finance, service jobs, media and documents) remain separate bounded domains.

Principles:
- Preserve current MAXIMUM+ production services, data and customer journeys during migration.
- Free-first. No paid plan, paid API or infrastructure upgrade without explicit owner approval.
- No claim of zero downtime or invulnerability. Design for containment, graceful degradation, recovery and tested continuity.
- Deny by default; least privilege; every request is scoped to an organization and, where applicable, a branch.
- No cross-branch data access by relying on frontend hiding or role labels alone.
- Every important write is auditable and safe to retry (idempotency).
- Changes are additive, backward-compatible, feature-flagged, tested, observable and reversible.
- The central control plane must not be a single point whose failure stops all branch-level work.

## 2. Current-state findings (2026-12-30)

Verified repository and service inspection:
- CRM: FastAPI application in `main.py`, plus receipt, delivery-note and supplier-import routers.
- Data: Supabase Postgres/Auth/Storage; current CRM data tables include profiles, customers, orders, order items, payments, products, stock movements, jobs, audit logs, receipts, delivery notes, supplier imports, Gmail integration and customer registrations.
- Current authorization: Supabase Auth token verification plus active `crm_profiles.role`; roles are global (owner/admin/manager/master).
- Current service database client uses the Supabase service-role key. That key bypasses RLS, so application query filters are security-critical.
- Core operational tables currently have no `organization_id` or `branch_id`; current customer/order/product APIs query global datasets. Multi-branch isolation is therefore not implemented.
- Render CRM currently runs on the Free plan with one instance; service has public ingress and no configured Render health-check path, though `/health` exists in code.
- CRM code has no confirmed distributed job queue / outbox for reliable cross-service workflows.
- Attachments use private receipt/delivery buckets; product-image bucket is public for catalogue reads.

These are architectural gaps to close before multi-branch production use, not proof of an active breach.

## 3. Target logical architecture

### Control plane — MAXIMUM+ CORE
- Organization registry: legal/business tenant, status, plan/capabilities, region/timezone, policy version.
- Branch registry: parent organization, branch code, address, operational status, timezone.
- Identity and memberships: user ↔ organization ↔ branch ↔ role, with effective dates and explicit scope.
- Policy engine: centrally managed role/capability matrix; scoped permissions such as `orders.read`, `inventory.transfer`, `finance.approve`.
- Integration registry: Telegram bots/channels, website origins, mailboxes, payment/shipping providers, API credentials references and health state. Secret values stay in secret stores, never in database plaintext or browser.
- Audit and change control: actor, scope, action, object, correlation ID, timestamp, before/after hashes or safe diff, approval metadata.
- Configuration/version registry: feature flags, schema compatibility, branch-level rollout controls.

### Data plane — business modules
- Sales/CRM: leads, customers, orders, quotes and service tasks.
- Catalog/inventory: product master, branch-specific stock, reservations, transfers and stock ledger.
- Procurement: suppliers, price lists, purchase orders, receipts.
- Finance: branch-level cash/bank ledgers, payment reconciliation, approvals and consolidated reporting.
- Fulfilment: delivery routes, installers, warranties and returns.
- Media/document service: metadata in Postgres; binary objects in private object storage with signed, short-lived access.
- Communication: Telegram, email and notifications via durable jobs.

### Resilience plane
- API gateway / request controls: authentication, schema validation, rate limits, request IDs, payload limits.
- Durable outbox + workers: transactional event publication, retries with backoff, dead-letter queue and idempotent consumers.
- Monitoring: uptime, error rate, latency, queue depth, DB connections, storage usage, backup age and security events.
- Recovery: independent backups, restore drills, documented RPO/RTO and incident runbooks.
- Deployment pipeline: CI tests, migration checks, staging, canary/rolling release, health verification and rollback.

## 4. Multi-tenant / multi-branch data model

Proposed core entities (names are provisional until schema review):
- `crm_organizations`: tenant / business legal boundary.
- `crm_branches`: branch belongs to one organization.
- `crm_memberships`: user membership in an organization.
- `crm_branch_memberships`: optional branch-scoped assignment and role.
- `crm_role_permissions`: capability matrix, not free-form role strings.
- `crm_integrations`: provider, branch/org scope, status, secret reference, last health check.
- `crm_outbox_events`: immutable event ID, tenant/branch scope, event type, payload version, status, attempts, next retry, correlation ID.
- `crm_idempotency_keys`: actor/scope/operation/key/result hash with expiry.
- `crm_audit_logs`: append-only audit trail with organization and branch scope.

Every operational record must carry `organization_id`; branch-owned records must also carry `branch_id`. Shared catalog masters may be organization-scoped while inventory balances and stock movements are branch-scoped. Cross-branch transfers must be explicit paired ledger movements, not direct quantity edits.

### Data isolation rules
1. Tenant and branch scope are resolved server-side from the verified session and membership; never trust a client-supplied organization/branch ID by itself.
2. Database constraints enforce that a branch belongs to the same organization as the record.
3. RLS policies are designed and tested for each table and operation. The current service-role client bypasses RLS; ordinary user-facing data operations must migrate to a least-privilege, user-context DB path or a rigorously scoped data-access layer with defense-in-depth DB enforcement. Service role is reserved for narrowly scoped trusted administration and background jobs.
4. Every query, update, delete, export, file lookup and background job must include tenant/branch scope.
5. Negative tests prove that branch A cannot read, mutate, enumerate or download branch B data.
6. Owner-level cross-branch reporting is explicit, audited and read-only by default.

## 5. Availability, fault containment and continuity

- Branch independence: branch workflows should continue for permitted local tasks when central reporting/AI/notification services are unavailable.
- Queue-first integration: a Telegram or external provider outage must not discard a confirmed CRM transaction.
- Database protection: automated backups plus point-in-time recovery where supported; separate logical exports for critical records; restore drills into an isolated environment.
- Object storage: private buckets for business documents, immutable metadata, checksums, signed download URLs, malware scanning/quarantine before preview.
- Runtime: multiple instances and health checks only after capacity and cost review; current Render Free single-instance setup is not high availability.
- Graceful degradation: disable optional AI, analytics, previews and external sync without blocking core order capture.
- Recovery objectives: owner must approve RPO/RTO targets. Proposed starting targets for discussion: RPO ≤ 15 minutes and RTO ≤ 4 hours for central CRM; branch offline queue target ≤ 24 hours. These are goals, not current guarantees.
- Incident process: detect → contain affected branch/integration → preserve logs → restore → reconcile queued events → review root cause.

## 6. Security baseline

- MFA required for owner/admin; progressively required for managers and finance approvers.
- Short-lived sessions for privileged actions; re-authentication for sensitive operations.
- RBAC + scoped ABAC; separation of duties for finance, inventory adjustment and user administration.
- Rate limits for public registration, login, webhooks and upload endpoints; distributed counters rather than per-process memory.
- Web security headers, strict CORS allow-list, CSRF protection where cookie auth is used, request size limits.
- Upload allow-lists, content signatures, archive bomb protections, malware scanning/quarantine and private storage.
- Secrets in Render/Supabase secret settings; never logs, source code, client config or database plaintext.
- Append-only audit trail for privileged actions, exports, role changes, stock/finance adjustments and cross-branch operations.
- Dependency pinning, automated vulnerability checks, secret scanning, code review and signed release traceability.
- Security tests include tenant escape, IDOR, privilege escalation, replay, rate-limit bypass, malicious file, archive bomb and webhook forgery.

## 7. Change and integration governance

- Stable versioned APIs with documented contracts and deprecation windows.
- Integration adapters isolate vendor-specific behavior.
- Webhooks are authenticated, replay-protected and idempotent.
- Schema migrations follow expand → backfill → verify → switch reads/writes → contract; never destructive one-step migrations.
- Feature flags allow branch-by-branch rollout and instant disable.
- Every production release has a rollback artifact and post-deploy smoke checks.
- AI agents are read-only by default. Any write action requires a narrowly scoped tool, authorization check, audit event and explicit confirmation for high-impact actions.

## 8. Phased implementation plan

### Phase 0 — Baseline and safeguards
- Complete inventory of all tables, FKs, indexes, RLS policies, storage policies, API routes and integrations.
- Establish staging environment and repeatable backup/restore test.
- Add CI tests and deploy smoke checks.
- Configure health checks and operational dashboards after verifying endpoint semantics.
- Document current owner access and emergency recovery procedures.

### Phase 1 — Core identity and organization structure
- Add organizations, branches, memberships, role permissions and integration registry.
- Provision exactly one initial organization and a default/main branch through reviewed migration.
- Keep existing data in a compatibility state; do not silently assign branch ownership until owner confirms the mapping.
- Introduce server-side scope resolver and authorization tests.

### Phase 2 — Tenant isolation
- Add nullable scope columns in additive migrations.
- Backfill existing records to the confirmed main organization/branch.
- Add composite FKs/checks/indexes and RLS.
- Update API repositories route-by-route; enforce scope in exports, uploads, storage paths and background tasks.
- Run branch-isolation negative tests before enabling branch creation.

### Phase 3 — Durable operations
- Add transactional outbox, idempotency keys, worker service and dead-letter queue.
- Move notifications, imports, media processing and external sync to retryable background jobs.
- Add branch transfer ledger and reconciliation.

### Phase 4 — Resilience and security operations
- Backup/restore drills, incident runbooks, alerting, audit review and security testing.
- Evaluate multi-instance hosting, database capacity and storage/egress based on measured load and approved budget.

### Phase 5 — Network rollout
- Pilot one isolated test branch, then a controlled real branch.
- Verify sales, inventory, finance, permissions, integrations and recovery.
- Roll out gradually; central consolidated reporting remains read-only until verified.

## 9. Acceptance gates (must pass before real branch rollout)

- [ ] Automated test suite and CI required for main.
- [ ] 100% of branch-owned APIs enforce server-resolved organization/branch scope.
- [ ] Cross-branch read/write/download negative tests pass.
- [ ] RLS and service-role usage reviewed; no accidental public grants.
- [ ] Backup restored successfully in an isolated environment.
- [ ] Queue retries and duplicate delivery do not duplicate orders/payments/stock movements.
- [ ] Monitoring and alert routing tested.
- [ ] Rollback tested in staging.
- [ ] Owner approves RPO/RTO, hosting costs and initial branch mapping.

## 10. Explicit non-goals for this design-only change

This document does not create production tables, change RLS, alter secrets, upgrade Render/Supabase plans, add branches, move customer data, or deploy application behavior. Those require separate reviewed implementation steps and verification.
