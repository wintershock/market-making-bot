"""
Data loading utilities for market-making backtest.

All three data sources (orderbook, trades, fundings) are loaded and
schema-validated here. Timestamps are normalized to nanoseconds (int64).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import polars as pl


# ── Expected schemas ─────────────────────────────────────────────────────────

OB_LEVELS = 20

OB_REQUIRED_COLS = (
    ["datetime"]
    + [f"bid_price_{i}" for i in range(1, OB_LEVELS + 1)]
    + [f"ask_price_{i}" for i in range(1, OB_LEVELS + 1)]
    + [f"bid_qty_{i}" for i in range(1, OB_LEVELS + 1)]
    + [f"ask_qty_{i}" for i in range(1, OB_LEVELS + 1)]
)

TRADES_REQUIRED_COLS = ["datetime", "price", "size", "is_maker_ask"]
FUNDINGS_REQUIRED_COLS = ["datetime", "funding_rate"]


# ── Internal helpers ─────────────────────────────────────────────────────────

def _resolve_ts(df: pl.DataFrame) -> pl.DataFrame:
    """Ensure 'datetime' column is Int64 nanoseconds."""
    dt_col = df["datetime"]
    if dt_col.dtype in (pl.Datetime("ns"), pl.Datetime("us"), pl.Datetime("ms")):
        df = df.with_columns(
            pl.col("datetime").cast(pl.Int64).alias("datetime")
        )
    elif dt_col.dtype == pl.Int64:
        pass  # already nanoseconds (assumed)
    else:
        raise ValueError(f"Unexpected datetime dtype: {dt_col.dtype}")
    return df


def _check_required_cols(df: pl.DataFrame, required: list[str], source: str) -> None:
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"[{source}] Missing columns: {missing}")


# ── Public loaders ───────────────────────────────────────────────────────────

def load_orderbook(path: str | Path) -> pl.DataFrame:
    """
    Load a single-day orderbook parquet file.

    Returns a DataFrame with:
      - datetime: Int64 nanosecond timestamp
      - bid_price_i, ask_price_i, bid_qty_i, ask_qty_i for i in 0..19
    """
    df = pl.read_parquet(path)
    _check_required_cols(df, OB_REQUIRED_COLS, f"orderbook:{path}")
    df = _resolve_ts(df)
    return df


def load_trades(path: str | Path) -> pl.DataFrame:
    """
    Load a single-day trades parquet file.

    Returns a DataFrame with:
      - datetime: Int64 nanosecond timestamp
      - price: float
      - size: float
      - is_maker_ask: int (1 = taker is buyer, 0 = taker is seller)
    """
    df = pl.read_parquet(path)
    _check_required_cols(df, TRADES_REQUIRED_COLS, f"trades:{path}")
    df = _resolve_ts(df)
    return df


def load_fundings(path: str | Path) -> pl.DataFrame:
    """
    Load a single-day fundings parquet file.

    Returns a DataFrame with:
      - datetime: Int64 nanosecond timestamp
      - funding_rate: float
    """
    df = pl.read_parquet(path)
    _check_required_cols(df, FUNDINGS_REQUIRED_COLS, f"fundings:{path}")
    df = _resolve_ts(df)
    return df


def load_day(data_root: str | Path, date: str) -> dict[str, pl.DataFrame]:
    """
    Load all three data sources for a given date string (YYYY-MM-DD).

    Returns {'orderbook': df, 'trades': df, 'fundings': df}.
    """
    root = Path(data_root)
    return {
        "orderbook": load_orderbook(root / "orderbook" / f"{date}.parquet"),
        "trades":    load_trades(root / "trades"    / f"{date}.parquet"),
        "fundings":  load_fundings(root / "fundings" / f"{date}.parquet"),
    }
