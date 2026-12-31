alter type public.crm_role add value if not exists 'accountant';\n\n-- MAXIMUM+ accounting module: configurable bookkeeping and tax estimates.
-- Apply only after reviewing this migration in the feature PR. It is not run automatically.

create table if not exists public.crm_accounting_settings (
  id smallint primary key default 1 check (id = 1),
  tax_regime text not null default 'not_configured'
    check (tax_regime in ('not_configured','general','single_tax')),
  vat_registered boolean not null default false,
  vat_rate numeric(7,4) not null default 0 check (vat_rate between 0 and 100),
  vat_prices_include_tax boolean not null default true,
  single_tax_rate numeric(7,4) not null default 0 check (single_tax_rate between 0 and 100),
  income_tax_rate numeric(7,4) not null default 0 check (income_tax_rate between 0 and 100),
  currency text not null default 'UAH' check (currency = 'UAH'),
  notes text,
  updated_by uuid references public.crm_profiles(user_id),
  updated_at timestamptz not null default now()
);

insert into public.crm_accounting_settings(id)
values (1)
on conflict (id) do nothing;

create table if not exists public.crm_expenses (
  id uuid primary key default gen_random_uuid(),
  expense_date date not null default current_date,
  category text not null check (category in (
    'закупівля товару','доставка','зарплата','оренда','реклама',
    'комунальні послуги','монтаж','податки','банківські послуги','інше'
  )),
  description text not null check (length(btrim(description)) between 2 and 500),
  amount numeric(14,2) not null check (amount > 0),
  vendor text,
  payment_method text not null default 'cash'
    check (payment_method in ('cash','bank_transfer','card','other')),
  document_reference text,
  status text not null default 'draft'
    check (status in ('draft','confirmed','void')),
  notes text,
  created_by uuid not null references public.crm_profiles(user_id),
  confirmed_by uuid references public.crm_profiles(user_id),
  confirmed_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists crm_expenses_date_status_idx
  on public.crm_expenses(expense_date desc, status);
create index if not exists crm_expenses_created_at_idx
  on public.crm_expenses(created_at desc);

alter table public.crm_accounting_settings enable row level security;
alter table public.crm_expenses enable row level security;
revoke all on public.crm_accounting_settings from public, anon, authenticated;
revoke all on public.crm_expenses from public, anon, authenticated;
grant all on public.crm_accounting_settings to service_role;
grant all on public.crm_expenses to service_role;
