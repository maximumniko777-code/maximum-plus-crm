-- Customer Auth identity must map to at most one CRM customer card.
-- Existing rows with NULL auth_user_id remain unchanged.
-- The API deliberately does not match or claim legacy cards by phone number.
create unique index if not exists crm_customers_auth_user_id_uidx
    on public.crm_customers (auth_user_id)
    where auth_user_id is not null;
