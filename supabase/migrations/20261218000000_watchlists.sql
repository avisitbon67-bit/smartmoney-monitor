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
