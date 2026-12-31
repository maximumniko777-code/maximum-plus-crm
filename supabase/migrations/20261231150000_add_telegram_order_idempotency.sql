create table if not exists public.crm_telegram_order_events (
    telegram_update_id bigint primary key check (telegram_update_id > 0),
    telegram_user_id text,
    order_id uuid references public.crm_orders(id) on delete set null,
    created_at timestamptz not null default now()
);

create index if not exists crm_telegram_order_events_order_id_idx
    on public.crm_telegram_order_events(order_id);

alter table public.crm_telegram_order_events enable row level security;

revoke all on table public.crm_telegram_order_events from public, anon, authenticated;
grant all on table public.crm_telegram_order_events to service_role;

create or replace function public.crm_create_telegram_order(
    p_telegram_update_id bigint,
    p_telegram_user_id text,
    p_full_name text,
    p_phone text,
    p_city text,
    p_address text,
    p_description text
)
returns table (
    order_id uuid,
    order_number bigint,
    customer_id uuid,
    already_processed boolean
)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
    v_phone_digits text := regexp_replace(coalesce(p_phone, ''), '[^0-9]', '', 'g');
    v_customer_id uuid;
    v_order_id uuid;
    v_order_number bigint;
begin
    if p_telegram_update_id is null or p_telegram_update_id <= 0 then
        raise exception using errcode = '22023', message = 'Invalid Telegram update ID';
    end if;

    if length(v_phone_digits) < 7 or length(v_phone_digits) > 15 then
        raise exception using errcode = '22023', message = 'Invalid Telegram customer phone';
    end if;

    if length(trim(coalesce(p_full_name, ''))) < 2 then
        raise exception using errcode = '22023', message = 'Invalid Telegram customer name';
    end if;

    insert into public.crm_telegram_order_events (
        telegram_update_id,
        telegram_user_id
    )
    values (
        p_telegram_update_id,
        nullif(left(trim(coalesce(p_telegram_user_id, '')), 40), '')
    )
    on conflict (telegram_update_id) do nothing;

    if not found then
        select e.order_id, o.order_number, o.customer_id
          into v_order_id, v_order_number, v_customer_id
          from public.crm_telegram_order_events e
          left join public.crm_orders o on o.id = e.order_id
         where e.telegram_update_id = p_telegram_update_id;

        if v_order_id is null or v_order_number is null or v_customer_id is null then
            raise exception using
                errcode = '55000',
                message = 'Telegram update was recorded without a completed order';
        end if;

        return query
        select v_order_id, v_order_number, v_customer_id, true;
        return;
    end if;

    -- Serialize new orders for the same normalized phone so concurrent requests
    -- cannot create duplicate customer cards with different phone formatting.
    perform pg_catalog.pg_advisory_xact_lock(
        pg_catalog.hashtextextended(v_phone_digits, 0)
    );

    select c.id
      into v_customer_id
      from public.crm_customers c
     where regexp_replace(coalesce(c.phone, ''), '[^0-9]', '', 'g') = v_phone_digits
       and c.merged_into_customer_id is null
     order by c.created_at asc
     limit 1;

    if v_customer_id is null then
        insert into public.crm_customers (
            full_name,
            phone,
            city,
            address,
            notes
        )
        values (
            left(trim(p_full_name), 120),
            left(trim(p_phone), 40),
            left(trim(coalesce(p_city, 'Миколаїв')), 100),
            nullif(left(trim(coalesce(p_address, '')), 500), ''),
            'Джерело: Telegram'
        )
        returning id into v_customer_id;
    end if;

    insert into public.crm_orders as inserted_order (
        customer_id,
        source,
        description,
        total_amount
    )
    values (
        v_customer_id,
        'telegram',
        coalesce(p_description, ''),
        0
    )
    returning inserted_order.id, inserted_order.order_number
         into v_order_id, v_order_number;

    update public.crm_telegram_order_events
       set order_id = v_order_id
     where telegram_update_id = p_telegram_update_id;

    return query
    select v_order_id, v_order_number, v_customer_id, false;
end;
$$;

revoke all on function public.crm_create_telegram_order(bigint, text, text, text, text, text, text)
    from public, anon, authenticated;
grant execute on function public.crm_create_telegram_order(bigint, text, text, text, text, text, text)
    to service_role;
