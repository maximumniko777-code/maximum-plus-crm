-- Ensure the retention job also severs optional links to customer/order records.
begin;

-- CRM record linkage is a meaningful staff interaction and resets retention.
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
           or new.customer_id is distinct from old.customer_id
           or new.order_id is distinct from old.order_id
       ) then
        raise exception 'Anonymized lead records cannot be reviewed or linked again';
    end if;

    if old.anonymized_at is null
       and new.anonymized_at is null
       and (
           new.status is distinct from old.status
           or new.reviewed_at is distinct from old.reviewed_at
           or new.reviewed_by is distinct from old.reviewed_by
           or new.customer_id is distinct from old.customer_id
           or new.order_id is distinct from old.order_id
       ) then
        new.last_interaction_at := statement_timestamp();
    end if;

    return new;
end;
$$;

revoke all on function public.touch_crm_lead_interaction() from public, anon, authenticated;

drop trigger if exists crm_leads_touch_interaction_before_update on public.crm_leads;
create trigger crm_leads_touch_interaction_before_update
before update of status, reviewed_at, reviewed_by, customer_id, order_id on public.crm_leads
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
        customer_id = null,
        order_id = null,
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
