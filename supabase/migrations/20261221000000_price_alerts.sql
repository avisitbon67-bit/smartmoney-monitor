-- Price alerts: a member asks to be told when a stock reaches a price. dir = 'up' (at or above the target) or
-- 'down' (at or below), set by the app from the price at the time the alert was made. The bot checks the open
-- alerts every run with the service role, sends the push and stamps fired_at; a fired alert is not sent again.
-- Each member reads and writes only their own alerts, at most 50 open ones.
create table if not exists public.price_alerts (
  id          bigint generated always as identity primary key,
  user_id     uuid not null default auth.uid() references auth.users(id) on delete cascade,
  symbol      text not null check (symbol ~ '^[A-Z0-9.^=-]{1,12}$'),
  target      numeric not null check (target > 0),
  dir         text not null check (dir in ('up', 'down')),
  base_price  numeric,
  created_at  timestamptz not null default now(),
  fired_at    timestamptz,
  fired_price numeric
);
create index if not exists price_alerts_open on public.price_alerts (symbol) where fired_at is null;
alter table public.price_alerts enable row level security;
drop policy if exists "own price alerts read" on public.price_alerts;
create policy "own price alerts read" on public.price_alerts for select to authenticated using (auth.uid() = user_id);
drop policy if exists "own price alerts insert" on public.price_alerts;
create policy "own price alerts insert" on public.price_alerts for insert to authenticated
  with check (auth.uid() = user_id and fired_at is null
              and (select count(*) from public.price_alerts p where p.user_id = auth.uid() and p.fired_at is null) < 50);
drop policy if exists "own price alerts delete" on public.price_alerts;
create policy "own price alerts delete" on public.price_alerts for delete to authenticated using (auth.uid() = user_id);
