-- Only Auth users created by the trusted CRM registration service may
-- receive a customer card. raw_app_meta_data is server-controlled; unlike
-- raw_user_meta_data, customers cannot edit it through the public Auth API.
create or replace function private.create_crm_customer_for_auth_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $function$
declare
    v_full_name text;
    v_phone text;
begin
    if coalesce(new.raw_app_meta_data ->> 'account_type', '') <> 'customer' then
        return new;
    end if;

    v_full_name := nullif(trim(coalesce(new.raw_user_meta_data ->> 'full_name', '')), '');
    v_phone := nullif(trim(coalesce(new.raw_user_meta_data ->> 'phone', '')), '');

    if v_full_name is null or v_phone is null then
        raise exception 'Для реєстрації клієнта потрібні ім’я та номер телефону';
    end if;

    insert into public.crm_customers (full_name, phone, email, auth_user_id)
    values (v_full_name, v_phone, new.email, new.id)
    on conflict (auth_user_id) where auth_user_id is not null
    do update set
        full_name = excluded.full_name,
        phone = excluded.phone,
        email = excluded.email,
        updated_at = now();

    return new;
end;
$function$;
