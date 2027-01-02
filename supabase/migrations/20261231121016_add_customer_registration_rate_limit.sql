-- Shared, atomic rate limiting for public customer registration and public lead intake.
-- Keys are supplied in order: global ceiling, then optional IP and phone buckets.
-- The CRM stores only HMAC-SHA256 identifiers; raw phone numbers are never stored.
create schema if not exists maximum_plus_internal;
revoke all on schema maximum_plus_internal from public, anon, authenticated, service_role;

create table if not exists maximum_plus_internal.customer_registration_rate_limits (
    key_hash text primary key check (key_hash ~ '^[0-9a-f]{64}$'),
    window_started_at timestamptz not null,
    request_count integer not null check (request_count > 0)
);

create index if not exists customer_registration_rate_limits_window_idx
    on maximum_plus_internal.customer_registration_rate_limits (window_started_at);

alter table maximum_plus_internal.customer_registration_rate_limits enable row level security;
revoke all on maximum_plus_internal.customer_registration_rate_limits from public, anon, authenticated, service_role;

create or replace function public.consume_customer_registration_rate_limit(
    p_keys text[],
    p_limits integer[],
    p_window_seconds integer[]
)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog
as $function$
declare
    v_now timestamptz := clock_timestamp();
    v_key text;
    v_limit integer;
    v_window integer;
    v_count integer;
begin
    if p_keys is null
       or p_limits is null
       or p_window_seconds is null
       or cardinality(p_keys) not between 2 and 3
       or cardinality(p_keys) <> cardinality(p_limits)
       or cardinality(p_keys) <> cardinality(p_window_seconds)
       or exists (
            select 1
            from unnest(p_keys) as supplied(key_hash)
            where supplied.key_hash is null or length(supplied.key_hash) <> 64 or supplied.key_hash ~ '[^0-9a-f]'
       )
       or exists (
            select 1
            from unnest(p_keys) as supplied(key_hash)
            group by supplied.key_hash
            having count(*) > 1
       )
       or exists (
            select 1
            from unnest(p_limits) as supplied(max_requests)
            where supplied.max_requests is null or supplied.max_requests < 1 or supplied.max_requests > 100000
       )
       or exists (
            select 1
            from unnest(p_window_seconds) as supplied(window_seconds)
            where supplied.window_seconds is null or supplied.window_seconds < 1 or supplied.window_seconds > 86400
       )
    then
        raise exception 'Invalid customer registration rate-limit arguments'
            using errcode = '22023';
    end if;

    -- Bound storage growth; expired counters have no security value.
    delete from maximum_plus_internal.customer_registration_rate_limits
    where window_started_at < v_now - interval '2 days';

    -- Process the global ceiling first, followed by any supplied IP and phone buckets.
    for v_key, v_limit, v_window in
        select k.key_hash, l.max_requests, w.window_seconds
        from unnest(p_keys) with ordinality as k(key_hash, ord)
        join unnest(p_limits) with ordinality as l(max_requests, ord) using (ord)
        join unnest(p_window_seconds) with ordinality as w(window_seconds, ord) using (ord)
        order by k.ord
    loop
        insert into maximum_plus_internal.customer_registration_rate_limits as current_limit
            (key_hash, window_started_at, request_count)
        values (v_key, v_now, 1)
        on conflict (key_hash) do update
        set request_count = case
                when current_limit.window_started_at <= v_now - make_interval(secs => v_window)
                    then 1
                else current_limit.request_count + 1
            end,
            window_started_at = case
                when current_limit.window_started_at <= v_now - make_interval(secs => v_window)
                    then v_now
                else current_limit.window_started_at
            end
        returning request_count into v_count;

        -- Check the global bucket first. If it is exhausted, do not create or
        -- increment a per-phone row for this rejected attempt.
        if v_count > v_limit then
            return false;
        end if;
    end loop;

    return true;
end;
$function$;

revoke all on function public.consume_customer_registration_rate_limit(text[], integer[], integer[])
    from public, anon, authenticated;
grant execute on function public.consume_customer_registration_rate_limit(text[], integer[], integer[])
    to service_role;
