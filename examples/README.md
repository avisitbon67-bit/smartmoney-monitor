# Examples

* `../config.example.toml` — a fully commented configuration (paper venues by default; Alpaca and ccxt blocks are commented out).
* CSV layout expected by the bot and the backtester: `data/<asset_class>/<SYMBOL>.csv`, columns
  `date,open,high,low,close,volume` and, when you have it, `adj_close` (split/dividend adjusted; strongly recommended).
  Crypto symbols with a slash are stored with `-` (e.g. `BTC-USDT.csv`).
* Options CSV for `[overlay.options] provider = "csv"`: columns
  `asof,underlying,expiry,strike,right,volume,open_interest,bid,ask,last,underlying_price`.
* CUSIP map CSV for 13F (optional, replaces OpenFIGI): columns `cusip,symbol`.
* Generate synthetic data to try the machinery: `python -m quantbot demo`, or in Python
  `from quantbot.synthetic import make_bars; from quantbot.data import save_bars_csv`.
