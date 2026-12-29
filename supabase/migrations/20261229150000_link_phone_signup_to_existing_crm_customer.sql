-- Safe CRM handling for native Supabase phone/password signups.
-- This migration is prepared on a feature branch only; do not apply to production
-- until reviewed and explicitly approved.

begin;

create or replace function private.create_crm_customer_for_auth_user()
returns trigger
language plpgsql
security definer
set search_path to ''
as $function$
declare
  v_full_name text;
  v_phone text;
  v_phone_digits text;
  v_match_count integer;
  v_unlinked_count integer;
  v_customer_id uuid;
  v_phone_verified boolean;
begin
  v_full_name := nullif(trim(coalesce(new.raw_user_meta_data ->> 'full_name', '')), '');
  v_phone := nullif(trim(coalesce(new.phone, new.raw_user_meta_data ->> 'phone', '')), '');
  v_phone_verified := new.phone_confirmed_at is not null;

  if v_full_name is null or v_phone is null then
    raise exception 'Для реєстрації потрібні ім’я та номер телефону';
  end if;

  v_phone_digits := pg_catalog.regexp_replace(v_phone, '[^0-9]', '', 'g');
  if v_phone_digits = '' then
    raise exception 'Некоректний номер телефону';
  end if;

  -- Serialize signups for the same normalized phone to avoid duplicate CRM cards.
  perform pg_catalog.pg_advisory_xact_lock(
    pg_catalog.hashtextextended('crm_customers_phone:' || v_phone_digits, 0)
  );

  select
    count(*)::integer,
    count(*) filter (where auth_user_id is null)::integer,
    (pg_catalog.array_agg(id))[1]
  into v_match_count, v_unlinked_count, v_customer_id
  from public.crm_customers
  where pg_catalog.regexp_replace(phone, '[^0-9]', '', 'g') = v_phone_digits;

  if v_match_count > 1 then
    raise exception 'Знайдено кілька карток CRM з таким номером. Потрібна ручна перевірка.';
  elsif v_match_count = 1 and not v_phone_verified then
    -- Never let an unverified phone claim an existing CRM customer.
    raise exception 'Цей номер уже є в CRM. Для безпечної прив’язки потрібне підтвердження особи через менеджера.';
  elsif v_match_count = 1 and v_unlinked_count = 0 then
    raise exception 'Цей номер уже прив’язаний до іншого облікового запису. Зверніться до менеджера.';
  elsif v_match_count = 1 then
    update public.crm_customers
    set
      full_name = v_full_name,
      phone = v_phone,
      email = new.email,
      auth_user_id = new.id,
      updated_at = pg_catalog.now()
    where id = v_customer_id
      and auth_user_id is null;

    if not found then
      raise exception 'Не вдалося безпечно прив’язати картку CRM. Спробуйте пізніше.';
    end if;
  else
    insert into public.crm_customers (full_name, phone, email, auth_user_id, notes)
    values (
      v_full_name,
      v_phone,
      new.email,
      new.id,
      case when v_phone_verified then null
           else 'Номер телефону не підтверджений; потрібна перевірка менеджером перед зміною даних акаунта.'
      end
    )
    on conflict (auth_user_id) where auth_user_id is not null
    do update set
      full_name = excluded.full_name,
      phone = excluded.phone,
      email = excluded.email,
      updated_at = pg_catalog.now();
  end if;

  return new;
end;
$function$;

commit;
