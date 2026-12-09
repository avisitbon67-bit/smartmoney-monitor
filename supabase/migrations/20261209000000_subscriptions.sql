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
