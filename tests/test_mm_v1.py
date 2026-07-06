"""
Unit tests for MMStrategyV1 and its rolling signal helpers (Day 2).

Run:  pytest tests/test_mm_v1.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.strategy.base import MarketState, Order, Side
from src.strategy.mm_v1 import MMStrategyV1
from src.strategy.signals import RollingLargeTradeDetector, RollingMomentum, RollingVolatility


def make_state(bid=2200.0, ask=2200.2, bid_qty=10.0, ask_qty=10.0,
                inv=0.0, funding=0.0, ts=0) -> MarketState:
    return MarketState(
        ts=ts, best_bid=bid, best_ask=ask,
        bid_qty_0=bid_qty, ask_qty_0=ask_qty,
        inventory=inv, funding_rate=funding,
    )


# ── Signal helpers ────────────────────────────────────────────────────────────

class TestRollingVolatility:
    def test_zero_with_insufficient_samples(self):
        vol = RollingVolatility(window_s=30)
        assert vol.update(0, 2200.0) == 0.0
        assert vol.update(1_000_000_000, 2200.1) == 0.0

    def test_positive_vol_with_price_changes(self):
        vol = RollingVolatility(window_s=30)
        v = 0.0
        for i in range(10):
            v = vol.update(i * 1_000_000_000, 2200.0 + (1 if i % 2 == 0 else -1))
        assert v > 0.0

    def test_window_eviction(self):
        vol = RollingVolatility(window_s=5)
        vol.update(0, 2200.0)
        vol.update(1_000_000_000, 2201.0)
        # jump far beyond the window; old returns should be evicted
        vol.update(100_000_000_000, 2200.0)
        assert len(vol._rets) <= 2


class TestRollingMomentum:
    def test_zero_with_single_sample(self):
        mom = RollingMomentum(window_s=1.0)
        assert mom.update(0, 2200.0) == 0.0

    def test_positive_momentum_on_price_rise(self):
        mom = RollingMomentum(window_s=1.0)
        mom.update(0, 2200.0)
        m = mom.update(500_000_000, 2201.0)
        assert m > 0

    def test_negative_momentum_on_price_fall(self):
        mom = RollingMomentum(window_s=1.0)
        mom.update(0, 2200.0)
        m = mom.update(500_000_000, 2199.0)
        assert m < 0


class TestRollingLargeTradeDetector:
    def test_no_flag_before_min_samples(self):
        det = RollingLargeTradeDetector(window_n=100, pctl=0.99, min_samples=30)
        for _ in range(29):
            assert det.check_and_update(1.0) is False

    def test_flags_outlier_after_min_samples(self):
        det = RollingLargeTradeDetector(window_n=200, pctl=0.99, min_samples=30)
        for _ in range(100):
            det.check_and_update(1.0)
        assert det.check_and_update(1000.0) is True

    def test_does_not_flag_typical_size(self):
        det = RollingLargeTradeDetector(window_n=200, pctl=0.99, min_samples=30)
        # seed with varied sizes (0.5~1.5) so the P99 threshold is meaningfully above the median
        for i in range(100):
            det.check_and_update(0.5 + (i % 10) * 0.1)
        assert det.check_and_update(1.0) is False


# ── MMStrategyV1: quoting formula ─────────────────────────────────────────────

class TestMMStrategyV1Quoting:
    def test_generates_two_quotes_when_flat(self):
        strat = MMStrategyV1(base_spread=0.1, order_qty_base=0.1)
        state = make_state(bid=2200.0, ask=2200.2, bid_qty=10, ask_qty=10, inv=0.0, ts=0)
        orders = strat.generate_quotes(state)
        sides = {o.side for o in orders}
        assert Side.BID in sides and Side.ASK in sides

    def test_quotes_centered_on_microprice_when_flat_and_balanced(self):
        strat = MMStrategyV1(base_spread=0.1, order_qty_base=0.1, gamma_obi=0.0, gamma_inv=0.0)
        state = make_state(bid=2200.0, ask=2200.2, bid_qty=10, ask_qty=10, inv=0.0, ts=0)
        orders = strat.generate_quotes(state)
        bid = next(o for o in orders if o.side == Side.BID)
        ask = next(o for o in orders if o.side == Side.ASK)
        ref = state.microprice
        assert bid.price == pytest.approx(ref - 0.1, abs=1e-6)
        assert ask.price == pytest.approx(ref + 0.1, abs=1e-6)

    def test_positive_inventory_skews_quotes_down(self):
        """Long inventory should push both bid/ask down (encourage selling)."""
        strat = MMStrategyV1(base_spread=0.1, order_qty_base=0.1, gamma_inv=0.5, gamma_obi=0.0)
        flat_state = make_state(inv=0.0, ts=0)
        long_state = make_state(inv=3.0, ts=0)
        bid_flat = next(o for o in strat.generate_quotes(flat_state) if o.side == Side.BID)
        bid_long = next(o for o in strat.generate_quotes(long_state) if o.side == Side.BID)
        assert bid_long.price < bid_flat.price

    def test_positive_obi_skews_quotes_up(self):
        """Thicker bid (positive OBI) should push quotes up (trend-following)."""
        strat = MMStrategyV1(base_spread=0.1, order_qty_base=0.1, gamma_inv=0.0, gamma_obi=0.5)
        balanced = make_state(bid_qty=10, ask_qty=10, ts=0)
        thick_bid = make_state(bid_qty=20, ask_qty=5, ts=0)
        ask_balanced = next(o for o in strat.generate_quotes(balanced) if o.side == Side.ASK)
        ask_thick_bid = next(o for o in strat.generate_quotes(thick_bid) if o.side == Side.ASK)
        assert ask_thick_bid.price > ask_balanced.price

    def test_inventory_tapers_worsening_side_qty(self):
        """As long inventory approaches max, bid qty should shrink toward 0; ask stays full size."""
        strat = MMStrategyV1(base_spread=0.1, order_qty_base=0.1, max_inventory=5.0)
        state = make_state(inv=4.5, ts=0)
        orders = strat.generate_quotes(state)
        bid = next(o for o in orders if o.side == Side.BID)
        ask = next(o for o in orders if o.side == Side.ASK)
        assert bid.qty < strat.order_qty_base
        assert ask.qty == pytest.approx(strat.order_qty_base)

    def test_qty_near_zero_at_inventory_limit(self):
        strat = MMStrategyV1(base_spread=0.1, order_qty_base=0.1, max_inventory=5.0)
        state = make_state(inv=5.0, ts=0)
        orders = strat.generate_quotes(state)
        bid_orders = [o for o in orders if o.side == Side.BID]
        # bid qty should be ~0, so either omitted or negligible
        assert len(bid_orders) == 0 or bid_orders[0].qty < 1e-6

    def test_smart_cancel_no_trigger_keeps_order(self):
        """Order stays when price is stable, order is fresh, and no risk guard."""
        strat = MMStrategyV1(cancel_drift_ticks=2.0, tick_size=0.1, max_order_age_s=10.0)
        # Simulate an initial quote so _last_ref_price is set
        state0 = make_state(bid=2200.0, ask=2200.2, ts=0)
        strat.generate_quotes(state0)
        # Same price, fresh order, no guard
        order = Order(Side.BID, 2200.0, 0.1, ts_placed=0)
        state1 = make_state(bid=2200.0, ask=2200.2, ts=int(1e9))  # 1 second later
        assert strat.should_cancel(order, state1) is False

    def test_smart_cancel_triggers_on_price_drift(self):
        """Order is cancelled when ref price drifted >= 2 ticks."""
        strat = MMStrategyV1(cancel_drift_ticks=2.0, tick_size=0.1, max_order_age_s=10.0)
        state0 = make_state(bid=2200.0, ask=2200.2, ts=0)
        strat.generate_quotes(state0)
        # Ref moves 0.2 USD (= 2 ticks)
        order = Order(Side.BID, 2200.0, 0.1, ts_placed=0)
        state1 = make_state(bid=2200.2, ask=2200.4, ts=int(1e9))
        assert strat.should_cancel(order, state1) is True

    def test_smart_cancel_triggers_on_age(self):
        """Order is cancelled when it has been resting longer than max_order_age_s."""
        strat = MMStrategyV1(cancel_drift_ticks=100.0, tick_size=0.1, max_order_age_s=1.0)
        state0 = make_state(bid=2200.0, ask=2200.2, ts=0)
        strat.generate_quotes(state0)
        # Order active since ts=0, current ts = 2e9 ns = 2s > 1s limit
        order = Order(Side.BID, 2200.0, 0.1, ts_placed=0)
        order.ts_active = 0
        state1 = make_state(bid=2200.0, ask=2200.2, ts=int(2e9))
        assert strat.should_cancel(order, state1) is True

    def test_smart_cancel_triggers_on_risk_guard(self):
        """Order is cancelled when a risk guard is active."""
        strat = MMStrategyV1(cancel_drift_ticks=100.0, tick_size=0.1,
                             max_order_age_s=100.0, risk_widen_duration_s=5.0)
        state0 = make_state(bid=2200.0, ask=2200.2, ts=0)
        strat.generate_quotes(state0)
        # Manually activate risk guard
        strat._risk_widen_until_ts = int(10e9)
        order = Order(Side.BID, 2200.0, 0.1, ts_placed=0)
        state1 = make_state(bid=2200.0, ask=2200.2, ts=int(1e9))
        assert strat.should_cancel(order, state1) is True

    def test_default_obi_skew_stays_bounded_relative_to_base_spread(self):
        """
        Regression test: obi_skew = gamma_obi * obi * ref_price. With ref_price ~2200,
        a mis-scaled gamma_obi (e.g. 0.05) blows up obi_skew to 100+ USD, pushing quotes
        far off-market and causing catastrophic realized losses once any trade crosses
        them (observed in Day2 first real-data run: realized_pnl ~ -13,578 USD/day).

        With the default gamma_obi, obi_skew at OBI=+-1 must stay within the same order
        of magnitude as base_spread (say, at most 2x) for a realistic ETH price level.
        """
        strat = MMStrategyV1()
        ref_price = 2200.0
        max_obi_skew = strat.gamma_obi * 1.0 * ref_price
        assert max_obi_skew <= 2 * strat.base_spread

    def test_quotes_stay_near_market_under_extreme_obi(self):
        """Even with OBI=+-1, quotes should remain within a small multiple of base_spread
        from the reference price -- not blown out to tens/hundreds of USD away."""
        strat = MMStrategyV1()
        state = make_state(bid=2200.0, ask=2200.2, bid_qty=100, ask_qty=0.001, ts=0)  # OBI ~ +1
        orders = strat.generate_quotes(state)
        ref = state.microprice
        for o in orders:
            assert abs(o.price - ref) < 1.0  # should be within ~1 USD of ref, not 100+


# ── MMStrategyV1: risk controls ───────────────────────────────────────────────

class TestMMStrategyV1RiskControls:
    def test_momentum_guard_suppresses_bid_on_sharp_drop(self):
        strat = MMStrategyV1(base_spread=0.1, momentum_window_s=1.0, momentum_threshold=0.001)
        # feed a sharp price drop within the momentum window
        s0 = make_state(bid=2200.0, ask=2200.2, ts=0)
        strat.generate_quotes(s0)
        s1 = make_state(bid=2195.0, ask=2195.2, ts=500_000_000)  # ~0.23% drop in 0.5s
        orders = strat.generate_quotes(s1)
        bid_orders = [o for o in orders if o.side == Side.BID]
        assert len(bid_orders) == 0

    def test_large_trade_triggers_temporary_widen(self):
        strat = MMStrategyV1(base_spread=0.1, large_trade_pctl=0.99, risk_widen_multiplier=3.0,
                              risk_widen_duration_s=5.0)
        state = make_state(ts=0)
        # seed typical trade sizes
        for _ in range(50):
            strat.on_market_trade(ts=0, price=2200.0, size=1.0, is_maker_ask=1, state=state)
        # a large outlier trade should trigger the risk-widen flag
        strat.on_market_trade(ts=1_000_000, price=2200.0, size=500.0, is_maker_ask=1, state=state)
        assert strat._risk_widen_until_ts > 1_000_000

    def test_risk_widen_increases_half_spread(self):
        strat = MMStrategyV1(base_spread=0.1, risk_widen_multiplier=3.0, risk_widen_duration_s=5.0)
        state = make_state(ts=0)
        normal_orders = strat.generate_quotes(state)
        normal_ask = next(o for o in normal_orders if o.side == Side.ASK)

        # force risk-widen active
        strat._risk_widen_until_ts = 10_000_000_000
        widened_orders = strat.generate_quotes(make_state(ts=1))
        widened_ask = next(o for o in widened_orders if o.side == Side.ASK)

        assert widened_ask.price > normal_ask.price


# ── MMStrategyV1: funding-driven inventory target (opt-in) ───────────────────

class TestMMStrategyV1FundingTarget:
    def test_disabled_by_default(self):
        strat = MMStrategyV1(k_funding=0.0)
        assert strat._target_inventory(0.0005) == 0.0

    def test_enabled_shifts_target_with_funding_sign(self):
        strat = MMStrategyV1(k_funding=1.0, funding_rate_std=0.0001, max_inventory=5.0)
        target = strat._target_inventory(0.0002)  # positive funding -> longs pay shorts
        assert target < 0  # should prefer net-short inventory to collect funding

    def test_target_inventory_clamped_to_max(self):
        strat = MMStrategyV1(k_funding=100.0, funding_rate_std=0.0001, max_inventory=5.0)
        target = strat._target_inventory(0.0002)
        assert abs(target) <= 5.0
