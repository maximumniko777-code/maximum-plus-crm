-- MAXIMUM+ CRM: outgoing delivery notes
create table if not exists public.crm_delivery_notes (
  id uuid primary key default gen_random_uuid(),
  customer_id uuid references public.crm_customers(id) on delete set null,
  customer_name text not null,
  customer_phone text,
  customer_address text,
  invoice_number text,
  invoice_date date,
  total_amount numeric(14,2) not null default 0 check (total_amount >= 0),
  currency text not null default 'UAH',
  status text not null default 'review' check (status in ('draft','review','confirmed','rejected')),
  file_path text not null,
  original_filename text,
  mime_type text not null,
  ocr_text text,
  notes text,
  created_by uuid not null references public.crm_profiles(user_id),
  confirmed_by uuid references public.crm_profiles(user_id),
  confirmed_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create unique index if not exists crm_delivery_notes_customer_invoice_uidx
on public.crm_delivery_notes (
  coalesce(customer_id::text, ''),
  lower(coalesce(customer_name, '')),
  lower(invoice_number)
)
where invoice_number is not null and btrim(invoice_number) <> '';

create index if not exists crm_delivery_notes_created_at_idx
on public.crm_delivery_notes(created_at desc);

create table if not exists public.crm_delivery_note_items (
  id uuid primary key default gen_random_uuid(),
  delivery_note_id uuid not null references public.crm_delivery_notes(id) on delete cascade,
  line_no integer not null check (line_no > 0),
  product_id uuid references public.crm_products(id),
  product_name text not null,
  sku text,
  barcode text,
  quantity numeric(14,3) not null check (quantity > 0),
  unit text not null default 'шт.',
  unit_price numeric(14,2) not null default 0 check (unit_price >= 0),
  line_total numeric(14,2) not null default 0 check (line_total >= 0),
  created_at timestamptz not null default now(),
  unique(delivery_note_id, line_no)
);

create index if not exists crm_delivery_note_items_note_idx
on public.crm_delivery_note_items(delivery_note_id);

alter table public.crm_delivery_notes enable row level security;
alter table public.crm_delivery_note_items enable row level security;
revoke all on public.crm_delivery_notes from public, anon, authenticated;
revoke all on public.crm_delivery_note_items from public, anon, authenticated;
grant all on public.crm_delivery_notes to service_role;
grant all on public.crm_delivery_note_items to service_role;

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('crm-delivery-notes', 'crm-delivery-notes', false, 15728640,
        array['image/jpeg','image/png','image/webp','application/pdf'])
on conflict (id) do update
set public = false, file_size_limit = 15728640,
    allowed_mime_types = excluded.allowed_mime_types;

create or replace function public.crm_confirm_delivery_note(
  p_delivery_note_id uuid,
  p_confirmed_by uuid
) returns uuid
language plpgsql
set search_path = public
as $function$
declare
  v_note public.crm_delivery_notes;
  v_item public.crm_delivery_note_items;
  v_product public.crm_products;
  v_items_total numeric(14,2);
begin
  if not exists (
    select 1 from public.crm_profiles
    where user_id = p_confirmed_by
      and is_active = true
      and role::text in ('owner','manager')
  ) then
    raise exception 'Проводити видаткову накладну може лише активний власник або менеджер';
  end if;

  select * into v_note
  from public.crm_delivery_notes
  where id = p_delivery_note_id
  for update;

  if not found then
    raise exception 'Видаткову накладну не знайдено';
  end if;
  if v_note.status not in ('draft','review') then
    raise exception 'Цю видаткову накладну вже проведено або відхилено';
  end if;
  if coalesce(btrim(v_note.customer_name), '') = '' then
    raise exception 'Вкажіть одержувача перед проведенням';
  end if;
  if not exists (
    select 1 from public.crm_delivery_note_items
    where delivery_note_id = p_delivery_note_id
  ) then
    raise exception 'Додайте хоча б один товар до видаткової накладної';
  end if;

  select coalesce(sum(quantity * unit_price), 0)::numeric(14,2)
  into v_items_total
  from public.crm_delivery_note_items
  where delivery_note_id = p_delivery_note_id;

  if abs(v_note.total_amount - v_items_total) > 0.05 then
    raise exception 'Сума позицій (%) не збігається із сумою документа (%). Перевірте кількість, ціни та суму.',
      v_items_total, v_note.total_amount;
  end if;

  for v_item in
    select * from public.crm_delivery_note_items
    where delivery_note_id = p_delivery_note_id
    order by line_no
    for update
  loop
    if v_item.product_id is null then
      raise exception 'Не зіставлено товар у рядку %', v_item.line_no;
    end if;
    if v_item.quantity <> trunc(v_item.quantity) then
      raise exception 'Кількість у рядку % має бути цілим числом: складський облік ведеться в цілих одиницях',
        v_item.line_no;
    end if;

    select * into v_product
    from public.crm_products
    where id = v_item.product_id and is_active = true
    for update;

    if not found then
      raise exception 'Товар у рядку % не знайдено або він неактивний', v_item.line_no;
    end if;
    if v_product.stock_quantity < v_item.quantity::integer then
      raise exception 'Недостатньо залишку товару "%". Доступно: %, потрібно: %',
        v_product.name, v_product.stock_quantity, v_item.quantity::integer;
    end if;

    update public.crm_products
    set stock_quantity = stock_quantity - v_item.quantity::integer,
        updated_at = now()
    where id = v_item.product_id;

    insert into public.crm_stock_movements (
      product_id, movement_type, quantity_delta, unit_cost, reference, notes, created_by
    ) values (
      v_item.product_id, 'sale', -v_item.quantity::integer, v_product.purchase_price,
      coalesce(v_note.invoice_number, p_delivery_note_id::text),
      'Видаткова накладна ' || coalesce(v_note.invoice_number, p_delivery_note_id::text)
        || '; одержувач: ' || v_note.customer_name
        || '; рядок: ' || v_item.line_no,
      p_confirmed_by
    );
  end loop;

  update public.crm_delivery_notes
  set status = 'confirmed',
      confirmed_by = p_confirmed_by,
      confirmed_at = now(),
      updated_at = now()
  where id = p_delivery_note_id;

  insert into public.crm_audit_logs(actor_user_id, action, entity_type, entity_id, details)
  values (
    p_confirmed_by,
    'confirm',
    'delivery_note',
    p_delivery_note_id,
    jsonb_build_object(
      'customer_name', v_note.customer_name,
      'invoice_number', v_note.invoice_number,
      'items_total', v_items_total
    )
  );

  return p_delivery_note_id;
end;
$function$;

revoke all on function public.crm_confirm_delivery_note(uuid, uuid) from public, anon, authenticated;
grant execute on function public.crm_confirm_delivery_note(uuid, uuid) to service_role;
