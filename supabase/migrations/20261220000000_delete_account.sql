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
