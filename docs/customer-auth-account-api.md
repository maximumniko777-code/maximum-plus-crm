# Customer Auth account API

This change adds customer-only endpoints for the MAXIMUM+ website. It does not
change staff authentication or expose the staff `/api/customers` endpoints.

The automated unit tests use a fake database. A separate GitHub Actions job
starts a disposable local Supabase stack, enables phone Auth without SMS
confirmation, creates synthetic Auth users, applies the customer identity
migration to a test-only schema, and exercises the API with real local JWTs.
It never connects to a hosted Supabase project or production CRM data.

## Endpoints

- `POST /api/customer-account/profile`: validates the Supabase access token
  with Supabase Auth and creates/updates only the CRM customer row whose
  `auth_user_id` equals the authenticated Auth user ID.
- `GET /api/customer-account/orders`: returns orders for that linked customer
  row only.

Both endpoints use the existing server-side service-role client. The service
role key must remain on the CRM server and must never be sent to the browser.
The endpoints do not create rows in `crm_profiles` and do not grant staff roles.

## Database migration

Apply
`supabase/migrations/20261230000100_customer_auth_user_unique.sql`
to the intended Supabase database before deploying this API. It creates a
partial unique index so one Auth user can own at most one CRM customer card.
Existing customer rows with a NULL `auth_user_id` are not changed.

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
6. Run the isolated unit tests for missing/invalid tokens, Auth users without staff
   profiles, idempotent customer-card creation, missing phone claims, and order
   isolation.
7. Run the local Supabase integration workflow. It exercises phone/password sign-up,
   real JWT validation, repeat profile synchronization, and two-user order isolation.
8. Do not deploy to production or change hosted Auth provider settings as part
   of this pull request.
