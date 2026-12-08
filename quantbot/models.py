"""Small shared data types (kept free of heavy imports)."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class Order:
    venue: str
    symbol: str                      # strategy symbol; adapters translate via VenueCfg.symbol_map
    side: Side
    qty: float                       # always positive
    order_type: str = "market"       # market | limit
    limit_price: float | None = None
    reduce_only: bool = False
    client_id: str = ""
    tag: str = ""
    ref_price: float | None = None   # price used for sizing / paper fills

    @property
    def signed_qty(self) -> float:
        return self.qty if self.side == Side.BUY else -self.qty


@dataclass
class OrderResult:
    ok: bool
    status: str = ""
    order_id: str = ""
    filled_qty: float = 0.0
    avg_price: float = 0.0
    fee: float = 0.0
    message: str = ""


@dataclass
class Snapshot:
    """Account state of one venue. Quantities are signed (short = negative)."""
    venue: str
    equity: float
    cash: float
    positions: dict[str, float] = field(default_factory=dict)
    pending: dict[str, float] = field(default_factory=dict)   # signed qty of open orders
    ok: bool = True
    message: str = ""


@dataclass
class OverlayScore:
    combined: float = 0.0
    insider: float = 0.0
    options: float = 0.0
    institution: float = 0.0
    notes: str = ""
