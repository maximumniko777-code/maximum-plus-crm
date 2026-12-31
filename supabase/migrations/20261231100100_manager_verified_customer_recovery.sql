-- Audited manager-assisted identity verification, legacy linking, and one-time password recovery.
-- Apply only through the reviewed CRM migration workflow; do not run against production before approval.

create table if not exists public.crm_customer_identity_audit (
    id uuid primary key default gen_random_uuid(),
    actor_user_id uuid references public.crm_profiles(user_id),
    customer_id uuid references public.crm_customers(id),
    auth_user_id uuid references auth.users(id),
    action text not null check (action in ('legacy_linked','password_reset_issued','password_reset_consumed','password_reset_completed')),
    verification_method text,
    evidence_reference text,
    details jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now()
);

create table if not exists public.crm_customer_password_resets (
    id uuid primary key default gen_random_uuid(),
    customer_id uuid not null references public.crm_customers(id) on delete cascade,
    auth_user_id uuid not null references auth.users(id) on delete cascade,
    token_hash text not null unique check (length(token_hash) = 64),
    issued_by uuid not null references public.crm_profiles(user_id),
    verification_method text not null,
    evidence_reference text not null,
    verification_notes text not null,
    expires_at timestamptz not null,
    used_at timestamptz,
    created_at timestamptz not null default now()
);

create index if not exists crm_customer_identity_audit_customer_created_idx
    on public.crm_customer_identity_audit(customer_id, created_at desc);
create index if not exists crm_customer_password_resets_auth_created_idx
    on public.crm_customer_password_resets(auth_user_id, created_at desc);

alter table public.crm_customers
    add column if not exists merged_into_customer_id uuid references public.crm_customers(id);
create index if not exists crm_customers_merged_into_idx
    on public.crm_customers(merged_into_customer_id)
    where merged_into_customer_id is not null;


alter table public.crm_customer_identity_audit enable row level security;
alter table public.crm_customer_password_resets enable row level security;
revoke all on public.crm_customer_identity_audit, public.crm_customer_password_resets from public, anon, authenticated;
grant all on public.crm_customer_identity_audit, public.crm_customer_password_resets to service_role;

create or replace function public.crm_link_legacy_customer(
    p_actor_user_id uuid,
    p_customer_id uuid,
    p_auth_user_id uuid,
    p_verification_method text,
    p_evidence_reference text,
    p_verification_notes text
) returns uuid
language plpgsql
security definer
set search_path = ''
as $$
declare
    v_legacy public.crm_customers;
    v_target_id uuid;
    v_orders_moved integer := 0;
    v_delivery_notes_moved integer := 0;
    v_registrations_moved integer := 0;
begin
    if not exists (
        select 1 from public.crm_profiles
        where user_id = p_actor_user_id and is_active = true
          and role::text in ('owner','admin','manager')
    ) then
        raise exception 'Active manager authorization required';
    end if;
    if coalesce(length(trim(p_verification_method)),0) < 3
       or coalesce(length(trim(p_evidence_reference)),0) < 3
       or coalesce(length(trim(p_verification_notes)),0) < 3 then
        raise exception 'Independent verification evidence is required';
    end if;
    if not exists (select 1 from auth.users where id = p_auth_user_id) then
        raise exception 'Auth user not found';
    end if;
    select * into v_legacy from public.crm_customers
      where id = p_customer_id and auth_user_id is null
        and merged_into_customer_id is null
      for update;
    if v_legacy.id is null then
        raise exception 'Legacy customer card missing, already linked, or already merged';
    end if;

    select id into v_target_id from public.crm_customers
      where auth_user_id = p_auth_user_id
      for update;

    if v_target_id is null then
        update public.crm_customers set auth_user_id = p_auth_user_id
          where id = p_customer_id and auth_user_id is null
            and merged_into_customer_id is null;
        if not found then
            raise exception 'Customer card was linked concurrently';
        end if;
        v_target_id := p_customer_id;
    else
        -- The customer may already have a new account card. Move history to it
        -- instead of creating a second card with the same Auth identity.
        update public.crm_orders
           set customer_id = v_target_id
         where customer_id = p_customer_id;
        get diagnostics v_orders_moved = row_count;

        update public.crm_delivery_notes
           set customer_id = v_target_id
         where customer_id = p_customer_id;
        get diagnostics v_delivery_notes_moved = row_count;

        update public.crm_customer_registrations
           set customer_id = v_target_id
         where customer_id = p_customer_id;
        get diagnostics v_registrations_moved = row_count;

        update public.crm_customers
           set full_name = case
                   when full_name = 'Клієнт MAXIMUM+' then v_legacy.full_name
                   else full_name
               end,
               email = case
                   when email like 'customer-%@accounts.maximum-plus.invalid'
                       then coalesce(nullif(v_legacy.email, ''), null)
                   else coalesce(nullif(email, ''), v_legacy.email)
               end,
               city = case when city = 'Миколаїв' then coalesce(nullif(v_legacy.city, ''), city) else city end,
               address = coalesce(nullif(address, ''), v_legacy.address),
               notes = nullif(concat_ws(E'\n', nullif(notes, ''), nullif(v_legacy.notes, '')), '')
         where id = v_target_id;

        update public.crm_customers
           set merged_into_customer_id = v_target_id
         where id = p_customer_id and auth_user_id is null
           and merged_into_customer_id is null;
        if not found then
            raise exception 'Legacy customer card was merged concurrently';
        end if;
    end if;

    insert into public.crm_customer_identity_audit(
        actor_user_id, customer_id, auth_user_id, action,
        verification_method, evidence_reference, details
    ) values (
        p_actor_user_id, v_target_id, p_auth_user_id, 'legacy_linked',
        left(trim(p_verification_method),40), left(trim(p_evidence_reference),160),
        jsonb_build_object(
            'legacy_customer_id', p_customer_id,
            'orders_moved', v_orders_moved,
            'delivery_notes_moved', v_delivery_notes_moved,
            'registrations_moved', v_registrations_moved,
            'verification_notes', left(trim(p_verification_notes),1000)
        )
    );
    return v_target_id;
end;
$$;

create or replace function public.crm_issue_customer_password_reset(
    p_actor_user_id uuid,
    p_auth_user_id uuid,
    p_token_hash text,
    p_verification_method text,
    p_evidence_reference text,
    p_verification_notes text
) returns uuid
language plpgsql
security definer
set search_path = ''
as $$
declare
    v_customer_id uuid;
    v_reset_id uuid;
begin
    if not exists (
        select 1 from public.crm_profiles
        where user_id = p_actor_user_id and is_active = true
          and role::text in ('owner','admin','manager')
    ) then
        raise exception 'Active manager authorization required';
    end if;
    if length(coalesce(p_token_hash,'')) <> 64
       or coalesce(length(trim(p_verification_method)),0) < 3
       or coalesce(length(trim(p_evidence_reference)),0) < 3
       or coalesce(length(trim(p_verification_notes)),0) < 3 then
        raise exception 'Valid reset hash and independent verification evidence are required';
    end if;
    select id into v_customer_id from public.crm_customers
      where auth_user_id = p_auth_user_id for update;
    if v_customer_id is null then
        raise exception 'Customer account is not linked to a CRM card';
    end if;

    update public.crm_customer_password_resets
       set used_at = now()
     where auth_user_id = p_auth_user_id and used_at is null;
    insert into public.crm_customer_password_resets(
        customer_id, auth_user_id, token_hash, issued_by,
        verification_method, evidence_reference, verification_notes, expires_at
    ) values (
        v_customer_id, p_auth_user_id, p_token_hash, p_actor_user_id,
        left(trim(p_verification_method),40), left(trim(p_evidence_reference),160),
        left(trim(p_verification_notes),1000), now() + interval '15 minutes'
    ) returning id into v_reset_id;

    insert into public.crm_customer_identity_audit(
        actor_user_id, customer_id, auth_user_id, action,
        verification_method, evidence_reference
    ) values (
        p_actor_user_id, v_customer_id, p_auth_user_id, 'password_reset_issued',
        left(trim(p_verification_method),40), left(trim(p_evidence_reference),160)
    );
    return v_reset_id;
end;
$$;

create or replace function public.crm_consume_customer_password_reset(p_token_hash text)
returns uuid
language plpgsql
security definer
set search_path = ''
as $$
declare
    v_reset public.crm_customer_password_resets;
begin
    select * into v_reset from public.crm_customer_password_resets
     where token_hash = p_token_hash and used_at is null and expires_at > now()
     for update;
    if not found then
        return null;
    end if;
    update public.crm_customer_password_resets set used_at = now() where id = v_reset.id;
    insert into public.crm_customer_identity_audit(
        customer_id, auth_user_id, action, details
    ) values (
        v_reset.customer_id, v_reset.auth_user_id, 'password_reset_consumed',
        jsonb_build_object('reset_id', v_reset.id)
    );
    return v_reset.auth_user_id;
end;
$$;

create or replace function public.crm_record_customer_password_reset_completed(p_auth_user_id uuid)
returns boolean
language plpgsql
security definer
set search_path = ''
as $$
declare
    v_customer_id uuid;
begin
    select id into v_customer_id from public.crm_customers
      where auth_user_id = p_auth_user_id;
    if v_customer_id is null then
        return false;
    end if;
    insert into public.crm_customer_identity_audit(
        customer_id, auth_user_id, action
    ) values (v_customer_id, p_auth_user_id, 'password_reset_completed');
    return true;
end;
$$;

revoke all on function public.crm_link_legacy_customer(uuid,uuid,uuid,text,text,text) from public, anon, authenticated;
revoke all on function public.crm_issue_customer_password_reset(uuid,uuid,text,text,text,text) from public, anon, authenticated;
revoke all on function public.crm_consume_customer_password_reset(text) from public, anon, authenticated;
revoke all on function public.crm_record_customer_password_reset_completed(uuid) from public, anon, authenticated;
grant execute on function public.crm_link_legacy_customer(uuid,uuid,uuid,text,text,text) to service_role;
grant execute on function public.crm_issue_customer_password_reset(uuid,uuid,text,text,text,text) to service_role;
grant execute on function public.crm_consume_customer_password_reset(text) to service_role;
grant execute on function public.crm_record_customer_password_reset_completed(uuid) to service_role;
