import sys
sys.path.insert(0,'.')
from datetime import datetime,timezone
from quantbot.monitor import econ_sources as S
print("OUT",S.fetch_group("crude",datetime.now(timezone.utc)))
