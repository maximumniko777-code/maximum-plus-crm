-- Telegram campaign attribution, separate from the customer's private profile.
begin;
alter table public.crm_telegram_order_events
  add column if not exists campaign_code text,
  add column if not exists campaign_source text not null default 'telegram';
alter table public.crm_telegram_order_events
  add constraint crm_telegram_order_events_campaign_code_check
  check (campaign_code is null or campaign_code ~ '^[A-Za-z0-9_-]{1,64}$');
create index if not exists crm_telegram_order_events_campaign_code_idx
  on public.crm_telegram_order_events(campaign_code) where campaign_code is not null;
alter table public.crm_telegram_order_events enable row level security;
revoke all on table public.crm_telegram_order_events from public, anon, authenticated;
grant all on table public.crm_telegram_order_events to service_role;
commit;
