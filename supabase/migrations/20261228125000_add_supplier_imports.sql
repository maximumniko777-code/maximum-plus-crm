-- MAXIMUM+ CRM supplier catalog import. Does not alter inventory quantities.
create table if not exists public.crm_supplier_imports (
  id uuid primary key default gen_random_uuid(),
  supplier_name text not null,
  source_filename text not null,
  markup_percent numeric(7,2) not null default 25 check (markup_percent between 0 and 500),
  status text not null default 'review' check (status in ('review','confirmed','rejected')),
  total_rows integer not null default 0 check (total_rows >= 0),
  created_by uuid not null references public.crm_profiles(user_id),
  confirmed_by uuid references public.crm_profiles(user_id),
  confirmed_at timestamptz,
  created_at timestamptz not null default now()
);
create table if not exists public.crm_supplier_import_items (
  id uuid primary key default gen_random_uuid(),
  import_id uuid not null references public.crm_supplier_imports(id) on delete cascade,
  line_no integer not null check (line_no > 0),
  sku text,
  name text not null,
  category text,
  barcode text,
  purchase_price numeric(14,2) not null check (purchase_price >= 0),
  description text,
  unit text not null default 'шт.',
  image_path text,
  status text not null default 'pending' check (status in ('pending','imported','skipped')),
  created_at timestamptz not null default now()
);
create index if not exists idx_crm_supplier_imports_created on public.crm_supplier_imports(created_at desc);
create index if not exists idx_crm_supplier_import_items_import on public.crm_supplier_import_items(import_id,line_no);
create index if not exists idx_crm_supplier_import_items_sku on public.crm_supplier_import_items(sku);
alter table public.crm_supplier_imports enable row level security;
alter table public.crm_supplier_import_items enable row level security;
insert into storage.buckets (id,name,public,file_size_limit,allowed_mime_types)
values ('crm-supplier-imports','crm-supplier-imports',false,41943040,
 array['text/csv','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','application/vnd.ms-excel','application/zip','application/octet-stream','image/jpeg','image/png','image/webp'])
on conflict (id) do update set public=false,file_size_limit=excluded.file_size_limit,allowed_mime_types=excluded.allowed_mime_types;
