-- Anonymize expired public enquiries while retaining non-identifying funnel evidence.
begin;

alter table public.crm_leads
    add column if not exists last_interaction_at timestamptz,
    add column if not exists anonymized_at timestamptz;

-- Existing rows start their retention clock at the last recorded review, or creation.
update public.crm_leads
set last_interaction_at = coalesce(reviewed_at, created_at, now())
where last_interaction_at is null;

alter table public.crm_leads
    alter column last_interaction_at set default now(),
    alter column last_interaction_at set not null;

alter table public.crm_leads
    alter column submission_id drop not null,
    alter column full_name drop not null,
    alter column phone drop not null,
    alter column city drop not null,
    alter column request_details drop not null;

create index if not exists crm_leads_retention_due_idx
    on public.crm_leads(last_interaction_at)
    where anonymized_at is null;

create or replace function public.touch_crm_lead_interaction()
returns trigger
language plpgsql
set search_path = pg_catalog, public
as $$
begin
    if old.anonymized_at is not null
       and (
           new.status is distinct from old.status
           or new.reviewed_at is distinct from old.reviewed_at
           or new.reviewed_by is distinct from old.reviewed_by
       ) then
        raise exception 'Anonymized lead records cannot be reviewed again';
    end if;

    if old.anonymized_at is null
       and (
           new.status is distinct from old.status
           or new.reviewed_at is distinct from old.reviewed_at
           or new.reviewed_by is distinct from old.reviewed_by
       ) then
        new.last_interaction_at := statement_timestamp();
    end if;

    return new;
end;
$$;

revoke all on function public.touch_crm_lead_interaction() from public, anon, authenticated;

drop trigger if exists crm_leads_touch_interaction_before_update on public.crm_leads;
create trigger crm_leads_touch_interaction_before_update
before update of status, reviewed_at, reviewed_by on public.crm_leads
for each row execute function public.touch_crm_lead_interaction();

create or replace function public.anonymize_expired_crm_leads(p_batch_size integer default 500)
returns integer
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
    v_anonymized_count integer;
begin
    if p_batch_size < 1 or p_batch_size > 5000 then
        raise exception 'p_batch_size must be between 1 and 5000';
    end if;

    with expired_leads as (
        select id
        from public.crm_leads
        where anonymized_at is null
          and last_interaction_at <= statement_timestamp() - interval '12 months'
        order by last_interaction_at, id
        limit p_batch_size
        for update skip locked
    )
    update public.crm_leads as lead
    set submission_id = null,
        full_name = null,
        phone = null,
        city = null,
        request_details = null,
        utm_source = null,
        utm_medium = null,
        utm_campaign = null,
        utm_content = null,
        utm_term = null,
        landing_path = null,
        anonymized_at = statement_timestamp()
    from expired_leads
    where lead.id = expired_leads.id;

    get diagnostics v_anonymized_count = row_count;
    return v_anonymized_count;
end;
$$;

revoke all on function public.anonymize_expired_crm_leads(integer) from public, anon, authenticated;
grant execute on function public.anonymize_expired_crm_leads(integer) to postgres;

commit;
