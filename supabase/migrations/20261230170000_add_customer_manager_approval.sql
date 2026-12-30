create table if not exists public.crm_customer_registrations (
    id uuid primary key default gen_random_uuid(),
    auth_user_id uuid not null unique references auth.users(id) on delete cascade,
    full_name text not null,
    phone text not null unique,
    status text not null default 'pending' check (status in ('pending', 'approved', 'rejected')),
    customer_id uuid null references public.crm_customers(id) on delete set null,
    created_at timestamptz not null default now(),
    reviewed_at timestamptz null,
    reviewed_by uuid null references public.crm_profiles(user_id)
);
create index if not exists crm_customer_registrations_status_created_idx
    on public.crm_customer_registrations(status, created_at);
alter table public.crm_customer_registrations enable row level security;
revoke all on public.crm_customer_registrations from anon, authenticated;
grant all on public.crm_customer_registrations to service_role;
