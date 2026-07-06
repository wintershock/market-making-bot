"""
BacktestEngine — event-driven backtest loop.

Architecture:
  - Merges orderbook / trade / funding rows into a single chronological
    event stream sorted by timestamp.
  - On each event, updates the relevant module and calls into the strategy
    via the BaseStrategy interface.
  - The engine never contains strategy logic; it only orchestrates modules.

Event dispatch:
  ORDERBOOK → update OrderBook state
              → call strategy.should_cancel() for each open order
              → call strategy.generate_quotes() for new orders
              → record portfolio snapshot (configurable interval)
  TRADE     → call order_manager.process_trade() → apply fills to portfolio
              → notify strategy.on_fill()
  FUNDING   → update current funding rate
              → call portfolio.apply_funding()
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Iterator, List, Optional

import polars as pl

from src.execution.orderbook import OrderBook
from src.execution.order_manager import OrderManager
from src.portfolio.portfolio import Portfolio, PortfolioSnapshot
from src.strategy.base import BaseStrategy, MarketState

logger = logging.getLogger(__name__)


# ── Event representation ─────────────────────────────────────────────────────

OB_EVENT = 0
TRADE_EVENT = 1
FUNDING_EVENT = 2


@dataclass
class _OBEvent:
    ts: int
    best_bid: float
    best_ask: float
    bid_qty_0: float
    ask_qty_0: float


@dataclass
class _TradeEvent:
    ts: int
    price: float
    size: float
    is_maker_ask: int


@dataclass
class _FundingEvent:
    ts: int
    funding_rate: float


# ── Event stream builder ─────────────────────────────────────────────────────

def _build_event_stream(
    ob: pl.DataFrame,
    trades: pl.DataFrame,
    fundings: pl.DataFrame,
) -> Iterator[tuple]:
    """
    Merge the three dataframes into a single sorted event stream.
    Yields (ts, event_type, event_object) tuples in ascending timestamp order.

    Uses a k-way merge over pre-sorted iterators to avoid materializing
    a huge combined frame.
    """
    import heapq

    ob_sorted = ob.sort("datetime")
    tr_sorted = trades.sort("datetime")
    fn_sorted = fundings.sort("datetime")

    def ob_iter():
        for row in ob_sorted.iter_rows(named=True):
            yield (
                row["datetime"],
                OB_EVENT,
                _OBEvent(
                    ts=row["datetime"],
                    best_bid=row["bid_price_1"],
                    best_ask=row["ask_price_1"],
                    bid_qty_0=row["bid_qty_1"],
                    ask_qty_0=row["ask_qty_1"],
                ),
            )

    def trade_iter():
        for row in tr_sorted.iter_rows(named=True):
            yield (
                row["datetime"],
                TRADE_EVENT,
                _TradeEvent(
                    ts=row["datetime"],
                    price=row["price"],
                    size=row["size"],
                    is_maker_ask=int(row["is_maker_ask"]),
                ),
            )

    def funding_iter():
        for row in fn_sorted.iter_rows(named=True):
            yield (
                row["datetime"],
                FUNDING_EVENT,
                _FundingEvent(
                    ts=row["datetime"],
                    funding_rate=row["funding_rate"],
                ),
            )

    return heapq.merge(ob_iter(), trade_iter(), funding_iter(), key=lambda x: x[0])


# ── Engine ───────────────────────────────────────────────────────────────────

class BacktestEngine:
    """
    Event-driven backtest engine.

    Parameters
    ----------
    strategy : BaseStrategy
        Any concrete implementation of BaseStrategy (e.g. StubStrategy).
    maker_fee : float
        Maker rebate rate (negative = receive).
    taker_fee : float
        Taker fee rate.
    max_inventory : float
        Hard inventory limit; strategy quotes are skipped if breached.
    snapshot_every_n_ob : int
        Record a portfolio snapshot every N orderbook events (default 1000).
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        maker_fee: float = -0.0001,
        taker_fee: float = 0.0005,
        max_inventory: float = 5.0,
        snapshot_every_n_ob: int = 1000,
        order_latency_ms: float = 0.0,
        cancel_latency_ms: float = 0.0,
        funding_settlement_interval_h: float = 8.0,
        queue_position_frac: float = 0.0,
    ) -> None:
        self.strategy = strategy
        self.max_inventory = max_inventory
        self.queue_position_frac = queue_position_frac
        self.snapshot_every_n_ob = snapshot_every_n_ob
        self.funding_settlement_interval_ns = int(funding_settlement_interval_h * 3600 * 1e9)

        self.ob = OrderBook()
        self.order_manager = OrderManager(
            maker_fee=maker_fee,
            taker_fee=taker_fee,
            order_latency_ns=int(order_latency_ms * 1_000_000),
            cancel_latency_ns=int(cancel_latency_ms * 1_000_000),
        )
        self.portfolio = Portfolio(maker_fee=maker_fee, taker_fee=taker_fee)

        self._current_funding: float = 0.0
        self._ob_event_count: int = 0
        self._last_ts: int = 0
        self._next_settlement_ts: int = 0

    def run(
        self,
        ob_df: pl.DataFrame,
        trades_df: pl.DataFrame,
        fundings_df: pl.DataFrame,
    ) -> List[PortfolioSnapshot]:
        """
        Run the backtest over one day of data.

        Returns the list of portfolio snapshots recorded during the run.
        """
        event_stream = _build_event_stream(ob_df, trades_df, fundings_df)

        for ts, event_type, event in event_stream:
            self._last_ts = ts
            if event_type == OB_EVENT:
                self._handle_ob(event)
            elif event_type == TRADE_EVENT:
                self._handle_trade(event)
            elif event_type == FUNDING_EVENT:
                self._handle_funding(event)

        # Cancel all remaining open orders at session end
        self.order_manager.cancel_all(ts=self._last_ts)
        self.order_manager.sweep(ts=self._last_ts)

        return self.portfolio.history()

    # ── Event handlers ───────────────────────────────────────────────────────

    def _handle_ob(self, event: _OBEvent) -> None:
        self.ob.update(
            ts=event.ts,
            best_bid=event.best_bid,
            best_ask=event.best_ask,
            bid_qty_0=event.bid_qty_0,
            ask_qty_0=event.ask_qty_0,
        )
        ob_state = self.ob.get_state()
        if not ob_state.is_valid:
            return

        market_state = MarketState(
            ts=event.ts,
            best_bid=ob_state.best_bid,
            best_ask=ob_state.best_ask,
            bid_qty_0=ob_state.bid_qty_0,
            ask_qty_0=ob_state.ask_qty_0,
            inventory=self.portfolio.inventory,
            funding_rate=self._current_funding,
        )

        # Finalize any pending cancellations whose latency window has elapsed
        self.order_manager.sweep(event.ts)

        # Cancel stale orders (strategy-driven)
        for order in self.order_manager.open_orders():
            if self.strategy.should_cancel(order, market_state):
                self.order_manager.cancel(order, ts=event.ts)

        # Enforce inventory hard limit: cancel orders that would worsen breached position
        inv = self.portfolio.inventory
        if inv >= self.max_inventory:
            for order in self.order_manager.open_orders():
                if order.side.value == "bid":
                    self.order_manager.cancel(order, ts=event.ts)
        elif inv <= -self.max_inventory:
            for order in self.order_manager.open_orders():
                if order.side.value == "ask":
                    self.order_manager.cancel(order, ts=event.ts)

        # Generate new quotes (only if inventory within limit)
        if abs(self.portfolio.inventory) <= self.max_inventory:
            new_orders = self.strategy.generate_quotes(market_state)
            for order in new_orders:
                if self.queue_position_frac > 0:
                    if order.side.value == "bid":
                        order.queue_ahead = ob_state.bid_qty_0 * self.queue_position_frac
                    else:
                        order.queue_ahead = ob_state.ask_qty_0 * self.queue_position_frac
                self.order_manager.place(order, ts=event.ts)

        # Periodic snapshot
        self._ob_event_count += 1
        if self._ob_event_count % self.snapshot_every_n_ob == 0:
            self.portfolio.snapshot(ts=event.ts, mid_price=ob_state.mid_price)

    def _handle_trade(self, event: _TradeEvent) -> None:
        fills = self.order_manager.process_trade(
            ts=event.ts,
            price=event.price,
            size=event.size,
            is_maker_ask=event.is_maker_ask,
        )
        if fills:
            self.portfolio.apply_fills(fills)

        ob_state = self.ob.get_state()
        if ob_state.is_valid:
            market_state = MarketState(
                ts=event.ts,
                best_bid=ob_state.best_bid,
                best_ask=ob_state.best_ask,
                bid_qty_0=ob_state.bid_qty_0,
                ask_qty_0=ob_state.ask_qty_0,
                inventory=self.portfolio.inventory,
                funding_rate=self._current_funding,
            )
            for fill in fills:
                self.strategy.on_fill(fill, market_state)
            # Notify strategy of every market trade (not just own fills) for risk signals
            self.strategy.on_market_trade(
                ts=event.ts, price=event.price, size=event.size,
                is_maker_ask=event.is_maker_ask, state=market_state,
            )

    def _handle_funding(self, event: _FundingEvent) -> None:
        self._current_funding = event.funding_rate

        if event.ts >= self._next_settlement_ts:
            ob_state = self.ob.get_state()
            mid = ob_state.mid_price if ob_state.is_valid else 0.0
            self.portfolio.apply_funding(
                funding_rate=event.funding_rate,
                mid_price=mid,
                ts=event.ts,
            )
            self._next_settlement_ts = (
                (event.ts // self.funding_settlement_interval_ns + 1)
                * self.funding_settlement_interval_ns
            )
