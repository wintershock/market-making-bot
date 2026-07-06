"""
StubStrategy — fixed symmetric spread placeholder.

Purpose: verify the backtest engine skeleton end-to-end.
This is NOT a real market-making strategy; it ignores inventory,
volatility, and funding rate. Day 2 will replace it with a
proper implementation.

Quoting logic:
  bid = mid - half_spread
  ask = mid + half_spread

Cancel logic:
  cancel if the order price drifts more than stale_threshold from current mid.
"""

from __future__ import annotations

from typing import List

from src.strategy.base import BaseStrategy, MarketState, Order, Fill, Side


class StubStrategy(BaseStrategy):
    """
    Minimal placeholder strategy for engine validation only.

    Parameters
    ----------
    half_spread : float
        Half-spread in price units (USD). bid = mid - half_spread, ask = mid + half_spread.
    order_qty : float
        Size (in ETH) of each limit order.
    stale_threshold : float
        Cancel an open order if |order_price - mid| deviates by more than this.
        Defaults to 3 * half_spread.
    """

    def __init__(
        self,
        half_spread: float = 0.5,
        order_qty: float = 0.1,
        stale_threshold: float | None = None,
    ) -> None:
        self.half_spread = half_spread
        self.order_qty = order_qty
        self.stale_threshold = stale_threshold if stale_threshold is not None else 3 * half_spread

    def generate_quotes(self, state: MarketState) -> List[Order]:
        mid = state.mid_price
        bid_px = round(mid - self.half_spread, 8)
        ask_px = round(mid + self.half_spread, 8)

        return [
            Order(side=Side.BID, price=bid_px, qty=self.order_qty, ts_placed=state.ts),
            Order(side=Side.ASK, price=ask_px, qty=self.order_qty, ts_placed=state.ts),
        ]

    def should_cancel(self, order: Order, state: MarketState) -> bool:
        mid = state.mid_price
        return abs(order.price - mid) > self.stale_threshold
