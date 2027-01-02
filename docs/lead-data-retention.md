# MAXIMUM+ CRM lead-data retention

## Policy

Public website enquiries are kept in identifiable form for no longer than 12 months after the last recorded meaningful staff interaction. A status transition or a staff review timestamp/actor change updates `last_interaction_at`. Routine `updated_at` changes do not reset the retention clock.

## Automated processing

- Migration: `20270102170000_add_crm_lead_retention.sql`.
- Scheduler: `20270102171000_schedule_crm_lead_retention.sql`.
- Supabase Cron job: `maximum-plus-lead-retention-daily`.
- Schedule: daily at 03:17 database time.
- Batch size: 500 records per run; rerun the function to process additional batches.
- Function: `public.anonymize_expired_crm_leads(integer)`.
- Execution is restricted to the database owner used by the scheduled job; public, anon, and authenticated roles cannot execute it.

## What is anonymized

The function clears the submission UUID, name, phone, city, request details, UTM fields, and landing path. It also stamps `anonymized_at`. The row's internal UUID, source, status, creation/interaction timestamps, and consent version/timestamp remain for non-identifying operational and audit evidence. The staff inbox excludes anonymized rows, and the API refuses further status changes.

The function is idempotent and uses row locks with `SKIP LOCKED`, so overlapping runs do not process the same lead twice. It never deletes customer cards or orders. If a future CRM feature stores customer/order links on leads, that feature must clear those links during anonymization as well.

## Verification

The PostgreSQL test suite checks:
- records older than 12 months are anonymized;
- recent records remain identifiable;
- staff review resets the retention clock;
- anonymized records cannot be reviewed again;
- public client roles cannot execute the anonymization function.

The local Supabase integration workflow applies both migrations and verifies that the named Cron job exists. After an approved production rollout, inspect `cron.job` and `cron.job_run_details` in Supabase to confirm scheduling and successful runs. Do not enable or run the production job manually before the migration has been reviewed and approved.

## Operational note

The retention period is measured from recorded CRM staff review/status activity. If customer replies or other meaningful contact channels are added later, those events must update `last_interaction_at` before they can be treated as the last interaction under this policy.
