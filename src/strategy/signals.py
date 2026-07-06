"""
Rolling signal helpers used by MMStrategyV1 (Day 2).

All windows are maintained as fixed-length / time-bounded deques to avoid
O(n^2) rescans on every orderbook tick (see 3daysplan.md Day2 §2).
"""

from __future__ import annotations

import math
from collections import deque
from typing import Deque, Tuple


class RollingVolatility:
    """
    Maintains a rolling window (by elapsed time, in seconds) of log-returns
    and computes the realized (log-return) standard deviation over that window.

    Used as the `volatility_adj` input to the quoting half-spread formula
    (docs/mm_strategy_v1_design.md §2.3, §3.1).

    Implementation note: maintains running sum/sum-of-squares of returns so that
    each update() call is O(1) amortized instead of O(window_size) -- important
    since this is called on every orderbook tick (millions of times per backtest day).
    """

    def __init__(self, window_s: float = 30.0):
        self.window_ns = int(window_s * 1e9)
        self._rets: Deque[Tuple[int, float]] = deque()   # (ts, log_return)
        self._sum: float = 0.0
        self._sumsq: float = 0.0
        self._last_price: float = 0.0

    def update(self, ts: int, mid: float) -> float:
        """Push a new mid-price observation and return the current realized volatility."""
        if mid > 0 and self._last_price > 0:
            ret = math.log(mid / self._last_price)
            self._rets.append((ts, ret))
            self._sum += ret
            self._sumsq += ret * ret
        if mid > 0:
            self._last_price = mid

        cutoff = ts - self.window_ns
        while self._rets and self._rets[0][0] < cutoff:
            _, old_ret = self._rets.popleft()
            self._sum -= old_ret
            self._sumsq -= old_ret * old_ret

        n = len(self._rets)
        if n < 2:
            return 0.0
        mean = self._sum / n
        var = self._sumsq / n - mean * mean
        return math.sqrt(var) if var > 0 else 0.0


class RollingMomentum:
    """
    Tracks price change over a short rolling window (seconds), used as the
    short-term momentum guard signal (docs/mm_strategy_v1_design.md §5.2 条件3).
    """

    def __init__(self, window_s: float = 1.0):
        self.window_ns = int(window_s * 1e9)
        self._buf: Deque[Tuple[int, float]] = deque()

    def update(self, ts: int, mid: float) -> float:
        self._buf.append((ts, mid))
        cutoff = ts - self.window_ns
        while self._buf and self._buf[0][0] < cutoff:
            self._buf.popleft()

        if len(self._buf) < 2:
            return 0.0
        old_ts, old_mid = self._buf[0]
        if old_mid <= 0:
            return 0.0
        return (mid - old_mid) / old_mid


class RollingLargeTradeDetector:
    """
    Maintains a rolling window of the most recent N trade sizes and flags
    whether a new trade size exceeds the given percentile of the recent
    distribution (docs/mm_strategy_v1_design.md §2.4, §5.2 条件2).

    Uses a fixed-length deque (O(window_n log window_n) per check via sort;
    window_n is kept small, e.g. 500, so this remains cheap per event).
    """

    def __init__(self, window_n: int = 500, pctl: float = 0.99, min_samples: int = 30):
        self._buf: Deque[float] = deque(maxlen=window_n)
        self.pctl = pctl
        self.min_samples = min_samples

    def check_and_update(self, size: float) -> bool:
        """Return True if `size` is a large-trade outlier relative to recent history, then record it."""
        is_large = False
        if len(self._buf) >= self.min_samples:
            sorted_buf = sorted(self._buf)
            idx = min(len(sorted_buf) - 1, int(self.pctl * len(sorted_buf)))
            threshold = sorted_buf[idx]
            is_large = size >= threshold
        self._buf.append(size)
        return is_large
