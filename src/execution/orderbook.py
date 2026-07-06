"""
OrderBook — maintains current top-of-book state from snapshot updates.

Only stores what the strategy and engine actually need (best bid/ask + qty).
The full 20-level snapshot row is kept for reference but not parsed deeply.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class OrderBookState:
    """Current best bid/ask state derived from the latest orderbook snapshot."""
    ts: int = 0
    best_bid: float = float("nan")
    best_ask: float = float("nan")
    bid_qty_0: float = float("nan")
    ask_qty_0: float = float("nan")

    @property
    def mid_price(self) -> float:
        return (self.best_bid + self.best_ask) / 2.0

    @property
    def spread(self) -> float:
        return self.best_ask - self.best_bid

    @property
    def is_valid(self) -> bool:
        return (
            self.best_bid == self.best_bid  # not nan
            and self.best_ask == self.best_ask
            and self.best_bid < self.best_ask
        )


class OrderBook:
    """
    Lightweight orderbook tracker.

    Updated once per orderbook snapshot event. Provides current BBO
    to the engine and strategy via get_state().
    """

    def __init__(self) -> None:
        self._state = OrderBookState()

    def update(
        self,
        ts: int,
        best_bid: float,
        best_ask: float,
        bid_qty_0: float,
        ask_qty_0: float,
    ) -> None:
        self._state = OrderBookState(
            ts=ts,
            best_bid=best_bid,
            best_ask=best_ask,
            bid_qty_0=bid_qty_0,
            ask_qty_0=ask_qty_0,
        )

    def get_state(self) -> OrderBookState:
        return self._state
