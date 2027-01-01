-- Atomically create the website order and manager/master task for a customer delivery or installation request.
-- The CRM API authenticates the customer and calls this function with the service-role client.
begin;

create or replace function public.crm_create_customer_service_request(
    p_customer_id uuid,
    p_title text,
    p_description text,
    p_customer_visible_notes text
)
returns table (
    order_id uuid,
    order_number bigint,
    job_id uuid,
    status text
)
language plpgsql
security invoker
set search_path = pg_catalog
as $function$
declare
    v_order_id uuid;
    v_order_number bigint;
    v_job_id uuid;
    v_status text;
begin
    if p_customer_id is null then
        raise exception using errcode = '22023', message = 'Customer ID is required';
    end if;
    if length(trim(coalesce(p_title, ''))) < 2 or length(p_title) > 180 then
        raise exception using errcode = '22023', message = 'Invalid service request title';
    end if;
    if length(coalesce(p_description, '')) > 6000 then
        raise exception using errcode = '22023', message = 'Service request description is too long';
    end if;
    if length(coalesce(p_customer_visible_notes, '')) > 500 then
        raise exception using errcode = '22023', message = 'Customer status note is too long';
    end if;

    insert into public.crm_orders as inserted_order (
        customer_id,
        source,
        status,
        description,
        total_amount
    ) values (
        p_customer_id,
        'website',
        'new',
        coalesce(p_description, ''),
        0
    )
    returning inserted_order.id, inserted_order.order_number
         into v_order_id, v_order_number;

    insert into public.crm_jobs as inserted_job (
        order_id,
        title,
        description,
        status,
        customer_visible_notes
    ) values (
        v_order_id,
        p_title,
        coalesce(p_description, ''),
        'unassigned',
        nullif(trim(coalesce(p_customer_visible_notes, '')), '')
    )
    returning inserted_job.id, inserted_job.status::text
         into v_job_id, v_status;

    return query
        select v_order_id, v_order_number, v_job_id, v_status;
end;
$function$;

revoke all on function public.crm_create_customer_service_request(uuid, text, text, text)
    from public, anon, authenticated;
grant execute on function public.crm_create_customer_service_request(uuid, text, text, text)
    to service_role;

commit;
