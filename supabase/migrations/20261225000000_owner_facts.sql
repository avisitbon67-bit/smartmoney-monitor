-- The owner's fact desk: a fact in the owner's own words, with its source. The bot writes an article from each one and uses
-- them in the closing report and in the next morning's brief. Only the owner's account reads and writes this table.
create table if not exists public.owner_facts (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  body text not null check (char_length(btrim(body)) between 15 and 500),
  src text not null check (char_length(btrim(src)) between 2 and 60),
  url text not null default '' check (url = '' or (url ~ '^https?://' and char_length(url) <= 500)),
  syms text not null default '' check (syms ~ '^[A-Z., -]{0,40}$'),
  during boolean not null default false,
  state text not null default 'new' check (state in ('new', 'done', 'fail')),
  head text not null default ''
);
alter table public.owner_facts enable row level security;
revoke all on public.owner_facts from anon, authenticated;
grant select, delete on public.owner_facts to authenticated;
grant insert (body, src, url, syms, during) on public.owner_facts to authenticated;
grant all on public.owner_facts to service_role;

drop policy if exists "owner facts read" on public.owner_facts;
create policy "owner facts read" on public.owner_facts for select to authenticated using (public.is_owner());
drop policy if exists "owner facts add" on public.owner_facts;
create policy "owner facts add" on public.owner_facts for insert to authenticated with check (public.is_owner());
drop policy if exists "owner facts delete" on public.owner_facts;
create policy "owner facts delete" on public.owner_facts for delete to authenticated using (public.is_owner());
