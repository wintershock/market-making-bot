"""
Portfolio — inventory and PnL accounting.

Tracks:
  - net inventory (ETH position)
  - average cost basis (for unrealized PnL)
  - realized PnL (from fills)
  - funding PnL (accumulated per funding event)
  - cash (USD balance changes from fills)

PnL definitions:
  realized_pnl  : locked-in profit from round-trip trades
  unrealized_pnl: mark-to-market of current position at mid price
  funding_pnl   : accumulated funding payments/receipts
  total_pnl     : realized + unrealized + funding

Fill accounting convention:
  - BID fill (we bought): inventory += qty, cash -= qty * fill_price * (1 + taker_fee)
    (maker_fee applies, so cash -= qty * fill_price * (1 + maker_fee))
  - ASK fill (we sold):   inventory -= qty, cash += qty * fill_price * (1 + maker_fee)
  Realized PnL recorded when a sell fill closes part/all of a long position, or vice-versa.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from src.strategy.base import Fill, Side


@dataclass
class PortfolioSnapshot:
    ts: int
    inventory: float
    avg_cost: float
    realized_pnl: float
    funding_pnl: float
    mid_price: float

    @property
    def unrealized_pnl(self) -> float:
        return self.inventory * (self.mid_price - self.avg_cost)

    @property
    def total_pnl(self) -> float:
        return self.realized_pnl + self.unrealized_pnl + self.funding_pnl


class Portfolio:
    """
    Inventory and PnL tracker. Updated by the engine after each fill
    and after each funding event.
    """

    def __init__(self, maker_fee: float = -0.0001, taker_fee: float = 0.0005) -> None:
        self.maker_fee = maker_fee
        self.taker_fee = taker_fee

        self.inventory: float = 0.0     # net ETH position (long > 0, short < 0)
        self.avg_cost: float = 0.0      # average cost of current long position
        self.realized_pnl: float = 0.0
        self.funding_pnl: float = 0.0
        self.cash: float = 0.0          # USD P&L from fills (before unrealized)

        self._history: List[PortfolioSnapshot] = []

    # ── Fill processing ──────────────────────────────────────────────────────

    def apply_fill(self, fill: Fill) -> None:
        """Update inventory and PnL from a single fill."""
        qty = fill.qty
        px = fill.price
        fee_rate = self.maker_fee  # our orders are limit (maker) side

        if fill.side == Side.BID:
            # We bought qty ETH at px
            cost = qty * px * (1 + fee_rate)
            if self.inventory >= 0:
                # Adding to long: update avg cost
                total_cost = self.avg_cost * self.inventory + cost
                self.inventory += qty
                self.avg_cost = total_cost / self.inventory if self.inventory > 0 else 0.0
            else:
                # Closing short position
                closed = min(qty, -self.inventory)
                self.realized_pnl += closed * (self.avg_cost - px) * (1 + fee_rate)
                self.inventory += qty
                if self.inventory > 0:
                    self.avg_cost = px * (1 + fee_rate)
                elif self.inventory == 0:
                    self.avg_cost = 0.0
            self.cash -= cost

        else:  # Side.ASK
            # We sold qty ETH at px
            revenue = qty * px * (1 + fee_rate)
            if self.inventory <= 0:
                # Adding to short: update avg cost (short cost = entry price)
                total_cost = self.avg_cost * (-self.inventory) + qty * px
                self.inventory -= qty
                self.avg_cost = total_cost / (-self.inventory) if self.inventory < 0 else 0.0
            else:
                # Closing long position
                closed = min(qty, self.inventory)
                self.realized_pnl += closed * (px - self.avg_cost) * (1 + fee_rate)
                self.inventory -= qty
                if self.inventory < 0:
                    self.avg_cost = px
                elif self.inventory == 0:
                    self.avg_cost = 0.0
            self.cash += revenue

    def apply_fills(self, fills: List[Fill]) -> None:
        for fill in fills:
            self.apply_fill(fill)

    # ── Funding ──────────────────────────────────────────────────────────────

    def apply_funding(self, funding_rate: float, mid_price: float, ts: int) -> None:
        """
        Apply a single funding event.

        payment = -inventory * mid_price * funding_rate
        (positive funding_rate: longs pay shorts; negative: shorts pay longs)
        """
        if self.inventory == 0:
            return
        payment = -self.inventory * mid_price * funding_rate
        self.funding_pnl += payment

    # ── Snapshot ────────────────────────────────────────────────────────────

    def snapshot(self, ts: int, mid_price: float) -> PortfolioSnapshot:
        snap = PortfolioSnapshot(
            ts=ts,
            inventory=self.inventory,
            avg_cost=self.avg_cost,
            realized_pnl=self.realized_pnl,
            funding_pnl=self.funding_pnl,
            mid_price=mid_price,
        )
        self._history.append(snap)
        return snap

    def history(self) -> List[PortfolioSnapshot]:
        return list(self._history)
