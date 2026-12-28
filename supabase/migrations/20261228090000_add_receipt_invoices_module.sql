-- MAXIMUM+ CRM: supplier invoice intake from mobile photos.
-- Existing CRM tables and stock functions remain unchanged.
create table if not exists public.crm_receipts (
  id uuid primary key default gen_random_uuid(),
  supplier_name text not null default 'Не визначено',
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

create table if not exists public.crm_receipt_items (
  id uuid primary key default gen_random_uuid(),
  receipt_id uuid not null references public.crm_receipts(id) on delete cascade,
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
  unique (receipt_id, line_no)
);

create index if not exists idx_crm_receipts_created_at on public.crm_receipts(created_at desc);
create index if not exists idx_crm_receipts_status on public.crm_receipts(status);
create unique index if not exists crm_receipts_supplier_invoice_uidx
  on public.crm_receipts (lower(btrim(supplier_name)), lower(btrim(invoice_number)))
  where invoice_number is not null and btrim(invoice_number) <> '';
create index if not exists idx_crm_receipt_items_receipt on public.crm_receipt_items(receipt_id);
create index if not exists idx_crm_receipt_items_product on public.crm_receipt_items(product_id);

alter table public.crm_receipts enable row level security;
alter table public.crm_receipt_items enable row level security;

-- Documents are private. Only the Render backend uses the service-role key.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('crm-receipts', 'crm-receipts', false, 15728640, array['image/jpeg','image/png','image/webp','application/pdf'])
on conflict (id) do update set
  public = false,
  file_size_limit = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;

create or replace function public.crm_confirm_receipt(
  p_receipt_id uuid,
  p_confirmed_by uuid
)
returns uuid
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_receipt public.crm_receipts;
  v_item public.crm_receipt_items;
  v_product public.crm_products;
  v_items_total numeric(14,2);
begin
  if not exists (
    select 1 from public.crm_profiles
    where user_id = p_confirmed_by
      and is_active = true
      and role::text in ('owner','manager')
  ) then
    raise exception 'Підтверджувати прихід може лише активний власник або менеджер';
  end if;

  select * into v_receipt
  from public.crm_receipts
  where id = p_receipt_id
  for update;

  if not found then
    raise exception 'Накладну не знайдено';
  end if;
  if v_receipt.status not in ('draft','review') then
    raise exception 'Цю накладну вже проведено або відхилено';
  end if;
  if coalesce(trim(v_receipt.supplier_name), '') = '' or v_receipt.supplier_name = 'Не визначено' then
    raise exception 'Вкажіть постачальника перед проведенням';
  end if;
  if not exists (select 1 from public.crm_receipt_items where receipt_id = p_receipt_id) then
    raise exception 'Додайте хоча б один товар до накладної';
  end if;

  select coalesce(sum(quantity * unit_price), 0)::numeric(14,2)
    into v_items_total
    from public.crm_receipt_items
   where receipt_id = p_receipt_id;
  if v_receipt.total_amount > 0 and abs(v_receipt.total_amount - v_items_total) > 0.05 then
    raise exception 'Сума позицій (%) не збігається із сумою накладної (%). Перевірте кількість, ціни та суму документа.', v_items_total, v_receipt.total_amount;
  end if;

  for v_item in
    select * from public.crm_receipt_items
    where receipt_id = p_receipt_id
    order by line_no
    for update
  loop
    if v_item.product_id is null then
      raise exception 'Не зіставлено товар у рядку %', v_item.line_no;
    end if;
    if v_item.quantity <> trunc(v_item.quantity) then
      raise exception 'Кількість у рядку % має бути ціле число: чинний складський облік зберігає штуки цілими числами', v_item.line_no;
    end if;
    select * into v_product from public.crm_products
    where id = v_item.product_id and is_active = true
    for update;
    if not found then
      raise exception 'Товар у рядку % не знайдено або він неактивний', v_item.line_no;
    end if;

    update public.crm_products
      set stock_quantity = stock_quantity + v_item.quantity::integer,
          purchase_price = v_item.unit_price,
          supplier_name = v_receipt.supplier_name,
          updated_at = now()
      where id = v_item.product_id;

    insert into public.crm_stock_movements (
      product_id, movement_type, quantity_delta, unit_cost, reference, notes, created_by
    ) values (
      v_item.product_id, 'receipt', v_item.quantity::integer, v_item.unit_price,
      coalesce(v_receipt.invoice_number, p_receipt_id::text),
      'Прихідна накладна ' || coalesce(v_receipt.invoice_number, p_receipt_id::text)
        || '; постачальник: ' || v_receipt.supplier_name
        || '; рядок: ' || v_item.line_no,
      p_confirmed_by
    );
  end loop;

  update public.crm_receipts
    set status = 'confirmed',
        confirmed_by = p_confirmed_by,
        confirmed_at = now(),
        updated_at = now()
    where id = p_receipt_id;

  insert into public.crm_audit_logs(actor_user_id, action, entity_type, entity_id, details)
  values (
    p_confirmed_by,
    'confirm',
    'receipt',
    p_receipt_id,
    jsonb_build_object(
      'supplier_name', v_receipt.supplier_name,
      'invoice_number', v_receipt.invoice_number,
      'items_total', v_items_total
    )
  );

  return p_receipt_id;
end;
$;

revoke all on function public.crm_confirm_receipt(uuid, uuid) from public, anon, authenticated;
grant execute on function public.crm_confirm_receipt(uuid, uuid) to service_role;
