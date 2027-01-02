-- Add immutable lead status history and explicit links to existing CRM records.
begin;

alter table public.crm_leads
    add column if not exists customer_id uuid references public.crm_customers(id) on delete set null,
    add column if not exists order_id uuid references public.crm_orders(id) on delete set null;

create index if not exists crm_leads_customer_id_idx on public.crm_leads(customer_id);
create index if not exists crm_leads_order_id_idx on public.crm_leads(order_id);

create table if not exists public.crm_lead_status_history (
    id uuid primary key default gen_random_uuid(),
    lead_id uuid not null references public.crm_leads(id) on delete cascade,
    old_status text,
    new_status text not null,
    changed_by uuid references public.crm_profiles(user_id) on delete set null,
    changed_at timestamptz not null default now()
);

create index if not exists crm_lead_status_history_lead_changed_idx
    on public.crm_lead_status_history(lead_id, changed_at desc);

alter table public.crm_lead_status_history enable row level security;
revoke all on table public.crm_lead_status_history from public, anon, authenticated;
grant select on table public.crm_lead_status_history to service_role;

create or replace function public.log_crm_lead_status_change()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
begin
    if TG_OP = 'INSERT' then
        insert into public.crm_lead_status_history(lead_id, old_status, new_status, changed_by)
        values (new.id, null, new.status, new.reviewed_by);
    elsif new.status is distinct from old.status then
        insert into public.crm_lead_status_history(lead_id, old_status, new_status, changed_by)
        values (new.id, old.status, new.status, new.reviewed_by);
    end if;
    return new;
end;
$$;
revoke all on function public.log_crm_lead_status_change() from public, anon, authenticated;

drop trigger if exists crm_leads_status_history_after_insert on public.crm_leads;
create trigger crm_leads_status_history_after_insert
after insert on public.crm_leads
for each row execute function public.log_crm_lead_status_change();

drop trigger if exists crm_leads_status_history_after_update on public.crm_leads;
create trigger crm_leads_status_history_after_update
after update of status on public.crm_leads
for each row execute function public.log_crm_lead_status_change();

commit;
