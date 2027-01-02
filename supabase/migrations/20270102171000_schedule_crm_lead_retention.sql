-- Schedule daily, bounded anonymization of expired public enquiries.
-- Supabase-managed pg_cron runs this SQL as the migration owner (postgres).
begin;

create extension if not exists pg_cron with schema pg_catalog;

grant usage on schema cron to postgres;
grant all privileges on all tables in schema cron to postgres;

select cron.schedule(
    'maximum-plus-lead-retention-daily',
    '17 3 * * *',
    'select public.anonymize_expired_crm_leads(500);'
);

commit;
