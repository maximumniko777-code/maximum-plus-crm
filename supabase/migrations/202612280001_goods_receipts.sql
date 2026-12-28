create table if not exists public.crm_goods_receipts (
  id uuid primary key default gen_random_uuid(),
  supplier_name text not null,
  document_number text,
  document_date date,
  total_amount numeric(14,2) not null default 0 check (total_amount >= 0),
  status text not null default 'draft' check (status in ('draft','pending','approved','rejected')),
  file_path text,
  original_filename text,
  ocr_text text,
  notes text,
  created_by uuid not null references public.crm_profiles(user_id),
  approved_by uuid references public.crm_profiles(user_id),
  approved_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create table if not exists public.crm_goods_receipt_items (
  id uuid primary key default gen_random_uuid(),
  receipt_id uuid not null references public.crm_goods_receipts(id) on delete cascade,
  product_id uuid references public.crm_products(id),
  product_name text not null,
  sku text,
  quantity integer not null check (quantity > 0),
  unit text not null default 'шт.',
  unit_cost numeric(14,2) not null check (unit_cost >= 0),
  line_total numeric(14,2) generated always as (quantity::numeric * unit_cost) stored,
  created_at timestamptz not null default now()
);
create index if not exists crm_goods_receipts_created_at_idx on public.crm_goods_receipts(created_at desc);
create index if not exists crm_goods_receipt_items_receipt_id_idx on public.crm_goods_receipt_items(receipt_id);
alter table public.crm_goods_receipts enable row level security;
alter table public.crm_goods_receipt_items enable row level security;
insert into storage.buckets (id,name,public,file_size_limit,allowed_mime_types)
values ('goods-receipts','goods-receipts',false,15728640,array['image/jpeg','image/png','image/webp','application/pdf'])
on conflict (id) do nothing;

create or replace function public.crm_approve_goods_receipt(p_receipt_id uuid, p_approved_by uuid)
returns jsonb
language plpgsql
security invoker
set search_path = public
as $$
declare
  r public.crm_goods_receipts%rowtype;
  i record;
  v_count integer := 0;
begin
  select * into r from public.crm_goods_receipts where id = p_receipt_id for update;
  if not found then raise exception 'Накладну не знайдено'; end if;
  if r.status <> 'pending' then raise exception 'Підтвердити можна лише накладну зі статусом «Очікує підтвердження»'; end if;
  if not exists (select 1 from public.crm_goods_receipt_items where receipt_id = p_receipt_id) then
    raise exception 'У накладній немає товарних позицій';
  end if;
  if exists (select 1 from public.crm_goods_receipt_items where receipt_id = p_receipt_id and product_id is null) then
    raise exception 'Спочатку зіставте кожну позицію накладної з товаром у CRM';
  end if;
  for i in select * from public.crm_goods_receipt_items where receipt_id = p_receipt_id order by created_at
  loop
    update public.crm_products
       set stock_quantity = stock_quantity + i.quantity,
           purchase_price = i.unit_cost,
           supplier_name = r.supplier_name,
           updated_at = now()
     where id = i.product_id and is_active = true;
    if not found then raise exception 'Товар % не знайдено або він неактивний', i.product_name; end if;
    insert into public.crm_stock_movements(product_id,movement_type,quantity_delta,unit_cost,reference,notes,created_by)
    values(i.product_id,'receipt',i.quantity,i.unit_cost,
      coalesce(r.document_number,'Накладна '||left(r.id::text,8)),
      'Оприбуткування з накладної постачальника: '||r.supplier_name,p_approved_by);
    v_count := v_count + 1;
  end loop;
  update public.crm_goods_receipts
     set status='approved', approved_by=p_approved_by, approved_at=now(), updated_at=now()
   where id=p_receipt_id;
  insert into public.crm_audit_logs(actor_user_id,action,entity_type,entity_id,details)
  values(p_approved_by,'approve','goods_receipt',p_receipt_id,
    jsonb_build_object('supplier',r.supplier_name,'document_number',r.document_number,'items_count',v_count));
  return jsonb_build_object('ok',true,'receipt_id',p_receipt_id,'items_count',v_count);
end;
$$;
