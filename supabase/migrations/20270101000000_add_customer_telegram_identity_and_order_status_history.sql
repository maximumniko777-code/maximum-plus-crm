-- Structured Telegram identity and append-only order status history.
-- Safe to apply after the CRM code is deployed; this migration does not alter order amounts.

begin;

alter table public.crm_customers
  add column if not exists telegram_user_id text,
  add column if not exists telegram_username text;

-- Backfill only unambiguous IDs; duplicate legacy identities remain for manual review.
with extracted as (
  select distinct on (customer_id)
    customer_id,
    substring(description from 'Telegram ID: ([0-9]+)') as telegram_user_id
  from public.crm_orders
  where source = 'telegram'
    and description ~ 'Telegram ID: [0-9]+'
  order by customer_id, created_at desc
),
unambiguous as (
  select telegram_user_id
  from extracted
  group by telegram_user_id
  having count(*) = 1
)
update public.crm_customers c
set telegram_user_id = e.telegram_user_id
from extracted e
join unambiguous u on u.telegram_user_id = e.telegram_user_id
where c.id = e.customer_id
  and c.telegram_user_id is null;

create unique index if not exists crm_customers_telegram_user_id_unique_idx
  on public.crm_customers (telegram_user_id)
  where telegram_user_id is not null;

create table if not exists public.crm_order_status_history (
  id bigint generated always as identity primary key,
  order_id uuid not null references public.crm_orders(id) on delete restrict,
  previous_status public.crm_order_status,
  new_status public.crm_order_status not null,
  changed_by uuid references public.crm_profiles(user_id) on delete set null,
  changed_at timestamptz not null default now(),
  source text not null default 'crm',
  details jsonb not null default '{}'::jsonb
);

create index if not exists crm_order_status_history_order_time_idx
  on public.crm_order_status_history (order_id, changed_at, id);

alter table public.crm_order_status_history enable row level security;
revoke all on table public.crm_order_status_history from public, anon, authenticated;
grant select, insert on table public.crm_order_status_history to service_role;
grant usage, select on sequence public.crm_order_status_history_id_seq to service_role;

-- Preserve a baseline status event for orders created before this migration.
insert into public.crm_order_status_history
  (order_id, previous_status, new_status, changed_at, source, details)
select
  o.id, null, o.status, o.created_at, o.source,
  jsonb_build_object('event', 'baseline', 'order_number', o.order_number)
from public.crm_orders o
where not exists (
  select 1
  from public.crm_order_status_history h
  where h.order_id = o.id
);

create or replace function public.crm_record_order_status_history()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
  v_actor_id uuid;
begin
  v_actor_id := nullif(current_setting('app.crm_actor_user_id', true), '')::uuid;
  if tg_op = 'INSERT' then
    insert into public.crm_order_status_history
      (order_id, previous_status, new_status, changed_by, changed_at, source, details)
    values (
      new.id, null, new.status, v_actor_id, coalesce(new.created_at, now()), new.source,
      jsonb_build_object('event', 'created', 'order_number', new.order_number)
    );
    return new;
  end if;

  if new.status is distinct from old.status then
    insert into public.crm_order_status_history
      (order_id, previous_status, new_status, changed_by, changed_at, source, details)
    values (
      new.id, old.status, new.status, v_actor_id, now(), new.source,
      jsonb_build_object('event', 'status_changed', 'order_number', new.order_number)
    );
  end if;
  return new;
end;
$$;

drop trigger if exists crm_orders_record_status_history on public.crm_orders;
create trigger crm_orders_record_status_history
  after insert or update of status on public.crm_orders
  for each row execute function public.crm_record_order_status_history();

revoke all on function public.crm_record_order_status_history()
  from public, anon, authenticated;


create or replace function public.crm_update_order_status(
  p_order_id uuid,
  p_status public.crm_order_status,
  p_actor_user_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public
as $$
declare
  v_order public.crm_orders;
begin
  perform set_config('app.crm_actor_user_id', p_actor_user_id::text, true);
  update public.crm_orders
  set status = p_status, updated_at = now()
  where id = p_order_id
  returning * into v_order;

  if not found then
    raise exception using errcode = 'P0002', message = 'Order not found';
  end if;

  return to_jsonb(v_order);
end;
$$;

revoke all on function public.crm_update_order_status(uuid, public.crm_order_status, uuid)
  from public, anon, authenticated;
grant execute on function public.crm_update_order_status(uuid, public.crm_order_status, uuid)
  to service_role;

commit;
