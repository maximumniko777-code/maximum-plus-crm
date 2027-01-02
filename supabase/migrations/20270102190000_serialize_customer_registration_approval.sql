-- Serialize manager approval attempts for each customer registration.
-- A 30-minute lease can be reclaimed after a crashed worker; failed attempts
-- release their own claim and leave the pending account inaccessible.
alter table public.crm_customer_registrations
    add column if not exists approval_claimed_at timestamptz null;

create index if not exists crm_customer_registrations_approval_claim_idx
    on public.crm_customer_registrations (approval_claimed_at)
    where status = 'pending' and approval_claimed_at is not null;

comment on column public.crm_customer_registrations.approval_claimed_at is
    'Temporary lease preventing concurrent manager approval; stale leases older than 30 minutes may be reclaimed.';
