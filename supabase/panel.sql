-- פאנל הניהול, עובדות ודעות. להדביק ב-Supabase: SQL Editor > New query > Run. אפשר להריץ שוב בלי נזק.
-- The owner's fact desk: he writes freely what he read, one fact or several. The bot takes the facts out, writes an article from each one and uses
-- them in the closing report and in the next morning's brief. Only the owner's account reads and writes this table.
create table if not exists public.owner_facts (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  kind text not null default 'fact' check (kind in ('fact', 'opinion')),
  body text not null check (char_length(btrim(body)) between 10 and 3000),
  state text not null default 'new' check (state in ('new', 'ask', 'done', 'fail')),
  q text not null default '',
  answer text check (char_length(answer) <= 500),
  arts jsonb not null default '[]'::jsonb,
  send_at timestamptz                       -- written up only from this time on (empty: now)
);
alter table public.owner_facts enable row level security;
revoke all on public.owner_facts from anon, authenticated;
grant select, delete on public.owner_facts to authenticated;
grant insert (kind, body, send_at) on public.owner_facts to authenticated;
grant update (answer) on public.owner_facts to authenticated;
grant all on public.owner_facts to service_role;

drop policy if exists "owner facts read" on public.owner_facts;
create policy "owner facts read" on public.owner_facts for select to authenticated using (public.is_owner());
drop policy if exists "owner facts add" on public.owner_facts;
create policy "owner facts add" on public.owner_facts for insert to authenticated with check (public.is_owner());
drop policy if exists "owner facts answer" on public.owner_facts;
create policy "owner facts answer" on public.owner_facts for update to authenticated using (public.is_owner()) with check (public.is_owner());
drop policy if exists "owner facts delete" on public.owner_facts;
create policy "owner facts delete" on public.owner_facts for delete to authenticated using (public.is_owner());

-- The owner's control panel: switches the bot reads, a message to all phones, hidden articles, and the members' list.
-- Everything here answers only to the owner's account; members who pay for real are never changed from the panel.
create table if not exists public.admin_settings (
  key text primary key check (key in ('briefs_live', 'telegram', 'articles_day', 'events_day', 'brief_hours', 'paused', 'banner', 'writers', 'prices')),
  value jsonb not null check (length(value::text) <= 150000),
  updated_at timestamptz not null default now()
);
create table if not exists public.admin_push (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  title text not null check (char_length(btrim(title)) between 2 and 60),
  body text not null check (char_length(btrim(body)) between 2 and 180),
  level int not null default 0 check (level between 0 and 3),
  state text not null default 'new' check (state in ('new', 'sending', 'sent')),
  sent int not null default 0,
  send_at timestamptz                      -- empty: now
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
drop policy if exists "owner only" on public.admin_push;
drop policy if exists "owner reads" on public.admin_push;
create policy "owner reads" on public.admin_push for select to authenticated using (public.is_owner());
drop policy if exists "owner adds" on public.admin_push;
create policy "owner adds" on public.admin_push for insert to authenticated with check (public.is_owner());
drop policy if exists "owner takes back" on public.admin_push;
create policy "owner takes back" on public.admin_push for delete to authenticated using (public.is_owner() and state = 'new');
grant select, insert, update on public.admin_settings to authenticated;
grant select on public.admin_push to authenticated;
grant delete on public.admin_push to authenticated;
grant insert (title, body, level, send_at) on public.admin_push to authenticated;
grant select, insert, delete on public.hidden_articles to authenticated;

-- ---------- a helper: hides and corrects articles and answers members. No income, no members' list, no settings ----------
create table if not exists public.app_staff (
  user_id uuid primary key references auth.users(id) on delete cascade,
  created_at timestamptz not null default now()
);
alter table public.app_staff enable row level security;
revoke all on public.app_staff from anon, authenticated;
grant all on public.app_staff to service_role;
create or replace function public.is_editor()
returns boolean language sql stable security definer set search_path = public as $$
  select auth.uid() is not null and (is_owner() or exists (select 1 from app_staff where user_id = auth.uid()));
$$;
revoke all on function public.is_editor() from public;
grant execute on function public.is_editor() to anon, authenticated;
drop policy if exists "owner only" on public.hidden_articles;
drop policy if exists "editors" on public.hidden_articles;
create policy "editors" on public.hidden_articles for all to authenticated using (public.is_editor()) with check (public.is_editor());
drop policy if exists "data editor read" on storage.objects;
create policy "data editor read" on storage.objects for select to authenticated
  using (bucket_id = 'data' and (storage.foldername(name))[1] = 'editor' and public.is_editor());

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
    'reported', (select count(*) from community_posts where reports > 0),
    'support', (select count(*) from support_msgs where state = 'new'),
    'alarms', (select coalesce(json_agg(json_build_object('text', text, 'at', opened) order by id desc), '[]') from admin_alarms where closed is null));
end $$;

drop function if exists public.admin_users(text, boolean);
create or replace function public.admin_users(q text default '', only_plan boolean default false)
returns table (id uuid, email text, name text, joined timestamptz, seen timestamptz, plan text, until timestamptz, gift boolean, owner boolean, helper boolean)
language plpgsql stable security definer set search_path = public as $$
begin
  if not is_owner() then raise exception 'owner only'; end if;
  return query select u.id, u.email::text, coalesce(u.raw_user_meta_data ->> 'full_name', ''), u.created_at, u.last_sign_in_at,
      case when s.status = 'active' and s.current_period_end > now() then s.plan end, s.current_period_end,
      coalesce(s.direct_debit_id in ('tester', 'gift'), false), coalesce(u.raw_app_meta_data ->> 'role', '') = 'owner', h.user_id is not null
    from auth.users u left join subscriptions s on s.user_id = u.id left join app_staff h on h.user_id = u.id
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

-- one tap on a member's row: helper on or off
create or replace function public.admin_helper(p_user uuid, p_on boolean)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not is_owner() then raise exception 'owner only'; end if;
  if p_on then insert into app_staff (user_id) values (p_user) on conflict do nothing;
  else delete from app_staff where user_id = p_user; end if;
end $$;

-- ---------- correcting an article: his own words, or an instruction to the desk. The bot carries it out ----------
create table if not exists public.article_edits (
  key text primary key check (char_length(key) <= 120),
  patch jsonb check (length(patch::text) <= 20000),
  redo text check (char_length(redo) <= 500),
  state text not null default 'new' check (state in ('new', 'done', 'refused')),
  note text not null default '',
  updated_at timestamptz not null default now()
);
alter table public.article_edits enable row level security;
revoke all on public.article_edits from anon, authenticated;
grant all on public.article_edits to service_role;
grant select on public.article_edits to authenticated;
drop policy if exists "editors read" on public.article_edits;
create policy "editors read" on public.article_edits for select to authenticated using (public.is_editor());
-- both empty: back to the article as it was first written
create or replace function public.admin_edit(p_key text, p_patch jsonb default null, p_redo text default null)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not is_editor() then raise exception 'editors only'; end if;
  insert into article_edits (key, patch, redo) values (p_key, p_patch, nullif(btrim(p_redo), ''))
    on conflict (key) do update set patch = excluded.patch, redo = excluded.redo, state = 'new', note = '', updated_at = now();
end $$;

-- ---------- what works: counts only, with no user, no device and no address ----------
create table if not exists public.app_counts (
  day date not null default (now() at time zone 'Asia/Jerusalem')::date,
  kind text not null check (kind in ('read', 'tap', 'signup', 'plan')),
  key text not null check (key ~ '^[A-Za-z0-9_./-]{3,120}$'),
  n int not null default 1,
  primary key (day, kind, key)
);
alter table public.app_counts enable row level security;
revoke all on public.app_counts from anon, authenticated;
grant all on public.app_counts to service_role;
create or replace function public.count_it(p_kind text, p_key text)
returns void language plpgsql security definer set search_path = public as $$
declare d date := (now() at time zone 'Asia/Jerusalem')::date;
begin
  if p_kind is null or p_kind not in ('read', 'tap', 'signup', 'plan') or p_key is null or p_key !~ '^[A-Za-z0-9_./-]{3,120}$' then return; end if;
  if p_kind = 'read' and auth.uid() is null then return; end if;
  update app_counts set n = n + 1 where day = d and kind = p_kind and key = p_key;
  if not found and (select count(*) from app_counts where day = d) < 600 then
    insert into app_counts (day, kind, key) values (d, p_kind, p_key) on conflict (day, kind, key) do update set n = app_counts.n + 1; end if;
end $$;
create or replace function public.admin_stats(p_days int default 7)
returns json language plpgsql stable security definer set search_path = public as $$
begin
  if not is_owner() then raise exception 'owner only'; end if;
  return (select coalesce(json_agg(t), '[]') from (select key, coalesce(sum(n) filter (where kind = 'read'), 0) as reads, coalesce(sum(n) filter (where kind = 'tap'), 0) as taps,
      coalesce(sum(n) filter (where kind = 'signup'), 0) as signups, coalesce(sum(n) filter (where kind = 'plan'), 0) as plans
    from app_counts where day > (now() at time zone 'Asia/Jerusalem')::date - least(greatest(p_days, 1), 90) group by key order by sum(n) desc limit 200) t);
end $$;

-- ---------- faults: opened and closed by the bot and by the watchdog ----------
create table if not exists public.admin_alarms (
  id bigint generated always as identity primary key,
  key text not null,
  text text not null,
  opened timestamptz not null default now(),
  closed timestamptz
);
create unique index if not exists admin_alarms_open on public.admin_alarms (key) where closed is null;
alter table public.admin_alarms enable row level security;
revoke all on public.admin_alarms from anon, authenticated;
grant all on public.admin_alarms to service_role;
grant select on public.admin_alarms to authenticated;
drop policy if exists "owner only" on public.admin_alarms;
create policy "owner only" on public.admin_alarms for select to authenticated using (public.is_owner());

-- ---------- what every visitor's app asks for: the line at the top, and the prices ----------
create or replace function public.app_public()
returns json language sql stable security definer set search_path = public as $$
  select json_build_object('banner', (select value from admin_settings where key = 'banner'), 'prices', (select value from admin_settings where key = 'prices'));
$$;

-- ---------- members write to the team ----------
create table if not exists public.support_msgs (
  id bigint generated always as identity primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  created_at timestamptz not null default now(),
  kind text not null default 'ask' check (kind in ('ask', 'fault', 'cancel')),
  body text not null check (char_length(btrim(body)) between 3 and 1500),
  state text not null default 'new' check (state in ('new', 'done')),
  answer text check (char_length(answer) <= 1500),
  answered_at timestamptz,
  told boolean not null default false,     -- the owner's phone was told
  sent boolean not null default false      -- the member's phone was told about the answer
);
alter table public.support_msgs enable row level security;
revoke all on public.support_msgs from anon, authenticated;
grant all on public.support_msgs to service_role;
grant select on public.support_msgs to authenticated;
drop policy if exists "own messages" on public.support_msgs;
create policy "own messages" on public.support_msgs for select to authenticated using (user_id = auth.uid());
create or replace function public.support_send(p_kind text, p_body text)
returns text language plpgsql security definer set search_path = public as $$
begin
  if auth.uid() is null then return 'login'; end if;
  if (select count(*) from support_msgs where user_id = auth.uid() and created_at > now() - interval '1 day') >= 5 then return 'many'; end if;
  insert into support_msgs (user_id, kind, body) values (auth.uid(), p_kind, btrim(p_body));
  return 'ok';
end $$;
create or replace function public.admin_support(p_all boolean default false)
returns table (id bigint, created_at timestamptz, kind text, body text, state text, answer text, name text, plan text)
language plpgsql stable security definer set search_path = public as $$
begin
  if not is_editor() then raise exception 'editors only'; end if;
  return query select m.id, m.created_at, m.kind, m.body, m.state, m.answer, coalesce(u.raw_user_meta_data ->> 'full_name', ''),
      case when s.status = 'active' and s.current_period_end > now() then s.plan end
    from support_msgs m join auth.users u on u.id = m.user_id left join subscriptions s on s.user_id = m.user_id
    where p_all or m.state = 'new' order by m.state desc, m.id desc limit 100;
end $$;
create or replace function public.admin_reply(p_id bigint, p_text text)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not is_editor() then raise exception 'editors only'; end if;
  update support_msgs set answer = nullif(btrim(p_text), ''), answered_at = now(), state = 'done', sent = false where id = p_id;
end $$;

-- ---------- coupons ----------
create table if not exists public.coupons (
  code text primary key check (code ~ '^[A-Z0-9]{4,20}$'),
  created_at timestamptz not null default now(),
  kind text not null check (kind in ('days', 'percent')),
  value int not null check (value between 1 and 365 and (kind = 'days' or value <= 90)),
  plan text check (plan in ('news', 'insiders', 'pro')),      -- empty for a discount: any plan
  max_uses int not null default 100 check (max_uses between 1 and 100000),
  until date,
  used int not null default 0,
  active boolean not null default true,
  check (kind = 'percent' or plan is not null)
);
create table if not exists public.coupon_uses (
  code text not null references public.coupons(code) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  at timestamptz not null default now(),
  primary key (code, user_id)
);
create table if not exists public.coupon_tries (user_id uuid not null references auth.users(id) on delete cascade, at timestamptz not null default now());
do $$ declare t text; begin
  foreach t in array array['coupons', 'coupon_uses', 'coupon_tries'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on public.%I from anon, authenticated', t);
    execute format('grant all on public.%I to service_role', t);
  end loop;
end $$;
drop policy if exists "owner only" on public.coupons;
create policy "owner only" on public.coupons for all to authenticated using (public.is_owner()) with check (public.is_owner());
grant select, delete on public.coupons to authenticated;
grant insert (code, kind, value, plan, max_uses, until) on public.coupons to authenticated;
grant update (active) on public.coupons to authenticated;
-- free days open at once; a discount is only checked here and is taken off at the payment (create-checkout asks again)
create or replace function public.use_coupon(p_code text)
returns json language plpgsql security definer set search_path = public as $$
declare c coupons%rowtype; s subscriptions%rowtype; me uuid := auth.uid();
begin
  if me is null then return json_build_object('error', 'login'); end if;
  if (select count(*) from coupon_tries where user_id = me and at > now() - interval '1 day') >= 10 then return json_build_object('error', 'many'); end if;
  insert into coupon_tries (user_id) values (me);
  select * into c from coupons where code = upper(btrim(p_code)) for update;
  if not found or not c.active or c.used >= c.max_uses or (c.until is not null and c.until < (now() at time zone 'Asia/Jerusalem')::date) then return json_build_object('error', 'bad'); end if;
  if exists (select 1 from coupon_uses where code = c.code and user_id = me) then return json_build_object('error', 'used'); end if;
  if c.kind = 'percent' then return json_build_object('kind', 'percent', 'value', c.value, 'plan', c.plan, 'code', c.code); end if;
  select * into s from subscriptions where user_id = me for update;
  if found and s.status = 'active' and s.current_period_end > now() then return json_build_object('error', 'has_plan'); end if;
  insert into coupon_uses (code, user_id) values (c.code, me);
  update coupons set used = used + 1 where code = c.code;
  insert into subscriptions (user_id, plan, period, status, direct_debit_id, current_period_end)
    values (me, c.plan, 'monthly', 'active', 'gift', now() + make_interval(days => c.value))
    on conflict (user_id) do update set plan = excluded.plan, period = 'monthly', status = 'active', direct_debit_id = 'gift',
      current_period_end = excluded.current_period_end, updated_at = now();
  return json_build_object('kind', 'days', 'value', c.value, 'plan', c.plan);
end $$;

-- ---------- money: what each payment page was opened for, so that a new price or a discount is checked against it ----------
create table if not exists public.checkouts (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  created_at timestamptz not null default now(),
  plan text not null, period text not null, sum numeric not null, coupon text
);
alter table public.checkouts enable row level security;
revoke all on public.checkouts from anon, authenticated;
grant all on public.checkouts to service_role;
create or replace function public.coupon_paid(p_code text, p_user uuid)      -- the payment function only
returns void language plpgsql security definer set search_path = public as $$
begin
  insert into coupon_uses (code, user_id) select code, p_user from coupons where code = p_code on conflict do nothing;
  if found then update coupons set used = used + 1 where code = p_code; end if;
end $$;
create or replace function public.admin_money()
returns json language plpgsql stable security definer set search_path = public as $$
begin
  if not is_owner() then raise exception 'owner only'; end if;
  return json_build_object(
    'months', (select coalesce(json_agg(m order by m.month), '[]') from (select to_char(created_at at time zone 'Asia/Jerusalem', 'YYYY-MM') as month, sum(sum) as sum, count(*) as n
        from payments where kind in ('first', 'renewal') and created_at > now() - interval '6 months' group by 1) m),
    'last', (select coalesce(json_agg(p), '[]') from (select p.created_at, p.plan, p.period, p.sum, p.kind, coalesce(u.raw_user_meta_data ->> 'full_name', u.email, '') as name
        from payments p left join auth.users u on u.id = p.user_id order by p.created_at desc limit 30) p),
    'cancels', (select coalesce(json_agg(c), '[]') from (select m.created_at, m.body, m.state, coalesce(u.raw_user_meta_data ->> 'full_name', u.email, '') as name
        from support_msgs m join auth.users u on u.id = m.user_id where m.kind = 'cancel' order by m.id desc limit 30) c));
end $$;

revoke all on function public.admin_helper(uuid, boolean), public.admin_edit(text, jsonb, text), public.count_it(text, text), public.admin_stats(int), public.app_public(),
  public.support_send(text, text), public.admin_support(boolean), public.admin_reply(bigint, text), public.use_coupon(text), public.coupon_paid(text, uuid), public.admin_money() from public, anon, authenticated;
grant execute on function public.admin_helper(uuid, boolean), public.admin_edit(text, jsonb, text), public.admin_stats(int), public.support_send(text, text),
  public.admin_support(boolean), public.admin_reply(bigint, text), public.use_coupon(text), public.admin_money() to authenticated;
grant execute on function public.count_it(text, text), public.app_public() to anon, authenticated;
grant execute on function public.coupon_paid(text, uuid) to service_role;
