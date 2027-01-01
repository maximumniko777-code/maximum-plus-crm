-- Customer cards are created only by the trusted CRM registration API.
-- A global auth.users trigger also runs for staff and arbitrary public Auth
-- signups, and user_metadata is editable by clients. Remove that trigger so
-- only the server-side registration/approval workflows can create CRM cards.
drop trigger if exists on_auth_user_created_maximum_customer on auth.users;
drop function if exists private.create_crm_customer_for_auth_user();
