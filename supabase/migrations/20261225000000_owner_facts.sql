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
