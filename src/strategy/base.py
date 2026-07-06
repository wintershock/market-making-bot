"""
Strategy interface definitions.

All concrete strategies must inherit from BaseStrategy and implement
generate_quotes() and should_cancel(). The backtest engine calls these
methods and never embeds any strategy logic itself.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


# ── Order primitives ─────────────────────────────────────────────────────────

class Side(str, Enum):
    BID = "bid"
    ASK = "ask"


@dataclass
class Order:
    side: Side
    price: float
    qty: float
    ts_placed: int          # nanosecond timestamp when the order was placed
    order_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    filled_qty: float = 0.0
    ts_active: int = 0                          # order becomes fillable at this ts (ts_placed + order_latency)
    cancel_effective_ts: Optional[int] = None   # set once cancel is requested; order remains fillable until this ts
    queue_ahead: float = 0.0                    # simulated queue depth ahead of us (queue model); 0 = front of queue

    @property
    def remaining_qty(self) -> float:
        return max(0.0, self.qty - self.filled_qty)

    @property
    def is_fully_filled(self) -> bool:
        return self.remaining_qty <= 1e-12

    def __repr__(self) -> str:
        return (f"Order({self.order_id} {self.side.value} "
                f"px={self.price:.4f} qty={self.remaining_qty:.6f})")


@dataclass
class Fill:
    order_id: str
    side: Side
    price: float
    qty: float
    ts: int                 # nanosecond timestamp of the fill


# ── Market state snapshot passed to strategy ─────────────────────────────────

@dataclass
class MarketState:
    ts: int                 # current event timestamp (ns)
    best_bid: float         # bid_price_0
    best_ask: float         # ask_price_0
    bid_qty_0: float        # top-of-book bid quantity
    ask_qty_0: float        # top-of-book ask quantity
    inventory: float        # current net position in base asset (ETH)
    funding_rate: float     # latest funding rate

    @property
    def mid_price(self) -> float:
        return (self.best_bid + self.best_ask) / 2.0

    @property
    def microprice(self) -> float:
        """Quantity-weighted mid price (Stoikov microprice)."""
        total = self.bid_qty_0 + self.ask_qty_0
        if total == 0:
            return self.mid_price
        return (self.best_bid * self.ask_qty_0 + self.best_ask * self.bid_qty_0) / total

    @property
    def spread(self) -> float:
        return self.best_ask - self.best_bid

    @property
    def obi(self) -> float:
        """Order book imbalance: (bid_qty - ask_qty) / (bid_qty + ask_qty), in [-1, 1]."""
        total = self.bid_qty_0 + self.ask_qty_0
        if total == 0:
            return 0.0
        return (self.bid_qty_0 - self.ask_qty_0) / total


# ── Abstract base strategy ───────────────────────────────────────────────────

class BaseStrategy(ABC):
    """
    Contract between strategy and backtest engine.

    The engine calls:
      - generate_quotes(state)  on every orderbook update
      - should_cancel(order, state)  for each open order on every update

    The strategy must NOT store mutable engine state; it only reads MarketState.
    """

    @abstractmethod
    def generate_quotes(self, state: MarketState) -> List[Order]:
        """
        Return a list of new limit orders to place given the current market state.

        May return an empty list (no quoting desired at this moment).
        """
        ...

    @abstractmethod
    def should_cancel(self, order: Order, state: MarketState) -> bool:
        """
        Return True if the given open order should be cancelled.

        Called for every open order on every orderbook update.
        """
        ...

    def on_fill(self, fill: Fill, state: MarketState) -> None:
        """
        Optional hook called when one of this strategy's orders is filled.
        Default: no-op. Override in concrete strategies if needed.
        """
        pass

    def on_market_trade(self, ts: int, price: float, size: float,
                         is_maker_ask: int, state: MarketState) -> None:
        """
        Optional hook called for every market trade event (not just our own fills).
        Useful for risk signals such as large-trade detection. Default: no-op.
        """
        pass
