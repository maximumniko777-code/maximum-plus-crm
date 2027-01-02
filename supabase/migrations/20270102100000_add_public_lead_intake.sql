-- Keep consented inbound prospects separate from customer cards and orders.
begin;

create table if not exists public.crm_leads (
    id uuid primary key default gen_random_uuid(),
    submission_id uuid not null unique,
    full_name text not null check (length(trim(full_name)) between 2 and 120),
    phone text not null check (length(phone) between 7 and 25),
    city text not null check (length(trim(city)) between 2 and 100),
    request_details text not null check (length(trim(request_details)) between 5 and 3000),
    source text not null default 'website' check (source = 'website'),
    utm_source text,
    utm_medium text,
    utm_campaign text,
    utm_content text,
    utm_term text,
    landing_path text,
    consent_at timestamptz not null,
    consent_version text not null,
    status text not null default 'new'
        check (status in ('new', 'contacted', 'qualified', 'rejected', 'converted')),
    reviewed_at timestamptz,
    reviewed_by uuid references public.crm_profiles(user_id) on delete set null,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create index if not exists crm_leads_status_created_at_idx
    on public.crm_leads(status, created_at desc);
create index if not exists crm_leads_phone_created_at_idx
    on public.crm_leads(phone, created_at desc);

alter table public.crm_leads enable row level security;
revoke all on table public.crm_leads from public, anon, authenticated;
grant all on table public.crm_leads to service_role;

commit;
