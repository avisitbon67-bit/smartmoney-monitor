-- Lord's Alerts: the whole database setup in one paste (subscriptions, portfolio, push notifications, account deletion).
-- Supabase > SQL Editor > New query > paste all > Run. Safe to run again.

-- ===== 20261209000000_subscriptions.sql =====
-- Lord's Alerts: subscriptions and tiered data access.
-- Run once in Supabase: Dashboard > SQL Editor > paste > Run (or `supabase db push`).
--
-- Plans (level):  free 0 · news 1 (99 ILS) · insiders 2 (199 ILS) · pro 3 (399 ILS)
-- Data lives in the PRIVATE storage bucket "data", one folder per level:
--   free/      anyone (market strip)            news/      level >= 1
--   insiders/  level >= 2                        pro/       level 3
-- The database, not the app, decides who may download what: a user who edits the page still
-- cannot read a folder above their plan.

create table if not exists public.subscriptions (
  user_id            uuid primary key references auth.users(id) on delete cascade,
  plan               text not null check (plan in ('news', 'insiders', 'pro')),
  period             text not null check (period in ('monthly', 'yearly')),
  status             text not null default 'active' check (status in ('active', 'canceled')),
  current_period_end timestamptz not null,
  direct_debit_id    text,          -- Grow recurring-charge id (renewals arrive with it)
  payer_email        text,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now()
);
create index if not exists subscriptions_dd on public.subscriptions (direct_debit_id);
create index if not exists subscriptions_email on public.subscriptions (lower(payer_email));

create table if not exists public.payments (
  transaction_id text primary key,  -- idempotency: Grow retries callbacks
  user_id        uuid references auth.users(id) on delete set null,
  plan           text,
  period         text,
  sum            numeric,
  kind           text,              -- first | renewal | rejected
  raw            jsonb,
  created_at     timestamptz not null default now()
);

alter table public.subscriptions enable row level security;
alter table public.payments enable row level security;

-- members may READ their own subscription; only the server (service role) writes
drop policy if exists "own subscription" on public.subscriptions;
create policy "own subscription" on public.subscriptions
  for select to authenticated using (user_id = auth.uid());
-- payments: no client access at all (no policy = denied)

-- level of the current user: 0 when no active subscription; 3 days of grace after the paid period
create or replace function public.plan_level()
returns int language sql stable security definer set search_path = public as $$
  select coalesce((
    select case plan when 'news' then 1 when 'insiders' then 2 when 'pro' then 3 end
    from public.subscriptions
    where user_id = auth.uid() and status = 'active' and current_period_end + interval '3 days' > now()
  ), 0);
$$;
revoke all on function public.plan_level() from public;
grant execute on function public.plan_level() to authenticated;

create or replace function public.folder_level(folder text)
returns int language sql immutable as $$
  select case folder when 'free' then 0 when 'news' then 1 when 'insiders' then 2 when 'pro' then 3 else 99 end;
$$;

-- private bucket for the bot's data files
insert into storage.buckets (id, name, public)
values ('data', 'data', false)
on conflict (id) do update set public = false;

drop policy if exists "data free read" on storage.objects;
create policy "data free read" on storage.objects for select to anon, authenticated
  using (bucket_id = 'data' and (storage.foldername(name))[1] = 'free');

drop policy if exists "data tier read" on storage.objects;
create policy "data tier read" on storage.objects for select to authenticated
  using (bucket_id = 'data'
         and public.plan_level() >= public.folder_level((storage.foldername(name))[1]));
-- uploads come only from the bot with the service-role key (bypasses RLS); no insert/update policy for users

-- ===== 20261218000000_watchlists.sql =====
-- Personal portfolio ("התיק שלי"): one row per member with the symbols they follow.
-- Each member can read and write only their own row.
create table if not exists public.watchlists (
  user_id    uuid primary key references auth.users(id) on delete cascade,
  symbols    text[] not null default '{}',
  updated_at timestamptz not null default now(),
  constraint watchlists_size check (cardinality(symbols) <= 100)
);
alter table public.watchlists enable row level security;
drop policy if exists "own watchlist read" on public.watchlists;
create policy "own watchlist read" on public.watchlists for select using (auth.uid() = user_id);
drop policy if exists "own watchlist insert" on public.watchlists;
create policy "own watchlist insert" on public.watchlists for insert with check (auth.uid() = user_id);
drop policy if exists "own watchlist update" on public.watchlists;
create policy "own watchlist update" on public.watchlists for update using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- ===== 20261219000000_push.sql =====
-- Push notifications: one row per device that turned them on. prefs = the categories the member switched off
-- or on ({"insiders": false, ...}); videos and analyses are always sent. Each member reads and writes only
-- their own devices; the bot sends with the service role.
create table if not exists public.push_subs (
  endpoint   text primary key,
  user_id    uuid not null references auth.users(id) on delete cascade,
  sub        jsonb not null,
  prefs      jsonb not null default '{}',
  updated_at timestamptz not null default now()
);
alter table public.push_subs enable row level security;
drop policy if exists "own push read" on public.push_subs;
create policy "own push read" on public.push_subs for select to authenticated using (auth.uid() = user_id);
drop policy if exists "own push insert" on public.push_subs;
create policy "own push insert" on public.push_subs for insert to authenticated with check (auth.uid() = user_id);
drop policy if exists "own push update" on public.push_subs;
create policy "own push update" on public.push_subs for update to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);
drop policy if exists "own push delete" on public.push_subs;
create policy "own push delete" on public.push_subs for delete to authenticated using (auth.uid() = user_id);

-- ===== 20261219100000_owner.sql =====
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


-- ===== 20261220000000_delete_account.sql =====
-- Account deletion from inside the app (required by the App Store and Google Play).
-- A signed-in member calls delete_my_account(): their login is deleted, and with it (on delete cascade)
-- their subscription row, portfolio and phone notifications. Payment records stay, without the user link.
-- The owner account cannot delete itself this way (a slip of the finger would lock the owner out).
create or replace function public.delete_my_account()
returns void language plpgsql security definer set search_path = public, auth as $$
begin
  if auth.uid() is null then
    raise exception 'not signed in';
  end if;
  if coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') = 'owner' then
    raise exception 'owner account';
  end if;
  delete from auth.users where id = auth.uid();
end;
$$;
revoke all on function public.delete_my_account() from public, anon;
grant execute on function public.delete_my_account() to authenticated;
