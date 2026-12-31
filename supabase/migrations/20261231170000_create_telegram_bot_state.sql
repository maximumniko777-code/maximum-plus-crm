create table if not exists public.crm_telegram_bot_state (
    state_key text primary key
        check (length(state_key) between 1 and 220),
    payload jsonb not null default '{}'::jsonb
        check (jsonb_typeof(payload) = 'object'),
    updated_at timestamptz not null default now()
);

create index if not exists crm_telegram_bot_state_updated_at_idx
    on public.crm_telegram_bot_state(updated_at);

create or replace function public.crm_telegram_bot_state_set_updated_at()
returns trigger
language plpgsql
set search_path = pg_catalog, public
as $$
begin
    new.updated_at := now();
    return new;
end;
$$;

drop trigger if exists trg_crm_telegram_bot_state_updated_at
    on public.crm_telegram_bot_state;

create trigger trg_crm_telegram_bot_state_updated_at
before update on public.crm_telegram_bot_state
for each row execute function public.crm_telegram_bot_state_set_updated_at();

alter table public.crm_telegram_bot_state enable row level security;
revoke all on table public.crm_telegram_bot_state from public, anon, authenticated;
grant all on table public.crm_telegram_bot_state to service_role;
