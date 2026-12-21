"""Prints the economic calendar from the official sources (this week and next, Israel time). Optional: a UTC time to pretend it is now."""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quantbot.monitor import econ                    # noqa: E402
from quantbot.monitor.db import MonitorStore         # noqa: E402

now = datetime.fromisoformat(sys.argv[1]).replace(tzinfo=timezone.utc) if len(sys.argv) > 1 else datetime.now(timezone.utc)
st = MonitorStore(":memory:")
econ.job_econ(st, now=now)
for e in econ.econ_block(st)["events"]:
    t = datetime.fromisoformat(e["t"].replace("Z", "+00:00")).astimezone(econ.IL)
    print(f"{t:%a %d.%m %H:%M}  {e['imp']:<7} {e['en']:<44} a={e['a'] or '-':<14} p={e['p'] or '-':<14} {e.get('per', ''):<11} {e['he']}")
