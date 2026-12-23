-- The owner's control panel: switches the bot reads, a message to all phones, hidden articles, and the members' list.
-- Everything here answers only to the owner's account; members who pay for real are never changed from the panel.
create table if not exists public.admin_settings (
  key text primary key check (key in ('briefs_live', 'telegram', 'articles_day', 'events_day')),
  value jsonb not null,
  updated_at timestamptz not null default now()
);
create table if not exists public.admin_push (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  title text not null check (char_length(btrim(title)) between 2 and 60),
  body text not null check (char_length(btrim(body)) between 2 and 180),
  level int not null default 0 check (level between 0 and 3),
  state text not null default 'new' check (state in ('new', 'sending', 'sent')),
  sent int not null default 0
);
create table if not exists public.hidden_articles (
  key text primary key check (char_length(key) <= 120),
  created_at timestamptz not null default now()
);
do $$ declare t text; begin
  foreach t in array array['admin_settings', 'admin_push', 'hidden_articles'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on public.%I from anon, authenticated', t);
    execute format('grant all on public.%I to service_role', t);
    execute format('drop policy if exists "owner only" on public.%I', t);
    execute format('create policy "owner only" on public.%I for all to authenticated using (public.is_owner()) with check (public.is_owner())', t);
  end loop;
end $$;
grant select, insert, update on public.admin_settings to authenticated;
grant select on public.admin_push to authenticated;
grant insert (title, body, level) on public.admin_push to authenticated;
grant select, insert, delete on public.hidden_articles to authenticated;

create or replace function public.admin_overview()
returns json language plpgsql stable security definer set search_path = public as $$
begin
  if not is_owner() then raise exception 'owner only'; end if;
  return json_build_object(
    'users', (select count(*) from auth.users),
    'week', (select count(*) from auth.users where created_at > now() - interval '7 days'),
    'paying', (select coalesce(json_object_agg(plan, n), '{}') from (select plan, count(*) n from subscriptions
        where status = 'active' and current_period_end > now() and coalesce(direct_debit_id, '') not in ('tester', 'gift') group by plan) p),
    'gifts', (select count(*) from subscriptions where status = 'active' and current_period_end > now() and direct_debit_id in ('tester', 'gift')),
    'devices', (select count(*) from push_subs),
    'month', (select coalesce(sum(sum), 0) from payments where kind in ('first', 'renewal') and created_at >= date_trunc('month', now())),
    'reported', (select count(*) from community_posts where reports > 0));
end $$;

create or replace function public.admin_users(q text default '', only_plan boolean default false)
returns table (id uuid, email text, name text, joined timestamptz, seen timestamptz, plan text, until timestamptz, gift boolean, owner boolean)
language plpgsql stable security definer set search_path = public as $$
begin
  if not is_owner() then raise exception 'owner only'; end if;
  return query select u.id, u.email::text, coalesce(u.raw_user_meta_data ->> 'full_name', ''), u.created_at, u.last_sign_in_at,
      case when s.status = 'active' and s.current_period_end > now() then s.plan end, s.current_period_end,
      coalesce(s.direct_debit_id in ('tester', 'gift'), false), coalesce(u.raw_app_meta_data ->> 'role', '') = 'owner'
    from auth.users u left join subscriptions s on s.user_id = u.id
    where (btrim(q) = '' or strpos(lower(u.email::text), lower(btrim(q))) > 0 or strpos(lower(coalesce(u.raw_user_meta_data ->> 'full_name', '')), lower(btrim(q))) > 0)
      and (not only_plan or (s.status = 'active' and s.current_period_end > now()))
    order by u.created_at desc limit 50;
end $$;

-- a free plan for a time, or taking it back (p_days = 0). A real subscription is refused.
create or replace function public.admin_gift(p_user uuid, p_plan text, p_days int)
returns void language plpgsql security definer set search_path = public as $$
declare cur subscriptions%rowtype;
begin
  if not is_owner() then raise exception 'owner only'; end if;
  if p_plan not in ('news', 'insiders', 'pro') or p_days not between 0 and 730 then raise exception 'bad request'; end if;
  select * into cur from subscriptions where user_id = p_user for update;
  if found and cur.status = 'active' and cur.current_period_end > now() and coalesce(cur.direct_debit_id, '') not in ('tester', 'gift') then
    raise exception 'paying member'; end if;
  if p_days = 0 then
    update subscriptions set status = 'canceled', updated_at = now() where user_id = p_user and direct_debit_id in ('tester', 'gift');
  else
    insert into subscriptions (user_id, plan, period, status, direct_debit_id, current_period_end)
      values (p_user, p_plan, 'monthly', 'active', 'gift', now() + make_interval(days => p_days))
      on conflict (user_id) do update set plan = excluded.plan, period = 'monthly', status = 'active', direct_debit_id = 'gift',
        current_period_end = excluded.current_period_end, updated_at = now();
  end if;
end $$;
revoke all on function public.admin_overview(), public.admin_users(text, boolean), public.admin_gift(uuid, text, int) from public, anon;
grant execute on function public.admin_overview(), public.admin_users(text, boolean), public.admin_gift(uuid, text, int) to authenticated;
