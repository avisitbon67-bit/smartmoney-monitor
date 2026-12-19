-- The owner account: role "owner" in app_metadata (only the service role can set it, via the owner workflow).
-- The owner reads every folder, including "owner/" (the course player links), which no plan reaches.
create or replace function public.plan_level()
returns int language sql stable security definer set search_path = public as $$
  select case when coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') = 'owner' then 99 else coalesce((
    select case plan when 'news' then 1 when 'insiders' then 2 when 'pro' then 3 end
    from public.subscriptions
    where user_id = auth.uid() and status = 'active' and current_period_end + interval '3 days' > now()
  ), 0) end;
$$;
revoke all on function public.plan_level() from public;
grant execute on function public.plan_level() to authenticated;
