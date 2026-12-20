-- "התיק שלי": holdings (shares and average buy price) and the practice portfolio, kept with the member's symbols.
-- Same row and the same row-level security as the symbols: each member reads and writes only their own.
alter table public.watchlists add column if not exists portfolio jsonb;
alter table public.watchlists drop constraint if exists watchlists_portfolio_size;
alter table public.watchlists add constraint watchlists_portfolio_size check (portfolio is null or pg_column_size(portfolio) <= 200000);
