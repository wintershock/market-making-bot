"""
Performance metrics computation from backtest results.

Inputs: portfolio history (List[PortfolioSnapshot]) and fills log.
Outputs: a dict of scalar metrics for reporting.
"""

from __future__ import annotations

import math
from typing import Dict, List, Any

from src.portfolio.portfolio import PortfolioSnapshot
from src.strategy.base import Fill, Side


def compute_metrics(
    snapshots: List[PortfolioSnapshot],
    fills: List[Fill],
    max_inventory_limit: float | None = None,
) -> Dict[str, Any]:
    """
    Compute summary performance metrics.

    Parameters
    ----------
    max_inventory_limit : float, optional
        If given, used to count how many snapshots breach |inventory| > limit
        (Day1 regression check: replace-mode quoting should keep this at ~0).

    Returns
    -------
    dict with keys:
      total_pnl, realized_pnl (spread-capture PnL), unrealized_pnl (mark-to-market),
      funding_pnl, n_fills, fill_volume_eth, fill_volume_usd, n_buys, n_sells,
      avg_inventory, std_inventory, max_inventory, min_inventory, n_inventory_breaches,
      sharpe_approx (snapshot-level), max_drawdown
    """
    if not snapshots:
        return {}

    total_pnls = [s.total_pnl for s in snapshots]
    inventories = [s.inventory for s in snapshots]

    # PnL breakdown (last snapshot)
    last = snapshots[-1]
    metrics: Dict[str, Any] = {
        "total_pnl":      last.total_pnl,
        "realized_pnl":   last.realized_pnl,
        "unrealized_pnl": last.unrealized_pnl,
        "funding_pnl":    last.funding_pnl,
    }

    # Fill statistics
    metrics["n_fills"] = len(fills)
    metrics["n_buys"]  = sum(1 for f in fills if f.side == Side.BID)
    metrics["n_sells"] = sum(1 for f in fills if f.side == Side.ASK)
    metrics["fill_volume_eth"] = sum(f.qty for f in fills)
    metrics["fill_volume_usd"] = sum(f.qty * f.price for f in fills)

    # Inventory statistics
    avg_inv = sum(inventories) / len(inventories)
    metrics["avg_inventory"] = avg_inv
    metrics["std_inventory"] = math.sqrt(sum((i - avg_inv) ** 2 for i in inventories) / len(inventories))
    metrics["max_inventory"] = max(inventories)
    metrics["min_inventory"] = min(inventories)
    if max_inventory_limit is not None:
        metrics["n_inventory_breaches"] = sum(1 for i in inventories if abs(i) > max_inventory_limit)

    # Approximate Sharpe on snapshot-level total PnL differences
    if len(total_pnls) > 1:
        returns = [total_pnls[i] - total_pnls[i - 1] for i in range(1, len(total_pnls))]
        mean_r = sum(returns) / len(returns)
        var_r = sum((r - mean_r) ** 2 for r in returns) / len(returns)
        std_r = math.sqrt(var_r) if var_r > 0 else 1e-12
        metrics["sharpe_approx"] = mean_r / std_r
    else:
        metrics["sharpe_approx"] = float("nan")

    # Max drawdown on total PnL curve
    peak = float("-inf")
    max_dd = 0.0
    for pnl in total_pnls:
        if pnl > peak:
            peak = pnl
        dd = peak - pnl
        if dd > max_dd:
            max_dd = dd
    metrics["max_drawdown"] = max_dd

    return metrics


def print_metrics(metrics: Dict[str, Any], label: str = "Results") -> None:
    print(f"\n{'=' * 50}")
    print(f"  {label}")
    print(f"{'=' * 50}")
    for k, v in metrics.items():
        if isinstance(v, float):
            print(f"  {k:<25} {v:>15.6f}")
        else:
            print(f"  {k:<25} {v:>15}")
    print(f"{'=' * 50}\n")
