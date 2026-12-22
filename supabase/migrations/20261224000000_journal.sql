-- Trading journal (journal/): the member's own documents (trades, reviews, settings), one row per document,
-- and broker connections. Each member reads and writes only their own documents.
create table if not exists public.journal_docs (
  user_id    uuid not null default auth.uid() references auth.users(id) on delete cascade,
  id         text not null check (id ~ '^(settings|setups|skip|[tdw]_[A-Za-z0-9_.-]{1,60})$'),
  data       jsonb not null check (jsonb_typeof(data) = 'object' and pg_column_size(data) <= 60000),
  updated_at timestamptz not null default now(),
  primary key (user_id, id)
);
alter table public.journal_docs enable row level security;
drop policy if exists "own journal" on public.journal_docs;
create policy "own journal" on public.journal_docs for all to authenticated
  using (auth.uid() = user_id) with check (auth.uid() = user_id);

-- Broker connections. secret = the read-only report token, encrypted by the "brokers" function (AES-GCM).
-- No policy on purpose: the app can never read these two tables, only the function (service role) can.
create table if not exists public.broker_links (
  user_id    uuid not null references auth.users(id) on delete cascade,
  broker     text not null check (broker in ('ibkr', 'snap')),
  secret     text not null,
  created_at timestamptz not null default now(),
  tried_at   timestamptz,
  synced_at  timestamptz,
  error      text,
  primary key (user_id, broker)
);
create table if not exists public.broker_execs (
  user_id uuid not null,
  broker  text not null,
  exec_id text not null,
  t       text not null,
  data    jsonb not null,
  primary key (user_id, broker, exec_id),
  foreign key (user_id, broker) references public.broker_links (user_id, broker) on delete cascade
);
alter table public.broker_links enable row level security;
alter table public.broker_execs enable row level security;
revoke all on public.broker_links, public.broker_execs from anon, authenticated;
grant all on public.broker_links, public.broker_execs to service_role;
