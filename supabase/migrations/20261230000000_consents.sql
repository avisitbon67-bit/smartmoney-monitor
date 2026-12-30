-- What each member agreed to, and when. A line is only ever added, never changed: the newest line is the one that counts.
-- terms = the version of the terms that was on the screen; adult = "I am 18 or over"; marketing = wants offers (optional).
create table if not exists public.consents (
  id bigint generated always as identity primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  created_at timestamptz not null default now(),
  terms text not null check (terms ~ '^\d{4}-\d{2}-\d{2}$'),
  adult boolean not null check (adult),
  marketing boolean not null default false
);
create index if not exists consents_user on public.consents (user_id, id desc);
alter table public.consents enable row level security;
revoke all on public.consents from anon, authenticated;
grant all on public.consents to service_role;
grant select on public.consents to authenticated;
grant insert (user_id, terms, adult, marketing) on public.consents to authenticated;     -- never the time
drop policy if exists "own consent read" on public.consents;
create policy "own consent read" on public.consents for select to authenticated using (auth.uid() = user_id);
drop policy if exists "own consent add" on public.consents;
create policy "own consent add" on public.consents for insert to authenticated with check (auth.uid() = user_id);

-- a message to the phones: an offer goes only to those who asked for offers
alter table public.admin_push add column if not exists ad boolean not null default false;
grant insert (ad) on public.admin_push to authenticated;
