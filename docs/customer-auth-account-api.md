# Customer Auth account API

This change adds customer-only endpoints for the MAXIMUM+ website. It does not
change staff authentication or expose the staff `/api/customers` endpoints.

The automated unit tests use a fake database. A separate GitHub Actions job
starts a disposable local Supabase stack, uses isolated fake database tests for the existing MAXIMUM+ synthetic-email phone/password account flow. These checks never connect to a hosted Supabase project or production CRM data.

## Endpoints

- `POST /api/customer-account/profile`: validates the Supabase access token
  with Supabase Auth and creates/updates only the CRM customer row whose
  `auth_user_id` equals the authenticated Auth user ID. For current MAXIMUM+
  accounts, the phone is read from the server-created registration row or the already-linked CRM card because the
  existing flow uses a synthetic internal email rather than Supabase's phone claim. Editable user metadata is not trusted for phone ownership.
- `GET /api/customer-account/orders`: returns orders for that linked customer
  row only.

Both endpoints use the existing server-side service-role client. The service
role key must remain on the CRM server and must never be sent to the browser.
The endpoints do not create rows in `crm_profiles` and do not grant staff roles.

## Database migration

The two migration files in this branch add a partial unique identity index,
manager-audited legacy linking, and one-time password recovery. They are not
applied to the hosted production database. Test on a disposable database,
inspect backup/restore readiness, and obtain explicit release approval first.

## Phone ownership limitation

Phone/password Auth without an OTP or another independent verification method
does not prove that the person controls the phone number. Therefore this API
never searches for or attaches an existing CRM customer by phone number.
It creates a separate customer card tied to the authenticated Auth user ID.
Merging that card with a legacy customer/order history requires a separately
verified ownership process; do not infer ownership from a matching phone
number alone.

## Safe rollout

1. Keep this pull request in Draft.
2. Review the migration against the target schema and take a database backup.
3. Apply it only to a separate test database first.
4. Configure a test website to use a disposable Supabase Auth project and this
   test CRM deployment.
5. Test missing/invalid tokens, two different Auth users, repeat profile calls,
   and order isolation (a user must never see another customer's orders).
6. Run the isolated unit tests for missing/invalid tokens, approved-registration
   gating, trusted phone sources, idempotent customer-card creation, and order
   isolation.
7. Run the disposable local Supabase integration workflow, including manager
   approval, cross-table legacy merge, and one-time password recovery.
8. Run a separate staging end-to-end test before production rollout.
9. Do not deploy to production or change hosted Auth provider settings as part
   of this branch.
