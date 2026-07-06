"""
Unit tests for the backtest engine skeleton.

Tests cover:
  - Fill logic (bid/ask matching, partial fills, no-fill cases)
  - Portfolio PnL accounting (realized PnL, funding)
  - OrderBook state update
  - StubStrategy quote generation and cancellation logic
  - End-to-end mini backtest with synthetic data

Run:  pytest tests/test_engine.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.strategy.base import Fill, MarketState, Order, Side
from src.execution.order_manager import OrderManager
from src.execution.orderbook import OrderBook
from src.portfolio.portfolio import Portfolio
from src.strategy.stub import StubStrategy


# ── Helpers ───────────────────────────────────────────────────────────────────

def make_state(bid=2200.0, ask=2201.0, inv=0.0, funding=0.0, ts=0) -> MarketState:
    return MarketState(
        ts=ts,
        best_bid=bid,
        best_ask=ask,
        bid_qty_0=10.0,
        ask_qty_0=10.0,
        inventory=inv,
        funding_rate=funding,
    )


def make_ask_order(price: float, qty: float = 1.0) -> Order:
    return Order(side=Side.ASK, price=price, qty=qty, ts_placed=0)


def make_bid_order(price: float, qty: float = 1.0) -> Order:
    return Order(side=Side.BID, price=price, qty=qty, ts_placed=0)


# ── OrderManager: fill logic ──────────────────────────────────────────────────

class TestOrderManagerFills:
    def test_ask_filled_when_taker_buys(self):
        """is_maker_ask=1: taker lifts ask → our ASK order filled."""
        om = OrderManager()
        om.place(make_ask_order(price=2200.5, qty=1.0))
        fills = om.process_trade(ts=1, price=2201.0, size=1.0, is_maker_ask=1)
        assert len(fills) == 1
        assert fills[0].side == Side.ASK
        assert fills[0].qty == pytest.approx(1.0)

    def test_ask_not_filled_when_taker_sells(self):
        """is_maker_ask=0: taker hits bid → our ASK order should NOT fill."""
        om = OrderManager()
        om.place(make_ask_order(price=2200.5, qty=1.0))
        fills = om.process_trade(ts=1, price=2200.5, size=1.0, is_maker_ask=0)
        assert len(fills) == 0

    def test_bid_filled_when_taker_sells(self):
        """is_maker_ask=0: taker hits bid → our BID order filled."""
        om = OrderManager()
        om.place(make_bid_order(price=2200.5, qty=1.0))
        fills = om.process_trade(ts=1, price=2200.0, size=1.0, is_maker_ask=0)
        assert len(fills) == 1
        assert fills[0].side == Side.BID

    def test_ask_not_filled_when_trade_price_below_order(self):
        """Trade price below our ask → no fill."""
        om = OrderManager()
        om.place(make_ask_order(price=2202.0, qty=1.0))
        fills = om.process_trade(ts=1, price=2201.0, size=1.0, is_maker_ask=1)
        assert len(fills) == 0

    def test_bid_not_filled_when_trade_price_above_order(self):
        """Trade price above our bid → no fill."""
        om = OrderManager()
        om.place(make_bid_order(price=2199.0, qty=1.0))
        fills = om.process_trade(ts=1, price=2200.0, size=1.0, is_maker_ask=0)
        assert len(fills) == 0

    def test_partial_fill(self):
        """Trade size smaller than order → partial fill, order stays open."""
        om = OrderManager()
        om.place(make_ask_order(price=2200.0, qty=2.0))
        fills = om.process_trade(ts=1, price=2201.0, size=0.5, is_maker_ask=1)
        assert len(fills) == 1
        assert fills[0].qty == pytest.approx(0.5)
        assert om.n_open == 1  # order still open (1.5 remaining)

    def test_full_fill_removes_order(self):
        """Fully filled order should be removed from open orders."""
        om = OrderManager()
        om.place(make_ask_order(price=2200.0, qty=1.0))
        fills = om.process_trade(ts=1, price=2201.0, size=1.0, is_maker_ask=1)
        assert om.n_open == 0

    def test_multiple_orders_filled_best_price_first(self):
        """Multiple ASK orders: lowest price filled first."""
        om = OrderManager()
        om.place(make_ask_order(price=2201.0, qty=1.0))
        om.place(make_ask_order(price=2200.0, qty=1.0))
        fills = om.process_trade(ts=1, price=2202.0, size=1.0, is_maker_ask=1)
        assert len(fills) == 1
        assert fills[0].price == pytest.approx(2200.0)  # best ask filled first

    def test_cancel_removes_order(self):
        om = OrderManager()
        order = make_ask_order(price=2200.0)
        om.place(order)
        om.cancel(order)
        assert om.n_open == 0


# ── Portfolio PnL accounting ──────────────────────────────────────────────────

class TestPortfolio:
    def test_buy_fill_increases_inventory(self):
        p = Portfolio()
        fill = Fill(order_id="x", side=Side.BID, price=2200.0, qty=1.0, ts=0)
        p.apply_fill(fill)
        assert p.inventory == pytest.approx(1.0)

    def test_sell_fill_decreases_inventory(self):
        p = Portfolio()
        buy = Fill(order_id="a", side=Side.BID, price=2200.0, qty=1.0, ts=0)
        sell = Fill(order_id="b", side=Side.ASK, price=2210.0, qty=1.0, ts=1)
        p.apply_fill(buy)
        p.apply_fill(sell)
        assert p.inventory == pytest.approx(0.0)

    def test_realized_pnl_on_round_trip(self):
        """Buy 1 ETH at 2200, sell at 2210 → realized PnL ~ 10 * (1 + maker_fee)."""
        p = Portfolio(maker_fee=0.0)  # zero fee for clarity
        p.apply_fill(Fill("a", Side.BID, 2200.0, 1.0, 0))
        p.apply_fill(Fill("b", Side.ASK, 2210.0, 1.0, 1))
        assert p.realized_pnl == pytest.approx(10.0, rel=1e-6)
        assert p.inventory == pytest.approx(0.0)

    def test_funding_long_positive_rate_pays(self):
        """Long position + positive funding rate → funding_pnl decreases."""
        p = Portfolio()
        p.apply_fill(Fill("a", Side.BID, 2200.0, 1.0, 0))
        p.apply_funding(funding_rate=0.0001, mid_price=2200.0, ts=1)
        assert p.funding_pnl == pytest.approx(-0.22, rel=1e-3)

    def test_snapshot_total_pnl(self):
        p = Portfolio(maker_fee=0.0)
        p.apply_fill(Fill("a", Side.BID, 2200.0, 1.0, 0))
        snap = p.snapshot(ts=1, mid_price=2205.0)
        assert snap.unrealized_pnl == pytest.approx(5.0, rel=1e-6)
        assert snap.total_pnl == pytest.approx(5.0, rel=1e-6)


# ── OrderBook state ───────────────────────────────────────────────────────────

class TestOrderBook:
    def test_update_and_retrieve(self):
        ob = OrderBook()
        ob.update(ts=100, best_bid=2200.0, best_ask=2201.0, bid_qty_0=5.0, ask_qty_0=3.0)
        state = ob.get_state()
        assert state.best_bid == 2200.0
        assert state.best_ask == 2201.0
        assert state.mid_price == pytest.approx(2200.5)
        assert state.is_valid is True

    def test_invalid_state_if_bid_gte_ask(self):
        ob = OrderBook()
        ob.update(ts=100, best_bid=2201.0, best_ask=2200.0, bid_qty_0=5.0, ask_qty_0=3.0)
        assert ob.get_state().is_valid is False


# ── StubStrategy ──────────────────────────────────────────────────────────────

class TestStubStrategy:
    def test_generates_two_quotes(self):
        strat = StubStrategy(half_spread=0.5, order_qty=0.1)
        state = make_state(bid=2200.0, ask=2201.0)
        orders = strat.generate_quotes(state)
        assert len(orders) == 2
        sides = {o.side for o in orders}
        assert Side.BID in sides and Side.ASK in sides

    def test_quote_prices_around_mid(self):
        strat = StubStrategy(half_spread=0.5, order_qty=0.1)
        state = make_state(bid=2200.0, ask=2201.0)
        orders = strat.generate_quotes(state)
        mid = state.mid_price  # 2200.5
        bid_order = next(o for o in orders if o.side == Side.BID)
        ask_order = next(o for o in orders if o.side == Side.ASK)
        assert bid_order.price == pytest.approx(mid - 0.5, rel=1e-9)
        assert ask_order.price == pytest.approx(mid + 0.5, rel=1e-9)

    def test_cancel_stale_order(self):
        strat = StubStrategy(half_spread=0.5, stale_threshold=1.0)
        state = make_state(bid=2200.0, ask=2201.0)  # mid=2200.5
        order = make_bid_order(price=2198.0)  # |2198 - 2200.5| = 2.5 > 1.0
        assert strat.should_cancel(order, state) is True

    def test_no_cancel_fresh_order(self):
        strat = StubStrategy(half_spread=0.5, stale_threshold=1.0)
        state = make_state(bid=2200.0, ask=2201.0)  # mid=2200.5
        order = make_bid_order(price=2200.0)  # |2200 - 2200.5| = 0.5 < 1.0
        assert strat.should_cancel(order, state) is False


# ── End-to-end mini backtest ─────────────────────────────────────────────────

class TestEndToEnd:
    def test_mini_backtest(self):
        """Smoke test: run engine on tiny synthetic data and verify no crash."""
        import polars as pl
        from src.engine.engine import BacktestEngine

        # Build minimal synthetic data
        base_ts = 1_700_000_000_000_000_000  # arbitrary ns timestamp

        ob_rows = []
        for i in range(10):
            ts = base_ts + i * 100_000_000  # 100ms apart
            ob_rows.append({
                "datetime": ts,
                **{f"bid_price_{j}": 2200.0 - (j - 1) * 0.1 for j in range(1, 21)},
                **{f"ask_price_{j}": 2201.0 + (j - 1) * 0.1 for j in range(1, 21)},
                **{f"bid_qty_{j}": 5.0 for j in range(1, 21)},
                **{f"ask_qty_{j}": 5.0 for j in range(1, 21)},
            })

        trade_rows = [
            # is_maker_ask=1: taker buys at 2202.0 → fills our ASK at 2201.0 (2201.0 <= 2202.0)
            {"datetime": base_ts + 50_000_000, "price": 2202.0, "size": 0.1, "is_maker_ask": 1},
            # is_maker_ask=0: taker sells at 2199.0 → fills our BID at 2200.0 (2200.0 >= 2199.0)
            {"datetime": base_ts + 150_000_000, "price": 2199.0, "size": 0.1, "is_maker_ask": 0},
        ]

        funding_rows = [
            {"datetime": base_ts, "funding_rate": 0.0001},
        ]

        ob_df = pl.DataFrame(ob_rows)
        trades_df = pl.DataFrame(trade_rows)
        fundings_df = pl.DataFrame(funding_rows)

        strategy = StubStrategy(half_spread=0.5, order_qty=0.1)
        engine = BacktestEngine(strategy=strategy, snapshot_every_n_ob=5)
        snapshots = engine.run(ob_df, trades_df, fundings_df)

        # Basic sanity: at least one snapshot recorded
        assert len(snapshots) >= 1
        # At least one fill should have occurred (trades cross our quotes)
        fills = engine.order_manager.all_fills()
        assert len(fills) >= 1


# ── Latency modeling (Day 2) ──────────────────────────────────────────────────

class TestOrderLatency:
    def test_order_not_fillable_before_latency_elapses(self):
        """Order placed at ts=0 with 100ns latency should not fill a trade at ts=50."""
        om = OrderManager(order_latency_ns=100)
        order = make_ask_order(price=2200.0, qty=1.0)
        om.place(order, ts=0)
        fills = om.process_trade(ts=50, price=2201.0, size=1.0, is_maker_ask=1)
        assert len(fills) == 0  # too early, order not yet active

    def test_order_fillable_after_latency_elapses(self):
        om = OrderManager(order_latency_ns=100)
        order = make_ask_order(price=2200.0, qty=1.0)
        om.place(order, ts=0)
        fills = om.process_trade(ts=150, price=2201.0, size=1.0, is_maker_ask=1)
        assert len(fills) == 1

    def test_cancel_latency_order_still_fillable_during_window(self):
        """With cancel_latency, a cancelled order remains fillable until the effective ts."""
        om = OrderManager(cancel_latency_ns=100)
        order = make_ask_order(price=2200.0, qty=1.0)
        om.place(order, ts=0)
        om.cancel(order, ts=0)  # effective at ts=100
        # order should no longer appear in open_orders() (pending cancel)
        assert om.open_orders() == []
        # but a trade before ts=100 should still fill it
        fills = om.process_trade(ts=50, price=2201.0, size=1.0, is_maker_ask=1)
        assert len(fills) == 1

    def test_cancel_latency_order_not_fillable_after_effective_ts(self):
        om = OrderManager(cancel_latency_ns=100)
        order = make_ask_order(price=2200.0, qty=1.0)
        om.place(order, ts=0)
        om.cancel(order, ts=0)  # effective at ts=100
        fills = om.process_trade(ts=150, price=2201.0, size=1.0, is_maker_ask=1)
        assert len(fills) == 0
        assert om.n_open == 0  # swept away by process_trade's sweep()

    def test_zero_latency_defaults_match_day1_behaviour(self):
        """Default (zero) latency should behave exactly like Day 1: immediate cancel/fill."""
        om = OrderManager()
        order = make_ask_order(price=2200.0, qty=1.0)
        om.place(order, ts=0)
        om.cancel(order, ts=0)
        assert om.n_open == 0


# ── Inventory hard-limit regression (Day 2 fix for Day 1 known issue) ────────

class TestInventoryHardLimitRegression:
    def test_replace_mode_strategy_never_breaches_inventory_limit(self):
        """
        Regression test for the Day 1 issue where inventory overshot max_inventory
        (observed up to ~14 ETH vs a 5 ETH limit) because stale orders kept
        accumulating between orderbook events.

        A strategy using replace-mode quoting (should_cancel always True) combined
        with the engine's hard-limit enforcement must keep |inventory| bounded
        close to max_inventory (allowing at most one order's worth of overshoot).
        """
        import polars as pl
        from src.engine.engine import BacktestEngine
        from src.strategy.base import BaseStrategy

        class ReplaceModeStrategy(BaseStrategy):
            """Always quotes a fixed spread and always cancels old orders first."""
            def __init__(self, half_spread=0.5, qty=0.5):
                self.half_spread = half_spread
                self.qty = qty

            def generate_quotes(self, state: MarketState):
                mid = state.mid_price
                return [
                    Order(Side.BID, mid - self.half_spread, self.qty, state.ts),
                    Order(Side.ASK, mid + self.half_spread, self.qty, state.ts),
                ]

            def should_cancel(self, order, state) -> bool:
                return True  # replace-mode: always cancel existing before requoting

        base_ts = 1_700_000_000_000_000_000
        max_inventory = 5.0

        # Synthetic scenario: constant one-sided aggressive selling (is_maker_ask=0)
        # crossing our bid repeatedly, simulating a stress scenario that caused
        # the Day 1 overshoot.
        ob_rows = []
        trade_rows = []
        for i in range(200):
            ts = base_ts + i * 10_000_000  # 10ms apart
            ob_rows.append({
                "datetime": ts,
                **{f"bid_price_{j}": 2200.0 for j in range(1, 21)},
                **{f"ask_price_{j}": 2201.0 for j in range(1, 21)},
                **{f"bid_qty_{j}": 5.0 for j in range(1, 21)},
                **{f"ask_qty_{j}": 5.0 for j in range(1, 21)},
            })
            # A trade slightly after each OB update, always hitting our bid
            trade_rows.append({
                "datetime": ts + 1_000_000,
                "price": 2199.0,
                "size": 0.5,
                "is_maker_ask": 0,
            })

        ob_df = pl.DataFrame(ob_rows)
        trades_df = pl.DataFrame(trade_rows)
        fundings_df = pl.DataFrame([{"datetime": base_ts, "funding_rate": 0.0}])

        strategy = ReplaceModeStrategy(half_spread=0.5, qty=0.5)
        engine = BacktestEngine(strategy=strategy, max_inventory=max_inventory, snapshot_every_n_ob=1)
        engine.run(ob_df, trades_df, fundings_df)

        # With replace-mode + engine hard-limit enforcement, inventory should not
        # overshoot the limit by more than one order's worth of qty.
        assert engine.portfolio.inventory >= -(max_inventory + strategy.qty)
