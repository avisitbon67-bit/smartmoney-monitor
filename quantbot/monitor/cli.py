"""python3 -m quantbot.monitor <command>

  init               write monitor.toml (edit sec_user_agent first)
  doctor             check SEC access, CIKs of the tracked funds, options provider
  collect [--job J]  run collectors once (J = insiders|holders|funds_13f|options|reports|all)
  serve              start the bot (scheduler) + the panel at http://127.0.0.1:8050
  serve --phone      same, reachable from your phone on the home Wi-Fi (installable app, access code)
  export --out F     write a self-contained panel HTML with the current data
  cloud-run          one pass of the cloud bot (GitHub Actions): due jobs + static site in ./site
  export-site        write the installable static site (for GitHub Pages or any static host)
  demo --out F       panel with MADE-UP data (no network needed), to see the layout
  refresh-universe   re-rank the 15 largest per sector by market cap (needs yfinance)
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from pathlib import Path

from .config import load_monitor_config
from .db import MonitorStore, now_utc
from .payload import build_parts, build_payload
from .server import JOBS, Scheduler, post_run, render_html, serve

EXAMPLE = Path(__file__).resolve().parents[2] / "monitor.example.toml"


def _cfg(args):
    path = args.config if Path(args.config).exists() else None
    if path is None and args.cmd not in ("demo",):
        print(f"note: {args.config} not found, using defaults (run `init` to create it)", file=sys.stderr)
    return load_monitor_config(path)


def cmd_init(args) -> int:
    if Path(args.config).exists():
        print(f"{args.config} already exists")
        return 0
    shutil.copy(EXAMPLE, args.config)
    print(f"wrote {args.config}: set sec_user_agent = 'Your Name you@example.com' before collecting")
    return 0


def _need_agent(cfg) -> None:
    if "@" not in cfg.sec_user_agent:
        raise SystemExit("set sec_user_agent (name + e-mail) in monitor.toml: SEC requires it")


def cmd_doctor(args) -> int:
    cfg = _cfg(args)
    _need_agent(cfg)
    from . import collectors as C

    client = C.make_client(cfg)
    ok = True
    try:
        n = len(json.loads(client._get("https://www.sec.gov/files/company_tickers.json")))
        print(f"[ok]   SEC reachable, {n} tickers")
    except Exception as exc:  # noqa: BLE001
        print(f"[fail] SEC: {exc}")
        return 1
    store = MonitorStore(cfg.db_path)
    found = C.sync_companies(client, store, cfg)
    total = len(store.companies())
    print(f"[{'ok' if found == total else 'warn'}]   {found}/{total} companies mapped to a CIK"
          + ("" if found == total else ": " + ", ".join(c["symbol"] for c in store.companies() if not c["cik"])))
    for cik, label in cfg.funds.items():
        try:
            name = client.submissions(int(cik)).get("name", "?")
            f = client.filings(int(cik), ("13F-HR",))[:1]
            print(f"[{'ok' if f else 'warn'}]   fund {cik} '{label}' -> {name}; latest 13F: {f[0].filing_date if f else 'none'}")
            ok &= bool(f)
        except Exception as exc:  # noqa: BLE001
            print(f"[fail] fund {cik} '{label}': {exc}")
            ok = False
    try:
        C.options_provider(cfg)
        print(f"[ok]   options provider: {cfg.options.provider}")
    except RuntimeError as exc:
        print(f"[warn] options: {exc}")
    store.close()
    return 0 if ok else 2


def cmd_collect(args) -> int:
    cfg = _cfg(args)
    _need_agent(cfg)
    store = MonitorStore(cfg.db_path)
    sched = Scheduler(cfg)
    jobs = JOBS if args.job == "all" else (args.job,)
    for j in jobs:
        print(f"-> {j} ...", flush=True)
        sched.run_job(store, j, force=True)
    print("post-run:", post_run(store, cfg))
    for j in store.jobs():
        print(f"   {j['job']:<10} {'ok ' if j['ok'] else 'ERR'} {j['message']}")
    store.close()
    return 0


def phone_token(cfg, rotate: bool = False) -> str:
    """Access code for the phone app: monitor.toml's access_token, else one generated once and kept in the DB."""
    import secrets

    if cfg.access_token and not rotate:
        return cfg.access_token
    store = MonitorStore(cfg.db_path)
    try:
        tok = None if rotate else store.kv_get("access_token")
        if not tok:
            tok = secrets.token_urlsafe(18)
            store.kv_set("access_token", tok)
        return tok
    finally:
        store.close()


def cmd_serve(args) -> int:
    cfg = _cfg(args)
    if args.port:
        cfg.port = args.port
    if args.phone:
        cfg.host = "0.0.0.0"
        cfg.access_token = phone_token(cfg, rotate=args.new_code)
    if not args.no_bot:
        _need_agent(cfg)
    serve(cfg, run_bot=not args.no_bot)
    return 0


def cmd_export(args) -> int:
    cfg = _cfg(args)
    store = MonitorStore(cfg.db_path)
    Path(args.out).write_text(render_html(build_payload(store, cfg)), encoding="utf-8")
    store.close()
    print(f"wrote {args.out}")
    return 0


JOURNAL = Path(__file__).with_name("journal")


def export_site(store, cfg, out: str | Path, parts: dict | None = None, members=None, private_analyses: bool = False) -> Path:
    """Static, installable copy of the panel for any static host (GitHub Pages).

    Public mode: index.html + data.json (core) + insiders/inst/reports.json + px/<SYMBOL>.json.
    Members mode (``members`` = SupabaseCfg): ONLY the app shell; the data goes to private storage."""
    from .server import STATIC

    out = Path(out)
    for stale in ("px", "wide"):
        if (out / stale).exists():
            shutil.rmtree(out / stale)
    for f in out.glob("*.json") if out.exists() else []:
        f.unlink()
    (out / "static").mkdir(parents=True, exist_ok=True)
    if members is None:
        (out / "px").mkdir(parents=True, exist_ok=True)
        (out / "wide").mkdir(parents=True, exist_ok=True)
        parts = parts if parts is not None else build_parts(store, cfg)
        for name, obj in parts.items():
            if name == "core":
                obj = dict(obj)
                obj["next_run"] = store.kv_get("cloud_next_run", {})
                target = out / "data.json"
            else:
                target = out / f"{name}.json"
            target.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        html = render_html(None, mode="static")
        from .server import HTML_NEXT
        if HTML_NEXT.exists():                 # a design waiting for approval is published next to the app
            (out / "preview.html").write_text(render_html(None, mode="static", template=HTML_NEXT), encoding="utf-8")
        else:                                  # nothing pending: old preview links lead to the app
            (out / "preview.html").write_text('<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=./">'
                                              '<script>location.replace("./")</script><a href="./">Lord\'s Alerts</a>', encoding="utf-8")
    else:
        html = render_html(None, mode="members", auth=members.public())
    (out / "index.html").write_text(html, encoding="utf-8")
    shutil.copy(STATIC / "sw.js", out / "sw.js")
    for f in STATIC.iterdir():
        if f.name != "sw.js":
            shutil.copy(f, out / "static" / f.name)
    if members is not None:                             # the trading journal: its own page, same sign-in as the app
        (out / "journal").mkdir(exist_ok=True)
        for f in JOURNAL.iterdir():
            if f.suffix == ".png":
                shutil.copy(f, out / "journal" / f.name)
                continue
            text = f.read_text(encoding="utf-8")
            if f.name == "index.html":
                text = text.replace('<script src="core.js">', '<script src="host.js"></script><script src="core.js">')
            elif f.name == "host.js":
                text = text.replace("/*__AUTH__*/null", json.dumps(members.public()))
            (out / "journal" / f.name).write_text(text, encoding="utf-8")
    from .payload import ANALYSES_DIR                   # the owner's analysis images
    if ANALYSES_DIR.is_dir() and not private_analyses:   # in members mode they are private, in Supabase
        (out / "analyses").mkdir(parents=True, exist_ok=True)
        for f in ANALYSES_DIR.iterdir():
            if f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                shutil.copy(f, out / "analyses" / f.name)
    (out / ".nojekyll").write_text("")
    return out


def after_close(now, last) -> bool:
    """The day's final prices are ready (31 minutes after the close) and were not read yet: the closing report waits for them."""
    from datetime import timedelta
    from .community import NY, trading_day
    from .morning import close_of

    d = now.astimezone(NY).date()
    ready = close_of(d) + timedelta(minutes=31)
    return trading_day(d) and last < ready <= now


def cloud_run(cfg, store, sched, now=None, force: set[str] | None = None) -> list[str]:
    """One pass of the cloud bot: run every job whose interval has elapsed (options keep to US market
    hours plus an end-of-day snapshot), remember when each is next due. Returns the jobs that ran."""
    from datetime import datetime, timedelta, timezone

    now = now or datetime.now(timezone.utc)
    last = {j: t for j, t in (store.kv_get("cloud_last_run", {}) or {}).items() if j in JOBS}      # a job that was taken out leaves its last run behind
    ran = []
    for job in JOBS:
        prev = last.get(job)
        due = (prev is None or job in (force or set()) or (job == "prices" and after_close(now, datetime.fromisoformat(prev)))
               or now >= datetime.fromisoformat(prev) + timedelta(minutes=sched.interval(job) - 2))
        if not due:
            continue
        sched.run_job(store, job, force=False)
        last[job] = now.isoformat()
        ran.append(job)
    if ran:
        post_run(store, cfg)
    store.kv_set("cloud_last_run", last)
    store.kv_set("cloud_next_run", {j: (datetime.fromisoformat(last[j]) + timedelta(minutes=sched.interval(j))).isoformat()
                                    for j in last})
    return ran


def cmd_cloud_run(args) -> int:
    cfg = _cfg(args)
    _need_agent(cfg)
    store = MonitorStore(cfg.db_path)
    try:
        force = {j.strip() for j in (args.force or "").split(",") if j.strip()}
        if "all" in force:
            force = set(JOBS)
        from . import facts
        from .publish import supabase_from_env
        try:                                     # what the owner typed in the app since the last run
            if (own := supabase_from_env()).enabled:
                from . import admin
                admin.load(own, store)
                print(f"article edits: {admin.edits(own, store)}")
                print("stopped by the owner: nothing new is written" if admin.paused(store) else f"facts: {facts.sync(own, store)} new")
        except Exception as exc:  # noqa: BLE001
            print(f"facts: failed ({type(exc).__name__})")
        asks = []
        try:                                     # what the finance sites talk about now: written from an official source, or asked of the owner
            from . import admin, radar
            if own.enabled and not admin.paused(store):
                asks = radar.run(store, force="radar" in force)
        except Exception as exc:  # noqa: BLE001
            print(f"radar: failed ({type(exc).__name__})")
        ran = cloud_run(cfg, store, Scheduler(cfg), force=force)
        print("ran:", ", ".join(ran) or "nothing due")
        for j in store.jobs():
            print(f"   {j['job']:<10} {'ok ' if j['ok'] else 'ERR'} {j['message']}")
        from .publish import tier_files, upload

        sb = supabase_from_env()
        if sb.enabled:
            parts = build_parts(store, cfg)
            from . import payload as pl                 # the owner's analyses: from the private storage
            from .analyses import members_list
            anl, private = members_list(sb, store, pl.load_analyses()["analyses"], pl.ANALYSES_DIR)
            parts["analyses"] = {"analyses": anl}
            from .morning import live
            from .admin import setting
            parts["core"]["brief_hours"] = setting(store, "brief_hours")      # then the strongest story takes its place at the top
            parts["core"]["morning_live"] = live(store)      # members see the morning brief only after the owner's approval
            today = str(parts["core"].get("today") or "")[:10]        # every price file is sent again once a day, whatever was sent before
            try:                                 # what share of the users holds each stock (stock page)
                from .held import held
                parts["core"]["held"] = held(store, sb, today)
                print(f"held: {len(parts['core']['held'])} stocks shown")
            except Exception as exc:  # noqa: BLE001  (never fail the run over this line)
                print(f"held: failed ({type(exc).__name__})")
            sent = store.kv_get("uploaded", {}) or {}
            seen = sent.get("px", {}) if sent.get("day") == today else {}
            try:
                n = upload(sb, tier_files(parts, store.kv_get("cloud_next_run", {})), seen=seen)
            finally:
                store.kv_set("uploaded", {"day": today, "px": seen})
            export_site(store, cfg, args.out, members=sb, private_analyses=private)
            print(f"members mode: {n} files uploaded to private storage; public site = app shell only")
            try:                                 # push notifications for what this run found
                from .push import run_push
                from .admin import paused
                if paused(store):          # what was held back is not poured out at once afterwards
                    store.kv_set("push_since", now_utc())
                else:
                    print(f"push: {run_push(store, sb, anl)} notifications sent")
            except Exception as exc:  # noqa: BLE001  (never fail the run over notifications)
                print(f"push: failed ({type(exc).__name__})")
            try:                                 # the members' own price alerts
                from .push import run_price_alerts
                print(f"price alerts: {run_price_alerts(sb)} reached")
            except Exception as exc:  # noqa: BLE001
                print(f"price alerts: failed ({type(exc).__name__})")
            try:                                 # stop loss / take profit in the members' practice portfolios
                from .push import run_demo_stops
                print(f"demo stops: {run_demo_stops(sb)} reached")
            except Exception as exc:  # noqa: BLE001
                print(f"demo stops: failed ({type(exc).__name__})")
            try:                                 # the AI desks in the members' community
                from .community import run_community
                print("community: stopped" if paused(store) else f"community: {run_community(sb, parts['core'], (parts.get('news') or {}).get('news') or [], lambda s: parts.get('px/' + s))}")
            except Exception as exc:  # noqa: BLE001
                print(f"community: failed ({type(exc).__name__})")
            try:                                 # the morning brief: written once a day, then one line beside each figure that comes out
                from . import morning
                for ed in () if paused(store) else morning.EDS:
                    print(f"{ed}: {morning.run_morning(store, parts['core'], (parts.get('events') or {}).get('events') or {}, ed=ed)}")
                upload(sb, morning.files(store))
            except Exception as exc:  # noqa: BLE001
                print(f"morning: failed ({type(exc).__name__})")
            try:                                 # after the close: is the data itself right? What is wrong is told by admin.alarms below
                from . import datacheck
                print(f"data check: {datacheck.run(store, cfg, parts, force='datacheck' in force)}")
            except Exception as exc:  # noqa: BLE001
                print(f"data check: failed ({type(exc).__name__})")
            try:                                 # the owner's panel: his message to the phones, today's cost, and the panel's own file
                from . import admin
                print(f"broadcast: {admin.broadcast(sb, hold=admin.paused(store))} sent")
                print(f"AI cost of this run: about ${admin.save_cost(store):.3f}")
                pnl = admin.panel(store)
                upload(sb, {"owner/admin.json": pnl, "editor/panel.json": admin.editor_panel(pnl)})
                print("members' messages: %d new, %d answered" % admin.mail(sb))
                print(f"alarms: {', '.join(admin.alarms(sb, store)) or 'none new'}")
            except Exception as exc:  # noqa: BLE001
                print(f"admin: failed ({type(exc).__name__})")
            try:
                from . import admin, push, radar
                upload(sb, {"owner/radar.json": radar.file(store)})
                if asks:
                    print(f"radar: told on {admin.tell(sb, push.owners(sb.url, sb.service_key), *radar.message(asks), 'radar', url='#facts')} devices")
            except Exception as exc:  # noqa: BLE001
                print(f"radar file: failed ({type(exc).__name__})")
            try:
                facts.report(sb, store)
            except Exception as exc:  # noqa: BLE001
                print(f"facts report: failed ({type(exc).__name__})")
        else:
            export_site(store, cfg, args.out)
            print(f"public mode: site written to {args.out}")
    finally:
        store.close()
    return 0


def cmd_watchdog(args) -> int:
    """Runs from a workflow of its own, so that it still works when the bot does not."""
    from .admin import watchdog
    from .publish import supabase_from_env
    if (sb := supabase_from_env()).enabled:
        print("bot:", watchdog(sb))
    return 0


def cmd_export_site(args) -> int:
    cfg = _cfg(args)
    store = MonitorStore(cfg.db_path)
    try:
        export_site(store, cfg, args.out)
    finally:
        store.close()
    print(f"wrote {args.out}/")
    return 0


def cmd_demo(args) -> int:
    from .demo import build_demo

    cfg = _cfg(args)
    store = MonitorStore(":memory:")
    build_demo(store, cfg, seed=args.seed)
    from .demo import build_demo_ai
    build_demo_ai(store, cfg, seed=args.seed)
    post_run(store, cfg)                       # logs the (made-up) alerts so the track-record tab has content
    from .community import demo_posts
    payload = build_payload(store, cfg, demo=True)
    payload["community"] = demo_posts(payload)
    payload["held"] = {s: max(1, 31 - 2 * i) for i, s in enumerate(sorted(payload["companies"], key=lambda s: (s not in ("NVDA", "AAPL", "TSLA"), s))[:20])}
    from .morning import demo_brief
    payload["morning"], payload["facts"] = demo_brief(payload), []
    payload["radar"] = {"asks": [{"id": "0123456789", "at": payload["generated_at"], "sym": "NVDA", "name": "NVIDIA", "title": "מדברים על עסקה חדשה של אנבידיה", "n": 7,
                                  "ask": ["עם איזו חברה, ומה כלול בעסקה?", "באיזה סכום?", "מי הודיע?"], "links": [{"s": "example.com", "u": "https://example.com/"}]}]}
    Path(args.out).write_text(render_html(payload), encoding="utf-8")
    print(f"wrote {args.out} (MADE-UP demo data)")
    return 0


def cmd_refresh_universe(args) -> int:
    from .universe import refresh_universe

    cfg = _cfg(args)
    uni = refresh_universe(cfg.universe, top_n=args.top)
    print("[universe]")
    for sec, syms in uni.items():
        print(f'{sec} = [{", ".join(json.dumps(s) for s in syms)}]')
    print("\n# paste into monitor.toml to use it")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="quantbot.monitor", description="Insider / institutional / options / reports monitor")
    p.add_argument("--log", default="INFO")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--config", default="monitor.toml")
        sp.set_defaults(fn=fn)
        return sp

    add("init", cmd_init, "create monitor.toml")
    add("doctor", cmd_doctor, "check access and configuration")
    sp = add("collect", cmd_collect, "run collectors once")
    sp.add_argument("--job", default="all", choices=[*JOBS, "all"])
    sp = add("serve", cmd_serve, "run the bot and the panel")
    sp.add_argument("--port", type=int)
    sp.add_argument("--no-bot", action="store_true", help="panel only, no collection")
    sp.add_argument("--phone", action="store_true", help="open the panel to phones on the same network (with an access code)")
    sp.add_argument("--new-code", action="store_true", help="with --phone: replace the access code (logs out old phones)")
    sp = add("export", cmd_export, "write a static panel HTML")
    sp.add_argument("--out", default="panel.html")
    sp = add("cloud-run", cmd_cloud_run, "cloud bot: run the jobs that are due, then write the static site")
    sp.add_argument("--out", default="site")
    sp.add_argument("--force", default="", help="comma-separated jobs to run even if not due, or 'all'")
    sp = add("export-site", cmd_export_site, "write the installable static site (index.html + data.json)")
    sp.add_argument("--out", default="site")
    add("watchdog", cmd_watchdog, "tell the owner when the cloud bot stopped running")
    sp = add("demo", cmd_demo, "panel with made-up data")
    sp.add_argument("--out", default="panel-demo.html")
    sp.add_argument("--seed", type=int, default=11)
    sp = add("refresh-universe", cmd_refresh_universe, "re-rank top companies per sector")
    sp.add_argument("--top", type=int, default=15)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log.upper(), logging.INFO), format="%(asctime)s %(levelname)s %(message)s")
    return int(args.fn(args) or 0)
