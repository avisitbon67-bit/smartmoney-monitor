-- The owner account needs a second factor (authenticator app). From here on a password alone, even the right one,
-- opens nothing of the owner's: no control panel, no paid data, no publishing, no portfolio, no journal.
-- Run this only AFTER the owner has set up the code in the app. It stops by itself if that has not been done.
-- Lost phone: delete the owner's row in auth.mfa_factors from the Supabase dashboard, sign in, set up again.
do $$
begin
  if exists (select 1 from auth.users where raw_app_meta_data ->> 'role' = 'owner')
     and exists (select 1 from auth.users u where u.raw_app_meta_data ->> 'role' = 'owner'
                 and not exists (select 1 from auth.mfa_factors f where f.user_id = u.id and f.status = 'verified')) then
    raise exception 'STOP: set up the code in the app first (Account > Two-step sign-in). Nothing was changed.';
  end if;
end $$;

create or replace function public.is_owner()
returns boolean language sql stable set search_path = public as $$
  select coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') = 'owner' and coalesce(auth.jwt() ->> 'aal', '') = 'aal2';
$$;

create or replace function public.plan_level()
returns int language sql stable security definer set search_path = public as $$
  select case when public.is_owner() then 99
              when coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') = 'owner' then 0
              else coalesce((
      select case plan when 'news' then 1 when 'insiders' then 2 when 'pro' then 3 end
      from public.subscriptions
      where user_id = auth.uid() and status = 'active' and current_period_end + interval '3 days' > now()
    ), 0) end;
$$;

-- members: always true. The owner: only after the code.
create or replace function public.second_step_ok()
returns boolean language sql stable set search_path = public as $$
  select coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') <> 'owner' or coalesce(auth.jwt() ->> 'aal', '') = 'aal2';
$$;
revoke all on function public.second_step_ok() from public;
grant execute on function public.second_step_ok() to anon, authenticated, service_role;

-- restrictive: added on top of the existing "own row" rules, never opens anything by itself
do $$
declare t text;
begin
  foreach t in array array['watchlists', 'price_alerts', 'push_subs', 'journal_docs', 'subscriptions'] loop
    if to_regclass('public.' || t) is not null then
      execute format('drop policy if exists "second step" on public.%I', t);
      execute format('create policy "second step" on public.%I as restrictive for all to authenticated using (public.second_step_ok()) with check (public.second_step_ok())', t);
    end if;
  end loop;
end $$;

-- two small findings of Supabase's own security check
alter function public.folder_level(text) set search_path = public;
do $$ begin
  if to_regprocedure('public.rls_auto_enable()') is not null then
    revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
  end if;
end $$;
