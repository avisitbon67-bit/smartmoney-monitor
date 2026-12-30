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

-- ===== 20261223000000_community.sql =====
-- Community ("הקהילה"): a chat between paying members, with the AI desks posting in it.
-- Who may read and write: any active plan (level >= 1) and the owner. The database decides, not the page.
--   * a member writes only as themself: name, role, time and likes are set here, never taken from the app
--   * the AI desks post with the service role, and only they (and it) can carry role 'ai' or a source link
--   * links, phone numbers and invitations to outside groups are refused (that is how pump groups recruit)
--   * three different members reporting a post hide it until the owner decides; the owner can delete and suspend
-- Everything a member wrote is deleted with their account (on delete cascade).

create table if not exists public.community_members (
  user_id      uuid primary key references auth.users(id) on delete cascade,
  nick         text not null check (char_length(nick) between 2 and 20),
  rules_at     timestamptz not null default now(),
  banned_until timestamptz,
  created_at   timestamptz not null default now()
);
create unique index if not exists community_nick on public.community_members (lower(nick));

create table if not exists public.community_posts (
  id         bigint generated always as identity primary key,
  user_id    uuid references auth.users(id) on delete cascade,      -- null: an AI desk
  role       text not null default 'member' check (role in ('member', 'owner', 'ai')),
  writer     text check (writer in ('macro', 'tech', 'israel', 'energy', 'health', 'money', 'scan')),
  nick       text not null,
  kind       text not null default 'chat' check (kind in ('chat', 'mood', 'learn', 'scan', 'idea')),
  body       text not null check (char_length(body) between 1 and 1000),
  data       jsonb,                                                 -- scanner posts: {t, hits, of, sym, lv}; learn posts: {t}
  reply_to   bigint references public.community_posts(id) on delete set null,
  slot       text unique,                                           -- AI posts: one per time slot, even if a run repeats
  likes      int not null default 0,
  reports    int not null default 0,
  hidden     boolean not null default false,
  created_at timestamptz not null default now(),
  check ((role = 'ai') = (user_id is null and writer is not null))
);
create index if not exists community_posts_user on public.community_posts (user_id, created_at desc);

create table if not exists public.community_likes (
  post_id bigint not null references public.community_posts(id) on delete cascade,
  user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
  primary key (post_id, user_id)
);
create table if not exists public.community_reports (
  post_id    bigint not null references public.community_posts(id) on delete cascade,
  user_id    uuid not null default auth.uid() references auth.users(id) on delete cascade,
  created_at timestamptz not null default now(),
  primary key (post_id, user_id)
);
create table if not exists public.community_blocks (
  user_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
  blocked uuid not null references auth.users(id) on delete cascade,
  primary key (user_id, blocked)
);

create or replace function public.is_owner()
returns boolean language sql stable set search_path = public as $$
  select coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') = 'owner';
$$;

-- text that members may not post: links, outside groups, phone numbers
create or replace function public.community_refused(t text)
returns boolean language sql immutable set search_path = public as $$
  select t ~* '(https?:|www\.|t\.me|wa\.me|bit\.ly|discord\.gg|[a-z0-9-]+\.(com|net|org|io|me|co|gg|ly|app|xyz|info|link|site|online|club|vip|biz)(/|[^a-z0-9]|$))'
      or t ~* '(whats\s?app|telegram|וו?אטסא?פ|טלגרם)'
      or regexp_replace(t, '[\s().-]', '', 'g') ~ '(\+?972|0)5[0-9]{8}';
$$;

-- joining: a nickname (not the full name) and agreeing to the rules
create or replace function public.community_join(p_nick text)
returns text language plpgsql security definer set search_path = public as $$
declare n text := regexp_replace(btrim(coalesce(p_nick, '')), '\s+', ' ', 'g');
begin
  if auth.uid() is null or plan_level() < 1 then raise exception 'no_plan'; end if;
  if char_length(n) not between 2 and 20 or n !~ '^[A-Za-z0-9א-ת _''"״׳.-]+$' or community_refused(n) then raise exception 'bad_nick'; end if;
  -- nobody poses as the app, its owner or an AI desk
  if not is_owner() and (n ~* '(lord|admin|support|מנהל|תמיכה|הנהלה|צוות|כתב|סורק|סט אפ|סיטבון|\mAI\M)'
     or n in ('אורי', 'נועה', 'יונתן', 'תמר', 'דניאל', 'מיכל', 'אבי')) then raise exception 'nick_reserved'; end if;
  insert into community_members (user_id, nick) values (auth.uid(), n)
    on conflict (user_id) do update set nick = excluded.nick;
  return n;
exception when unique_violation then raise exception 'nick_taken';
end;
$$;

create or replace function public.community_before_post()
returns trigger language plpgsql security definer set search_path = public as $$
declare m community_members; n int;
begin
  if coalesce(auth.role(), '') = 'service_role' then return new; end if;     -- the bot: an AI desk
  select * into m from community_members where user_id = auth.uid();
  if m.user_id is null then raise exception 'not_joined'; end if;
  if m.banned_until > now() then raise exception 'suspended'; end if;
  new.user_id := auth.uid(); new.nick := m.nick; new.writer := null; new.data := null; new.slot := null;
  new.role := case when is_owner() then 'owner' else 'member' end;
  if new.kind not in ('chat', 'idea') then raise exception 'bad_kind'; end if;      -- moods, terms and setups are not written by members
  new.likes := 0; new.reports := 0; new.hidden := false; new.created_at := now();
  new.body := btrim(new.body);
  if new.body = '' then raise exception 'empty'; end if;
  if not is_owner() then
    if community_refused(new.body) then raise exception 'refused_link'; end if;
    perform pg_advisory_xact_lock(hashtext('community' || auth.uid()::text));   -- parallel requests are counted too
    select count(*) into n from community_posts where user_id = auth.uid() and created_at > now() - interval '1 minute';
    if n >= 6 then raise exception 'too_fast'; end if;
    select count(*) into n from community_posts where user_id = auth.uid() and created_at > now() - interval '1 day';
    if n >= 150 then raise exception 'too_many'; end if;
    if exists (select 1 from community_posts where user_id = auth.uid() and body = new.body and created_at > now() - interval '10 minutes')
      then raise exception 'repeat'; end if;
  end if;
  return new;
end;
$$;
drop trigger if exists community_before_post on public.community_posts;
create trigger community_before_post before insert on public.community_posts for each row execute function public.community_before_post();

create or replace function public.community_count_like()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  if tg_op = 'INSERT' then update community_posts set likes = likes + 1 where id = new.post_id;
  else update community_posts set likes = greatest(0, likes - 1) where id = old.post_id; end if;
  return null;
end;
$$;
drop trigger if exists community_count_like on public.community_likes;
create trigger community_count_like after insert or delete on public.community_likes for each row execute function public.community_count_like();

create or replace function public.community_count_report()
returns trigger language plpgsql security definer set search_path = public as $$
begin
  -- a post the owner already cleared (reports < 0) is not hidden again
  update community_posts set reports = reports + 1, hidden = hidden or (reports >= 2 and role = 'member')
    where id = new.post_id and reports >= 0;
  return null;
end;
$$;
drop trigger if exists community_count_report on public.community_reports;
create trigger community_count_report after insert on public.community_reports for each row execute function public.community_count_report();

-- the owner's tools: delete a post, clear reports, suspend its author for N days (0 = lift)
create or replace function public.community_mod(p_post bigint, p_action text, p_days int default 7)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not is_owner() then raise exception 'owner only'; end if;
  if p_action = 'delete' then delete from community_posts where id = p_post;
  elsif p_action = 'clear' then update community_posts set hidden = false, reports = -1 where id = p_post;
  elsif p_action = 'suspend' then
    update community_members set banned_until = case when p_days > 0 then now() + make_interval(days => p_days) end
      where user_id = (select user_id from community_posts where id = p_post);
  else raise exception 'unknown action'; end if;
end;
$$;

alter table public.community_members enable row level security;
alter table public.community_posts   enable row level security;
alter table public.community_likes   enable row level security;
alter table public.community_reports enable row level security;
alter table public.community_blocks  enable row level security;

-- start from nothing: only the columns a member may fill can be written at all
revoke all on public.community_members, public.community_posts, public.community_likes, public.community_reports, public.community_blocks from anon, authenticated;
grant select on public.community_members, public.community_posts, public.community_likes, public.community_reports, public.community_blocks to authenticated;
grant insert (kind, body, reply_to) on public.community_posts to authenticated;
grant insert (post_id) on public.community_likes, public.community_reports to authenticated;
grant insert (blocked) on public.community_blocks to authenticated;
grant delete on public.community_posts, public.community_likes, public.community_blocks to authenticated;
grant all on public.community_members, public.community_posts, public.community_likes, public.community_reports, public.community_blocks to service_role;

drop policy if exists "own membership" on public.community_members;
create policy "own membership" on public.community_members for select to authenticated using (user_id = auth.uid());
drop policy if exists "members read" on public.community_posts;
create policy "members read" on public.community_posts for select to authenticated using (
  public.plan_level() >= 1 and (not hidden or user_id = auth.uid() or public.is_owner())
  and not exists (select 1 from public.community_blocks b where b.user_id = auth.uid() and b.blocked = community_posts.user_id));
drop policy if exists "members write" on public.community_posts;
create policy "members write" on public.community_posts for insert to authenticated with check (public.plan_level() >= 1 and user_id = auth.uid());
drop policy if exists "own post delete" on public.community_posts;
create policy "own post delete" on public.community_posts for delete to authenticated using (user_id = auth.uid());
drop policy if exists "own likes" on public.community_likes;
create policy "own likes" on public.community_likes for select to authenticated using (user_id = auth.uid());
drop policy if exists "like" on public.community_likes;
create policy "like" on public.community_likes for insert to authenticated with check (
  user_id = auth.uid() and public.plan_level() >= 1 and exists (select 1 from public.community_posts p where p.id = post_id));
drop policy if exists "unlike" on public.community_likes;
create policy "unlike" on public.community_likes for delete to authenticated using (user_id = auth.uid());
drop policy if exists "own reports" on public.community_reports;
create policy "own reports" on public.community_reports for select to authenticated using (user_id = auth.uid());
drop policy if exists "report" on public.community_reports;
create policy "report" on public.community_reports for insert to authenticated with check (
  user_id = auth.uid() and public.plan_level() >= 1
  and exists (select 1 from public.community_posts p where p.id = post_id and p.user_id is distinct from auth.uid()));
drop policy if exists "own blocks" on public.community_blocks;
create policy "own blocks" on public.community_blocks for select to authenticated using (user_id = auth.uid());
drop policy if exists "block" on public.community_blocks;
create policy "block" on public.community_blocks for insert to authenticated with check (user_id = auth.uid() and blocked <> auth.uid());
drop policy if exists "unblock" on public.community_blocks;
create policy "unblock" on public.community_blocks for delete to authenticated using (user_id = auth.uid());

revoke all on function public.community_join(text), public.community_mod(bigint, text, int), public.community_before_post(),
  public.community_count_like(), public.community_count_report() from public, anon;
grant execute on function public.community_join(text), public.community_mod(bigint, text, int) to authenticated;
grant execute on function public.is_owner(), public.community_refused(text) to authenticated, service_role;

-- live updates while the window is open (row level security applies to them too)
do $$ begin
  if exists (select 1 from pg_publication where pubname = 'supabase_realtime')
     and not exists (select 1 from pg_publication_tables where pubname = 'supabase_realtime' and tablename = 'community_posts') then
    alter publication supabase_realtime add table public.community_posts;
  end if;
end $$;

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

-- The owner account needs a second factor (authenticator app). From here on a password alone, even the right one,
-- opens nothing of the owner's: no control panel, no paid data, no publishing, no portfolio, no journal.
-- Run this only AFTER the owner has set up the code in the app. It stops by itself if that has not been done.
-- Lost phone: delete the owner's row in auth.mfa_factors from the Supabase dashboard, sign in, set up again.
do $$
begin
  if exists (select 1 from auth.users where raw_app_meta_data ->> 'role' = 'owner')
     and exists (select 1 from auth.users u where u.raw_app_meta_data ->> 'role' = 'owner'
                 and not exists (select 1 from auth.mfa_factors f where f.user_id = u.id and f.status = 'verified')) then
    raise exception 'STOP: set up the code in the app first (Account > Two-step sign-in). Nothing was changed.';
  end if;
end $$;

create or replace function public.is_owner()
returns boolean language sql stable set search_path = public as $$
  select coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') = 'owner' and coalesce(auth.jwt() ->> 'aal', '') = 'aal2';
$$;

create or replace function public.plan_level()
returns int language sql stable security definer set search_path = public as $$
  select case when public.is_owner() then 99
              when coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') = 'owner' then 0
              else coalesce((
      select case plan when 'news' then 1 when 'insiders' then 2 when 'pro' then 3 end
      from public.subscriptions
      where user_id = auth.uid() and status = 'active' and current_period_end + interval '3 days' > now()
    ), 0) end;
$$;

-- members: always true. The owner: only after the code.
create or replace function public.second_step_ok()
returns boolean language sql stable set search_path = public as $$
  select coalesce(auth.jwt() -> 'app_metadata' ->> 'role', '') <> 'owner' or coalesce(auth.jwt() ->> 'aal', '') = 'aal2';
$$;
revoke all on function public.second_step_ok() from public;
grant execute on function public.second_step_ok() to anon, authenticated, service_role;

-- restrictive: added on top of the existing "own row" rules, never opens anything by itself
do $$
declare t text;
begin
  foreach t in array array['watchlists', 'price_alerts', 'push_subs', 'journal_docs', 'subscriptions'] loop
    if to_regclass('public.' || t) is not null then
      execute format('drop policy if exists "second step" on public.%I', t);
      execute format('create policy "second step" on public.%I as restrictive for all to authenticated using (public.second_step_ok()) with check (public.second_step_ok())', t);
    end if;
  end loop;
end $$;

-- two small findings of Supabase's own security check
alter function public.folder_level(text) set search_path = public;
do $$ begin
  if to_regprocedure('public.rls_auto_enable()') is not null then
    revoke execute on function public.rls_auto_enable() from public, anon, authenticated;
  end if;
end $$;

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
