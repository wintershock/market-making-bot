"""
MMStrategyV1 — concrete market-making strategy (Day 2).

Implements the full design in docs/mm_strategy_v1_design.md:

  - Reference price: microprice (§2.1) or plain mid (ablation flag use_microprice=False)
  - Half-spread: base_spread + vol_adj * realized_vol_30s + risk_widen (§3.1)
  - Skew: inventory_skew (mean-reverting) - obi_skew (trend-following) (§3.1)
  - Inventory-aware order sizing: continuous taper as |inventory| -> max_inventory (§3.2)
  - Smart-cancel quoting: cancel only when price drifted, order too old, or risk guard active
  - Risk controls (§5.2): high realized vol / large trade -> temporary spread widening;
    sharp short-term momentum -> temporary one-sided quote suppression
  - Optional funding-rate-driven inventory target (k_funding, default 0 = disabled) (§4.2)
  - Optional timing_guard: suppress new order placement when dOBI or BBO qty-drop signal
    indicates directional flow (reduces adverse selection at ms timescale)
"""

from __future__ import annotations

from typing import List

from src.strategy.base import BaseStrategy, Fill, MarketState, Order, Side
from src.strategy.signals import RollingLargeTradeDetector, RollingMomentum, RollingVolatility


class MMStrategyV1(BaseStrategy):
    """
    Parameters
    ----------
    base_spread : float
        Baseline half-spread in USD (docs §7: ~0.5-1 tick, i.e. 0.05-0.1 USD).
    gamma_inv : float
        Inventory-skew coefficient (USD per ETH of inventory gap).
    gamma_obi : float
        OBI-skew coefficient. NOTE: obi_skew = gamma_obi * obi * ref_price, so this
        coefficient must be scaled ~1/ref_price (e.g. ~2e-5 for ETH ~2200 USD) to keep
        obi_skew comparable in magnitude to base_spread. A value like 0.05 here would
        make obi_skew swing by tens to hundreds of USD and is almost certainly a bug.
    vol_adj : float
        Multiplier applied to realized_vol_30s when widening the half-spread.
    max_inventory : float
        Hard inventory limit (ETH), consistent with engine's max_inventory config.
    order_qty_base : float
        Base per-side order size (ETH) before inventory tapering.
    vol_window_s : float
        Rolling window (seconds) for realized volatility.
    momentum_window_s : float
        Rolling window (seconds) for the short-term momentum guard.
    momentum_threshold : float
        Absolute return over momentum_window_s that triggers the guard (e.g. 0.0005 = 5bps).
    large_trade_pctl : float
        Percentile of recent trade sizes above which a trade is flagged "large".
    large_trade_window_n : int
        Number of recent trades kept for the large-trade percentile estimate.
    risk_widen_multiplier : float
        Half-spread multiplier applied while a risk guard is active.
    risk_widen_duration_s : float
        Duration (seconds) a triggered risk guard stays active.
    k_funding : float
        Strength coefficient for funding-driven inventory target. 0 = disabled (default).
    funding_rate_std : float
        Normalization constant for funding_rate in the target-inventory formula.
    use_microprice : bool
        If True (default), use Stoikov microprice as the quoting reference price.
        Set to False for ablation: plain (bid+ask)/2 mid price is used instead.
    cancel_drift_ticks : float
        Cancel an order when the current ref price has moved >= this many ticks from
        the ref price used when the order was last placed.
    tick_size : float
        USD value of one price tick (used for cancel_drift_ticks scaling).
    max_order_age_s : float
        Force-cancel orders that have been resting (active) longer than this many seconds.
    obi_cancel_threshold : float
        If > 0, cancel a BID when OBI < -threshold (bearish pressure) and cancel an ASK
        when OBI > +threshold (bullish pressure). 0 disables this trigger.
    timing_guard : bool
        Master switch for the millisecond-level placement filter. When True, either or
        both sub-signals below can be enabled to suppress new orders.
    use_dobi_guard : bool
        Sub-signal: suppress placement when dOBI/dt (rate of OBI change per second)
        exceeds dobi_guard_threshold toward the direction that predicts adverse price
        move for that side (default True when timing_guard=True).
    use_qty_drop_guard : bool
        Sub-signal: suppress placement when BBO qty on that side drops by more than
        qty_drop_frac in the last tick, signalling liquidity withdrawal (default True).
    dobi_guard_threshold : float
        Minimum |dOBI per second| to trigger the dOBI placement filter (default 0.3).
    qty_drop_frac : float
        BBO qty drop fraction threshold (default 0.5 = 50% drop in one tick).
    random_guard : bool
        Control: randomly suppress new orders with probability random_guard_frac
        independent of any market signal. Used to isolate whether Timing Guard
        gains come from informed signal filtering vs. simply reducing activity.
    random_guard_frac : float
        Probability per new-order opportunity of random suppression (default 0.15).
    random_seed : int
        Seed for the random_guard PRNG to ensure reproducibility.
    """

    def __init__(
        self,
        base_spread: float = 0.08,
        gamma_inv: float = 0.01,
        gamma_obi: float = 0.00002,
        vol_adj: float = 1.0,
        max_inventory: float = 5.0,
        order_qty_base: float = 0.1,
        vol_window_s: float = 30.0,
        momentum_window_s: float = 1.0,
        momentum_threshold: float = 0.0005,
        large_trade_pctl: float = 0.99,
        large_trade_window_n: int = 500,
        risk_widen_multiplier: float = 2.0,
        risk_widen_duration_s: float = 5.0,
        k_funding: float = 0.0,
        funding_rate_std: float = 0.0001,
        use_microprice: bool = True,
        cancel_drift_ticks: float = 2.0,
        tick_size: float = 0.1,
        max_order_age_s: float = 5.0,
        obi_cancel_threshold: float = 0.0,
        timing_guard: bool = False,
        use_dobi_guard: bool = True,
        use_qty_drop_guard: bool = True,
        dobi_guard_threshold: float = 0.3,
        qty_drop_frac: float = 0.5,
        random_guard: bool = False,
        random_guard_frac: float = 0.15,
        random_seed: int = 42,
    ) -> None:
        self.base_spread = base_spread
        self.gamma_inv = gamma_inv
        self.gamma_obi = gamma_obi
        self.vol_adj = vol_adj
        self.max_inventory = max_inventory
        self.order_qty_base = order_qty_base
        self.momentum_threshold = momentum_threshold
        self.risk_widen_multiplier = risk_widen_multiplier
        self.risk_widen_duration_ns = int(risk_widen_duration_s * 1e9)
        self.k_funding = k_funding
        self.funding_rate_std = funding_rate_std
        self.use_microprice = use_microprice
        self._cancel_drift_threshold = cancel_drift_ticks * tick_size
        self._max_order_age_ns = int(max_order_age_s * 1e9)
        self.obi_cancel_threshold = obi_cancel_threshold
        self.timing_guard = timing_guard
        self.use_dobi_guard = use_dobi_guard
        self.use_qty_drop_guard = use_qty_drop_guard
        self.dobi_guard_threshold = dobi_guard_threshold
        self.qty_drop_frac = qty_drop_frac
        self.random_guard = random_guard
        self.random_guard_frac = random_guard_frac
        import random as _random
        self._rng = _random.Random(random_seed)

        # Timing-guard state: tracks previous OBI and BBO quantities
        self._prev_obi: float = 0.0
        self._prev_ts: int = 0
        self._prev_bid_qty: float = 0.0
        self._prev_ask_qty: float = 0.0
        # Computed each tick; True = suppress new order on that side
        self._tg_suppress_bid: bool = False
        self._tg_suppress_ask: bool = False

        self._vol = RollingVolatility(vol_window_s)
        self._momentum = RollingMomentum(momentum_window_s)
        self._large_trade = RollingLargeTradeDetector(large_trade_window_n, large_trade_pctl)

        # Risk-guard state (ns timestamps until which each guard is active)
        self._risk_widen_until_ts: int = 0
        self._suppress_bid_until_ts: int = 0
        self._suppress_ask_until_ts: int = 0

        # Smart-cancel / re-quote tracking
        self._last_ref_price: float = 0.0     # ref used when orders were last placed
        self._has_open_bid: bool = False       # do we believe a live bid order exists?
        self._has_open_ask: bool = False
        self._will_requote_bid: bool = False   # did we cancel the bid this tick?
        self._will_requote_ask: bool = False
        self._last_sb_ts: int = -1             # last ts should_cancel was called

    # ── Internal helpers ─────────────────────────────────────────────────────

    def _target_inventory(self, funding_rate: float) -> float:
        """Funding-driven inventory target (disabled by default, k_funding=0)."""
        if self.k_funding == 0.0 or self.funding_rate_std <= 0:
            return 0.0
        raw = -self.k_funding * funding_rate / self.funding_rate_std
        return max(-self.max_inventory, min(self.max_inventory, raw))

    def _inventory_aware_qty(self, inventory: float) -> tuple[float, float]:
        """Continuously taper the size of the inventory-worsening side as |inventory| grows."""
        if inventory > 0:
            bid_qty = self.order_qty_base * max(0.0, 1.0 - inventory / self.max_inventory)
            ask_qty = self.order_qty_base
        elif inventory < 0:
            ask_qty = self.order_qty_base * max(0.0, 1.0 - abs(inventory) / self.max_inventory)
            bid_qty = self.order_qty_base
        else:
            bid_qty = ask_qty = self.order_qty_base
        return bid_qty, ask_qty

    def _trigger_momentum_guard(self, ts: int, momentum: float) -> None:
        """Activate risk-widen and one-sided suppression when short-term momentum is sharp."""
        if abs(momentum) <= self.momentum_threshold:
            return
        until = ts + self.risk_widen_duration_ns
        self._risk_widen_until_ts = max(self._risk_widen_until_ts, until)
        # Price falling sharply -> suppress bid (avoid catching a falling knife);
        # price rising sharply -> suppress ask (avoid selling into a squeeze).
        if momentum < 0:
            self._suppress_bid_until_ts = max(self._suppress_bid_until_ts, until)
        else:
            self._suppress_ask_until_ts = max(self._suppress_ask_until_ts, until)

    def _ref_price(self, state: MarketState) -> float:
        return state.microprice if self.use_microprice else state.mid_price

    def _update_timing_guard(self, state: MarketState) -> None:
        """Compute tick-level dOBI and BBO qty signals; set suppression flags."""
        if not self.timing_guard:
            self._tg_suppress_bid = False
            self._tg_suppress_ask = False
            return

        obi = state.obi
        bid_qty = state.bid_qty_0
        ask_qty = state.ask_qty_0
        dt_s = (state.ts - self._prev_ts) / 1e9 if self._prev_ts > 0 else 1.0
        dt_s = max(dt_s, 0.001)  # avoid division by zero

        dobi_dt = (obi - self._prev_obi) / dt_s

        # dOBI/dt signal: bullish momentum → price likely rising → suppress ask (sell cheaper)
        #                 bearish momentum → price likely falling → suppress bid (buy more expensive)
        tg_bid = self.use_dobi_guard and (dobi_dt < -self.dobi_guard_threshold)
        tg_ask = self.use_dobi_guard and (dobi_dt >  self.dobi_guard_threshold)

        # BBO qty drop: bid_qty drop → liquidity withdrawn from bid side → bearish signal → suppress bid
        #               ask_qty drop → liquidity withdrawn from ask side → bullish signal → suppress ask
        if self.use_qty_drop_guard:
            if self._prev_bid_qty > 0 and bid_qty < self._prev_bid_qty * (1.0 - self.qty_drop_frac):
                tg_bid = True
            if self._prev_ask_qty > 0 and ask_qty < self._prev_ask_qty * (1.0 - self.qty_drop_frac):
                tg_ask = True

        self._tg_suppress_bid = tg_bid
        self._tg_suppress_ask = tg_ask

        # Update previous state
        self._prev_obi = obi
        self._prev_ts = state.ts
        self._prev_bid_qty = bid_qty
        self._prev_ask_qty = ask_qty

    # ── BaseStrategy interface ───────────────────────────────────────────────

    def generate_quotes(self, state: MarketState) -> List[Order]:
        ts = state.ts
        mid = state.mid_price
        ref_price = self._ref_price(state)
        self._update_timing_guard(state)

        # If should_cancel was never called this tick (no open orders in engine,
        # e.g. after an inventory-limit cancel), treat open flags as stale.
        if ts != self._last_sb_ts:
            self._has_open_bid = False
            self._has_open_ask = False

        vol = self._vol.update(ts, mid)
        momentum = self._momentum.update(ts, mid)
        self._trigger_momentum_guard(ts, momentum)

        risk_widen = (
            self.risk_widen_multiplier * self.base_spread
            if ts < self._risk_widen_until_ts else 0.0
        )
        half_spread = self.base_spread + self.vol_adj * vol + risk_widen

        target_inv = self._target_inventory(state.funding_rate)
        inv_gap = state.inventory - target_inv

        obi_skew = self.gamma_obi * state.obi * ref_price
        inv_skew = self.gamma_inv * inv_gap
        skew = inv_skew - obi_skew  # inventory: mean-reverting; OBI: trend-following (opposite sign)

        bid_price = ref_price - half_spread - skew
        ask_price = ref_price + half_spread - skew

        bid_qty, ask_qty = self._inventory_aware_qty(state.inventory)

        suppress_bid = ts < self._suppress_bid_until_ts or self._tg_suppress_bid
        suppress_ask = ts < self._suppress_ask_until_ts or self._tg_suppress_ask
        if self.random_guard:
            if self._rng.random() < self.random_guard_frac:
                suppress_bid = True
            if self._rng.random() < self.random_guard_frac:
                suppress_ask = True

        orders: List[Order] = []
        # Place bid if: we just cancelled the existing one, OR there is no live bid
        if bid_qty > 1e-9 and not suppress_bid and (self._will_requote_bid or not self._has_open_bid):
            orders.append(Order(Side.BID, round(bid_price, 8), bid_qty, ts))
            self._has_open_bid = True
            self._will_requote_bid = False
        # Place ask if: we just cancelled the existing one, OR there is no live ask
        if ask_qty > 1e-9 and not suppress_ask and (self._will_requote_ask or not self._has_open_ask):
            orders.append(Order(Side.ASK, round(ask_price, 8), ask_qty, ts))
            self._has_open_ask = True
            self._will_requote_ask = False

        self._last_ref_price = ref_price
        return orders

    def should_cancel(self, order: Order, state: MarketState) -> bool:
        ts = state.ts

        # Reset per-tick requote flags on first call each tick
        if ts != self._last_sb_ts:
            self._last_sb_ts = ts
            self._will_requote_bid = False
            self._will_requote_ask = False

        ref = self._ref_price(state)

        # Trigger 1: reference price drifted >= cancel_drift_threshold since last placed
        if self._last_ref_price > 0 and abs(ref - self._last_ref_price) >= self._cancel_drift_threshold:
            return self._mark_cancel(order)

        # Trigger 2: order has been resting too long (age from when it became fillable)
        active_since = order.ts_active if order.ts_active > 0 else order.ts_placed
        if ts - active_since > self._max_order_age_ns:
            return self._mark_cancel(order)

        # Trigger 3: a risk guard fired → replace stale orders with wider spread
        if ts < self._risk_widen_until_ts:
            return self._mark_cancel(order)

        # Trigger 4: OBI strongly against this order's side (optional, off by default)
        if self.obi_cancel_threshold > 0:
            obi = state.obi
            if order.side == Side.BID and obi < -self.obi_cancel_threshold:
                return self._mark_cancel(order)
            if order.side == Side.ASK and obi > self.obi_cancel_threshold:
                return self._mark_cancel(order)

        return False

    def _mark_cancel(self, order: Order) -> bool:
        """Record that this side will be requoted this tick and return True."""
        if order.side == Side.BID:
            self._has_open_bid = False
            self._will_requote_bid = True
        else:
            self._has_open_ask = False
            self._will_requote_ask = True
        return True

    def on_fill(self, fill: Fill, state: MarketState) -> None:
        if fill.side == Side.BID:
            self._has_open_bid = False
        else:
            self._has_open_ask = False

    def on_market_trade(self, ts: int, price: float, size: float,
                         is_maker_ask: int, state: MarketState) -> None:
        is_large = self._large_trade.check_and_update(size)
        if is_large:
            self._risk_widen_until_ts = max(self._risk_widen_until_ts, ts + self.risk_widen_duration_ns)
