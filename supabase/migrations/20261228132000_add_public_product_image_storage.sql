insert into storage.buckets (id,name,public,file_size_limit,allowed_mime_types)
values ('crm-product-images','crm-product-images',true,8388608,array['image/jpeg','image/png','image/webp'])
on conflict (id) do update set public=true,file_size_limit=excluded.file_size_limit,allowed_mime_types=excluded.allowed_mime_types;

create or replace function public.crm_confirm_supplier_import(
  p_import_id uuid,
  p_confirmed_by uuid
) returns jsonb
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_batch public.crm_supplier_imports;
  v_item public.crm_supplier_import_items;
  v_product_id uuid;
  v_created integer := 0;
  v_updated integer := 0;
  v_price numeric(14,2);
begin
  if not exists (
    select 1 from public.crm_profiles
    where user_id = p_confirmed_by and is_active = true
      and role::text in ('owner','manager')
  ) then
    raise exception 'Підтверджувати імпорт може лише активний власник або менеджер';
  end if;
  select * into v_batch from public.crm_supplier_imports
   where id = p_import_id for update;
  if not found then raise exception 'Імпорт не знайдено'; end if;
  if v_batch.status <> 'review' then raise exception 'Цей імпорт уже опрацьовано'; end if;
  if not exists (select 1 from public.crm_supplier_import_items where import_id=p_import_id) then
    raise exception 'В імпорті немає товарів';
  end if;
  for v_item in
    select * from public.crm_supplier_import_items
     where import_id=p_import_id and status='pending'
     order by line_no for update
  loop
    v_product_id := null;
    if nullif(btrim(v_item.sku),'') is not null then
      select id into v_product_id from public.crm_products
       where lower(btrim(sku)) = lower(btrim(v_item.sku))
       order by created_at limit 1 for update;
    end if;
    v_price := round(v_item.purchase_price * (1 + v_batch.markup_percent / 100), 2);
    if v_product_id is not null then
      update public.crm_products set
        name=v_item.name, barcode=v_item.barcode, category=v_item.category,
        description=v_item.description, purchase_price=v_item.purchase_price,
        price=v_price, supplier_name=v_batch.supplier_name,
        unit=coalesce(nullif(v_item.unit,''),'шт.'),
        image_url=coalesce(v_item.image_path,image_url),
        is_active=true, updated_at=now()
      where id=v_product_id;
      v_updated := v_updated + 1;
    else
      insert into public.crm_products (
        sku,name,barcode,category,description,purchase_price,price,
        supplier_name,unit,is_active,stock_quantity,min_stock,image_url
      ) values (
        v_item.sku,v_item.name,v_item.barcode,v_item.category,v_item.description,
        v_item.purchase_price,v_price,v_batch.supplier_name,
        coalesce(nullif(v_item.unit,''),'шт.'),true,0,0,v_item.image_path
      );
      v_created := v_created + 1;
    end if;
    update public.crm_supplier_import_items set status='imported' where id=v_item.id;
  end loop;
  update public.crm_supplier_imports set
    status='confirmed',confirmed_by=p_confirmed_by,confirmed_at=now()
   where id=p_import_id;
  return jsonb_build_object('ok',true,'created',v_created,'updated',v_updated,'stock_changed',false);
end;
$$;
revoke all on function public.crm_confirm_supplier_import(uuid,uuid) from public, anon, authenticated;
grant execute on function public.crm_confirm_supplier_import(uuid,uuid) to service_role;