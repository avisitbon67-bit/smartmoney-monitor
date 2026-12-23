-- The owner's chart analyses, private: the list in a table, the images in the bucket "data" under news/a/.
-- Reading: the news plan and up (the images are covered by the existing "data tier read" policy). Writing: only the owner.
create table if not exists public.analyses (
  id text primary key check (id ~ '^[A-Za-z0-9._-]{1,60}$'),
  ts timestamptz not null default now(),
  sym text not null default '',
  title text not null default '',
  type text not null default 'stock',
  body text not null default '',
  pts jsonb not null default '[]'::jsonb,
  img text not null check (img ~ '^news/a/[A-Za-z0-9._-]+$')
);
alter table public.analyses enable row level security;
revoke all on public.analyses from anon, authenticated;
grant select, insert, delete on public.analyses to authenticated;
grant all on public.analyses to service_role;

drop policy if exists "analyses read" on public.analyses;
create policy "analyses read" on public.analyses for select to authenticated using (public.plan_level() >= 1);
drop policy if exists "analyses owner add" on public.analyses;
create policy "analyses owner add" on public.analyses for insert to authenticated with check (public.is_owner());
drop policy if exists "analyses owner delete" on public.analyses;
create policy "analyses owner delete" on public.analyses for delete to authenticated using (public.is_owner());

drop policy if exists "analysis images owner add" on storage.objects;
create policy "analysis images owner add" on storage.objects for insert to authenticated
  with check (bucket_id = 'data' and name like 'news/a/%' and public.is_owner());
drop policy if exists "analysis images owner delete" on storage.objects;
create policy "analysis images owner delete" on storage.objects for delete to authenticated
  using (bucket_id = 'data' and name like 'news/a/%' and public.is_owner());
