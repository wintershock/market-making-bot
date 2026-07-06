"""
OrderManager — manages open limit orders and processes fill events.

Fill logic with optional queue model:
  - Trade with is_maker_ask=1 (taker is buyer, lifts ask):
      fill our open ASK orders where order.price <= trade_price
  - Trade with is_maker_ask=0 (taker is seller, hits bid):
      fill our open BID orders where order.price >= trade_price

Queue position model (order.queue_ahead > 0):
  Each order carries a queue_ahead value set at placement time:
    queue_ahead = ob_qty_at_level * queue_position_frac
  A trade first depletes queue_ahead before reaching our order.
  queue_ahead = 0 (default) → front-of-queue optimistic assumption.

Partial fills are supported: fill_qty = min(order.remaining_qty, trade_size_left).

Latency modeling (Day 2):
  - order_latency_ns: an order placed at ts is only fillable once ts_active = ts + order_latency_ns.
  - cancel_latency_ns: a cancel requested at ts only takes effect at ts + cancel_latency_ns;
    the order remains fillable during this window (models real-world cancel-in-flight risk).
    If cancel_latency_ns == 0 (default), cancellation is immediate (Day 1 behaviour).

Audit log: every place/cancel/fill is recorded with a timestamp for post-hoc analysis
(outputs/order_and_fill_logs/).
"""

from __future__ import annotations

from typing import Dict, List, Optional

from src.strategy.base import Fill, Order, Side


class OrderManager:
    """
    Tracks open orders and matches them against incoming trade events.
    """

    def __init__(
        self,
        maker_fee: float = -0.0001,
        taker_fee: float = 0.0005,
        order_latency_ns: int = 0,
        cancel_latency_ns: int = 0,
    ) -> None:
        self.maker_fee = maker_fee
        self.taker_fee = taker_fee
        self.order_latency_ns = order_latency_ns
        self.cancel_latency_ns = cancel_latency_ns
        self._open: Dict[str, Order] = {}       # order_id -> Order
        self._fills: List[Fill] = []             # chronological fill log
        self._cancelled: List[Order] = []
        self._audit: List[dict] = []             # unified audit trail

    # ── Order lifecycle ──────────────────────────────────────────────────────

    def place(self, order: Order, ts: Optional[int] = None) -> None:
        """
        Add a new limit order to the open book.

        The order becomes fillable at ts_active = ts + order_latency_ns
        (ts defaults to order.ts_placed if not given).
        """
        if ts is None:
            ts = order.ts_placed
        order.ts_active = ts + self.order_latency_ns
        self._open[order.order_id] = order
        self._audit.append({"event": "place", "ts": ts, "order_id": order.order_id,
                            "side": order.side.value, "price": order.price, "qty": order.qty})

    def cancel(self, order: Order, ts: Optional[int] = None) -> None:
        """
        Cancel an open order.

        If cancel_latency_ns == 0 (default), the order is removed immediately
        (Day 1 behaviour). Otherwise the order is marked pending-cancel and
        remains fillable until ts + cancel_latency_ns.
        """
        oid = order.order_id
        if oid not in self._open:
            return
        if ts is None:
            ts = order.ts_placed
        self._audit.append({"event": "cancel_request", "ts": ts, "order_id": oid})
        if self.cancel_latency_ns <= 0:
            self._cancelled.append(self._open.pop(oid))
            self._audit.append({"event": "cancel_finalized", "ts": ts, "order_id": oid})
        else:
            o = self._open[oid]
            if o.cancel_effective_ts is None:
                o.cancel_effective_ts = ts + self.cancel_latency_ns

    def cancel_all(self, ts: Optional[int] = None) -> None:
        """Cancel all open orders (e.g., on session end)."""
        for order in list(self._open.values()):
            self.cancel(order, ts)

    def sweep(self, ts: int) -> None:
        """Finalize any pending cancellations whose latency window has elapsed."""
        to_remove = [
            oid for oid, o in self._open.items()
            if o.cancel_effective_ts is not None and ts >= o.cancel_effective_ts
        ]
        for oid in to_remove:
            self._cancelled.append(self._open.pop(oid))
            self._audit.append({"event": "cancel_finalized", "ts": ts, "order_id": oid})

    # ── Fill simulation ──────────────────────────────────────────────────────

    def process_trade(self, ts: int, price: float, size: float, is_maker_ask: int) -> List[Fill]:
        """
        Match incoming market trade against open limit orders.

        Parameters
        ----------
        ts : int
            Nanosecond timestamp of the trade event.
        price : float
            Trade execution price.
        size : float
            Trade size in base asset.
        is_maker_ask : int
            1 = taker is buyer (aggressor lifts ask)
            0 = taker is seller (aggressor hits bid)

        Returns
        -------
        List[Fill]
            Fills generated by this trade event.
        """
        self.sweep(ts)

        fills: List[Fill] = []
        remaining = size

        if is_maker_ask == 1:
            # Taker is buyer → our ASK orders at price <= trade_price get filled
            # (only orders that are already active, i.e. past their order-placement latency)
            candidates = sorted(
                [o for o in self._open.values()
                 if o.side == Side.ASK and o.price <= price and ts >= o.ts_active],
                key=lambda o: o.price,  # fill best (lowest) asks first
            )
        else:
            # Taker is seller → our BID orders at price >= trade_price get filled
            candidates = sorted(
                [o for o in self._open.values()
                 if o.side == Side.BID and o.price >= price and ts >= o.ts_active],
                key=lambda o: -o.price,  # fill best (highest) bids first
            )

        for order in candidates:
            if remaining <= 1e-12:
                break

            # Queue model: deplete simulated queue ahead before reaching our order
            if order.queue_ahead > 0:
                queue_consumed = min(order.queue_ahead, remaining)
                order.queue_ahead -= queue_consumed
                remaining -= queue_consumed
                if remaining <= 1e-12:
                    break

            fill_qty = min(order.remaining_qty, remaining)
            if fill_qty <= 1e-12:
                continue
            order.filled_qty += fill_qty
            remaining -= fill_qty

            fill = Fill(
                order_id=order.order_id,
                side=order.side,
                price=order.price,
                qty=fill_qty,
                ts=ts,
            )
            fills.append(fill)
            self._fills.append(fill)
            self._audit.append({"event": "fill", "ts": ts, "order_id": order.order_id,
                                "side": order.side.value, "price": order.price, "qty": fill_qty})

            if order.is_fully_filled:
                self._open.pop(order.order_id)

        return fills

    # ── Queries ──────────────────────────────────────────────────────────────

    def open_orders(self) -> List[Order]:
        """Orders that are still actively quoted (excludes pending-cancel orders)."""
        return [o for o in self._open.values() if o.cancel_effective_ts is None]

    def all_fills(self) -> List[Fill]:
        return list(self._fills)

    def audit_log(self) -> List[dict]:
        return list(self._audit)

    @property
    def n_open(self) -> int:
        return len(self._open)
