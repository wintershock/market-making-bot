"""
Data Quality Check — ETH Perpetual Market Making Dataset
=========================================================
Checks orderbook, trades, fundings for 2026-03-19 ~ 2026-03-21.
Run from project root:  python notebooks/01_data_quality.py
Output: reports/data_quality.md
"""

from __future__ import annotations

import sys
import os
from pathlib import Path
from datetime import datetime

import polars as pl
import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).parent.parent))
from src.data.loader import load_day, OB_LEVELS

DATA_ROOT = Path("take-home-project/take-home-project/data")
DATES = ["2026-03-19", "2026-03-20", "2026-03-21"]
REPORT_PATH = Path("reports/data_quality.md")

lines: list[str] = []


def log(s: str = "") -> None:
    print(s, flush=True)
    lines.append(s)


# ── Helpers ──────────────────────────────────────────────────────────────────

def ns_to_s(ns: int) -> float:
    return ns / 1e9


def interval_stats(ts: pl.Series) -> dict:
    diffs = ts.diff().drop_nulls()
    return {
        "min_ns":    int(diffs.min()),
        "max_ns":    int(diffs.max()),
        "mean_ns":   float(diffs.mean()),
        "median_ns": float(diffs.median()),
        "n_gaps_1s": int((diffs > 1_000_000_000).sum()),
    }


# ── Per-day checks ──────────────────────────────────────────────────────────

def check_orderbook(df: pl.DataFrame, date: str) -> None:
    log(f"\n### Orderbook — {date}")
    log(f"- Rows: {len(df):,}")

    # Timestamp
    ts = df["datetime"]
    n_dup = len(df) - ts.n_unique()
    n_out_of_order = int((ts.diff().drop_nulls() < 0).sum())
    log(f"- Duplicate timestamps: {n_dup}")
    log(f"- Out-of-order timestamps: {n_out_of_order}")

    stats = interval_stats(ts.sort())
    log(f"- Snapshot interval (sorted): min={stats['min_ns']/1e6:.2f}ms  "
        f"mean={stats['mean_ns']/1e6:.2f}ms  max={stats['max_ns']/1e6:.2f}ms")
    log(f"- Gaps > 1s: {stats['n_gaps_1s']}")

    # Monotonicity of bid/ask levels
    bid_prices = [f"bid_price_{i}" for i in range(1, OB_LEVELS + 1)]
    ask_prices = [f"ask_price_{i}" for i in range(1, OB_LEVELS + 1)]

    n_bid_invert = 0
    for i in range(OB_LEVELS - 1):
        bad = (df[bid_prices[i]] < df[bid_prices[i + 1]]).sum()
        n_bid_invert += int(bad)

    n_ask_invert = 0
    for i in range(OB_LEVELS - 1):
        bad = (df[ask_prices[i]] > df[ask_prices[i + 1]]).sum()
        n_ask_invert += int(bad)

    log(f"- Bid monotonicity violations (bid_i < bid_i+1): {n_bid_invert}")
    log(f"- Ask monotonicity violations (ask_i > ask_i+1): {n_ask_invert}")

    # Bid-ask cross at top of book
    n_cross = int((df["bid_price_1"] >= df["ask_price_1"]).sum())
    log(f"- Bid-ask cross (bid_1 >= ask_1): {n_cross}")

    # NaN / zero qty
    all_qty_cols = [f"bid_qty_{i}" for i in range(1, OB_LEVELS + 1)] + \
                   [f"ask_qty_{i}" for i in range(1, OB_LEVELS + 1)]
    n_nan_qty = sum(int(df[c].is_null().sum()) for c in all_qty_cols)
    n_zero_qty = sum(int((df[c] == 0).sum()) for c in all_qty_cols)
    n_neg_qty = sum(int((df[c] < 0).sum()) for c in all_qty_cols)
    log(f"- NaN qty entries: {n_nan_qty}")
    log(f"- Zero qty entries: {n_zero_qty}")
    log(f"- Negative qty entries: {n_neg_qty}")

    # Mid price range
    mid = (df["bid_price_1"] + df["ask_price_1"]) / 2
    log(f"- Mid price range: [{mid.min():.2f}, {mid.max():.2f}] USD")
    spread = df["ask_price_1"] - df["bid_price_1"]
    log(f"- BBO spread: min={spread.min():.4f}  mean={spread.mean():.4f}  max={spread.max():.4f} USD")


def check_trades(df: pl.DataFrame, date: str) -> None:
    log(f"\n### Trades — {date}")
    log(f"- Rows: {len(df):,}")

    ts = df["datetime"]
    n_dup = len(df) - ts.n_unique()
    n_out_of_order = int((ts.diff().drop_nulls() < 0).sum())
    log(f"- Duplicate timestamps: {n_dup}")
    log(f"- Out-of-order timestamps: {n_out_of_order}")

    # Price/size sanity
    n_neg_price = int((df["price"] <= 0).sum())
    n_neg_size = int((df["size"] <= 0).sum())
    n_nan_price = int(df["price"].is_null().sum())
    log(f"- Non-positive price: {n_neg_price}  |  NaN price: {n_nan_price}")
    log(f"- Non-positive size: {n_neg_size}")

    # is_maker_ask distribution
    val_counts = df["is_maker_ask"].value_counts()
    log(f"- is_maker_ask distribution: {val_counts.to_dict(as_series=False)}")
    unexpected = df["is_maker_ask"].filter(~df["is_maker_ask"].is_in([0, 1]))
    log(f"- Unexpected is_maker_ask values: {len(unexpected)}")

    log(f"- Price range: [{df['price'].min():.2f}, {df['price'].max():.2f}] USD")
    log(f"- Size range: [{df['size'].min():.6f}, {df['size'].max():.6f}] ETH")
    log(f"- Total volume: {df['size'].sum():.2f} ETH")


def check_fundings(df: pl.DataFrame, date: str) -> None:
    log(f"\n### Fundings — {date}")
    log(f"- Rows: {len(df):,}")

    ts = df["datetime"].sort()
    stats = interval_stats(ts)
    log(f"- Interval: min={stats['min_ns']/1e9:.1f}s  mean={stats['mean_ns']/1e9:.1f}s  "
        f"max={stats['max_ns']/1e9:.1f}s")
    log(f"- Gaps > 60s: {int((ts.diff().drop_nulls() > 60_000_000_000).sum())}")

    n_nan = int(df["funding_rate"].is_null().sum())
    log(f"- NaN funding_rate: {n_nan}")
    log(f"- funding_rate range: [{df['funding_rate'].min():.8f}, {df['funding_rate'].max():.8f}]")
    log(f"- funding_rate mean: {df['funding_rate'].mean():.8f}  std: {df['funding_rate'].std():.8f}")


def check_cross_alignment(ob: pl.DataFrame, trades: pl.DataFrame, date: str) -> None:
    """Sample 100 trades and check if price falls within OB bid/ask at nearest timestamp."""
    log(f"\n### Cross-alignment (OB vs Trades) — {date}")

    sample = trades.sample(min(100, len(trades)), seed=42).sort("datetime")
    ob_sorted = ob.sort("datetime")

    n_outside = 0
    for row in sample.iter_rows(named=True):
        trade_ts = row["datetime"]
        idx = ob_sorted["datetime"].search_sorted(trade_ts, side="left")
        idx = max(0, min(idx, len(ob_sorted) - 1))
        ob_row = ob_sorted[idx]
        bid0 = ob_row["bid_price_1"][0]
        ask0 = ob_row["ask_price_1"][0]
        if not (bid0 <= row["price"] <= ask0 * 1.01):
            n_outside += 1

    pct = 100 * n_outside / min(100, len(trades))
    log(f"- Sampled {min(100, len(trades))} trades; {n_outside} ({pct:.1f}%) have price outside [bid_0, ask_0*1.01]")
    if pct > 10:
        log("  [WARN] High mismatch -- possible timestamp misalignment between OB and trades")


# ── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    log("# Data Quality Report")
    log(f"Generated: {datetime.now().isoformat()}")
    log(f"Data root: {DATA_ROOT.resolve()}")

    for date in DATES:
        log(f"\n---\n## {date}")
        try:
            data = load_day(DATA_ROOT, date)
        except Exception as e:
            log(f"ERROR loading {date}: {e}")
            continue

        check_orderbook(data["orderbook"], date)
        check_trades(data["trades"], date)
        check_fundings(data["fundings"], date)
        check_cross_alignment(data["orderbook"], data["trades"], date)

    log("\n---\n## Summary of Assumptions & Limitations")
    log("- Timestamp alignment: assumed both OB and trades use the same exchange clock (nanoseconds UTC).")
    log("- Orderbook data represents snapshots (not deltas); gaps indicate missing snapshots, not zero activity.")
    log("- `is_maker_ask=1` interpreted as: taker is buyer (lifts ask), maker is on sell side.")
    log("- `is_maker_ask=0` interpreted as: taker is seller (hits bid), maker is on buy side.")
    log("- funding_rate assumed to be per-funding-interval rate (not annualized); settlement applied each event.")

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nReport written to {REPORT_PATH}")


if __name__ == "__main__":
    main()
