-- Atomic expense ledger operations: each write and its audit record commit together.
create or replace function public.crm_create_accounting_expense(
  p_expense_date date,
  p_category text,
  p_description text,
  p_amount numeric,
  p_vendor text,
  p_payment_method text,
  p_document_reference text,
  p_notes text,
  p_created_by uuid
) returns public.crm_expenses
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_expense public.crm_expenses;
begin
  if not exists (
    select 1 from public.crm_profiles
    where user_id = p_created_by and is_active = true
      and role::text in ('owner','admin','accountant')
  ) then
    raise exception 'Створювати витрати може лише активний бухгалтерський користувач';
  end if;

  insert into public.crm_expenses (
    expense_date, category, description, amount, vendor, payment_method,
    document_reference, notes, created_by, status
  ) values (
    p_expense_date, p_category, p_description, p_amount, p_vendor, p_payment_method,
    p_document_reference, p_notes, p_created_by, 'draft'
  ) returning * into v_expense;

  insert into public.crm_audit_logs(actor_user_id, action, entity_type, entity_id, details)
  values (
    p_created_by, 'create', 'expense', v_expense.id,
    jsonb_build_object('amount', v_expense.amount, 'category', v_expense.category)
  );
  return v_expense;
end;
$$;

create or replace function public.crm_confirm_accounting_expense(
  p_expense_id uuid,
  p_confirmed_by uuid
) returns public.crm_expenses
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_expense public.crm_expenses;
begin
  if not exists (
    select 1 from public.crm_profiles
    where user_id = p_confirmed_by and is_active = true
      and role::text in ('owner','admin')
  ) then
    raise exception 'Підтверджувати витрати може лише активний власник або адміністратор';
  end if;

  update public.crm_expenses
     set status = 'confirmed',
         confirmed_by = p_confirmed_by,
         confirmed_at = now(),
         updated_at = now()
   where id = p_expense_id and status = 'draft'
   returning * into v_expense;

  if not found then
    raise exception 'Витрату не знайдено або її вже опрацьовано';
  end if;

  insert into public.crm_audit_logs(actor_user_id, action, entity_type, entity_id, details)
  values (p_confirmed_by, 'confirm', 'expense', v_expense.id, '{}'::jsonb);
  return v_expense;
end;
$$;

revoke all on function public.crm_create_accounting_expense(date,text,text,numeric,text,text,text,text,uuid) from public, anon, authenticated;
revoke all on function public.crm_confirm_accounting_expense(uuid,uuid) from public, anon, authenticated;
grant execute on function public.crm_create_accounting_expense(date,text,text,numeric,text,text,text,text,uuid) to service_role;
grant execute on function public.crm_confirm_accounting_expense(uuid,uuid) to service_role;
