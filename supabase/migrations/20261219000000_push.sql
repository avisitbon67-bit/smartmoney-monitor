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
