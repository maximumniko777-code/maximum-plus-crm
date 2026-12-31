-- Keep the financial audit ledger append-only for application/service roles.
-- The table remains readable and insertable by the backend, but existing records
-- cannot be updated, deleted, or truncated through the service_role API.

begin;

revoke update, delete, truncate
  on table public.crm_audit_logs
  from public, anon, authenticated, service_role;

grant select, insert
  on table public.crm_audit_logs
  to service_role;

create or replace function public.crm_reject_audit_log_mutation()
returns trigger
language plpgsql
security invoker
set search_path = pg_catalog, public
as $$
begin
  raise exception using
    errcode = '55000',
    message = 'crm_audit_logs is append-only; existing audit records cannot be changed or removed';
  return null;
end;
$$;

drop trigger if exists crm_audit_logs_no_update_delete
  on public.crm_audit_logs;
create trigger crm_audit_logs_no_update_delete
  before update or delete on public.crm_audit_logs
  for each row execute function public.crm_reject_audit_log_mutation();

drop trigger if exists crm_audit_logs_no_truncate
  on public.crm_audit_logs;
create trigger crm_audit_logs_no_truncate
  before truncate on public.crm_audit_logs
  for each statement execute function public.crm_reject_audit_log_mutation();

revoke all on function public.crm_reject_audit_log_mutation()
  from public, anon, authenticated, service_role;

commit;
