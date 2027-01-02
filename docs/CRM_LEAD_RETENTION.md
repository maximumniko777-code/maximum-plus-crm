# MAXIMUM+ CRM lead retention

## Policy implemented

- A website lead is stored separately from customer cards and orders.
- The retention clock starts at submission (`last_interaction_at` default).
- A staff review/status update refreshes `last_interaction_at`. The CRM status endpoint also records `reviewed_at` and `reviewed_by`, including when the selected status is unchanged.
- After 12 months without a later CRM-recorded interaction, a daily Supabase Cron job anonymizes the lead in bounded batches of 500.
- Staff must record a follow-up in the CRM when a customer contacts MAXIMUM+ again by phone or another channel; otherwise the database cannot know that an offline interaction occurred.
- Anonymization clears submission UUID, name, phone, city, request text, UTM values, and landing path. It preserves only the lead row's random internal ID, generic source/status, consent timestamp/version, review metadata, creation/update timestamps, and anonymization timestamp for minimal non-identifying audit/funnel evidence.
- Anonymized leads are hidden from the inbox and cannot be reviewed or converted.

## Operational checks

After the migration is applied in an approved environment:

```sql
select jobid, jobname, schedule, command, active
from cron.job
where jobname = 'maximum-plus-lead-retention-daily';

select jobid, status, start_time, end_time, return_message
from cron.job_run_details
where jobid = (
  select jobid from cron.job
  where jobname = 'maximum-plus-lead-retention-daily'
)
order by start_time desc
limit 10;

select count(*) as pending_expired_leads
from public.crm_leads
where anonymized_at is null
  and last_interaction_at <= now() - interval '12 months';
```

The function is intentionally limited to 1–5000 rows per call and the scheduled job processes at most 500 rows per run. Repeated daily runs drain larger backlogs without a single long-running update. `FOR UPDATE SKIP LOCKED` avoids competing workers processing the same rows.

## Release gates

1. Apply migrations only to a disposable local Supabase stack in CI first.
2. Confirm PostgreSQL retention tests, local Supabase integration tests, RLS checks, and cron job registration all pass.
3. Review the policy wording and confirm the organization can consistently record offline customer follow-ups.
4. Before Production rollout, take/verify a restorable database backup and obtain explicit owner approval for the migration and scheduled job.
5. After an approved rollout, inspect `cron.job` and `cron.job_run_details`; do not infer success merely because the job exists.

No production migration or deployment is performed by this change.
