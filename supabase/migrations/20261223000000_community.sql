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
