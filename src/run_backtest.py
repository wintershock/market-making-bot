"""
run_backtest.py — entry point for the backtest.

Usage:
    python src/run_backtest.py                          # uses configs/baseline.yaml
    python src/run_backtest.py --config configs/baseline.yaml --date 2026-03-19

The engine is wired with StubStrategy by default (Day 1 skeleton validation).
Replace the strategy instance in _build_strategy() on Day 2+.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data.loader import load_day
from src.engine.engine import BacktestEngine
from src.metrics.metrics import compute_metrics, print_metrics
from src.strategy.base import BaseStrategy
from src.strategy.stub import StubStrategy
from src.strategy.mm_v1 import MMStrategyV1

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


# ── Strategy factory ─────────────────────────────────────────────────────────

def _build_strategy(cfg: dict) -> BaseStrategy:
    """
    Instantiate the strategy from config.
    Add new strategy types here as Day 2/3 strategies are implemented.
    """
    name = cfg["strategy"]["name"]
    params = cfg["strategy"]

    if name == "stub":
        return StubStrategy(
            half_spread=params.get("half_spread", 0.5),
            order_qty=params.get("order_qty", 0.1),
        )
    elif name == "mm_v1":
        return MMStrategyV1(
            base_spread=params.get("base_spread", 0.08),
            gamma_inv=params.get("gamma_inv", 0.01),
            gamma_obi=params.get("gamma_obi", 0.00002),
            vol_adj=params.get("vol_adj", 1.0),
            max_inventory=cfg["backtest"]["max_inventory"],
            order_qty_base=params.get("order_qty_base", 0.1),
            vol_window_s=params.get("vol_window_s", 30.0),
            momentum_window_s=params.get("momentum_window_s", 1.0),
            momentum_threshold=params.get("momentum_threshold", 0.0005),
            large_trade_pctl=params.get("large_trade_pctl", 0.99),
            large_trade_window_n=params.get("large_trade_window_n", 500),
            risk_widen_multiplier=params.get("risk_widen_multiplier", 2.0),
            risk_widen_duration_s=params.get("risk_widen_duration_s", 5.0),
            k_funding=params.get("k_funding", 0.0),
            funding_rate_std=params.get("funding_rate_std", 0.0001),
            use_microprice=params.get("use_microprice", True),
            cancel_drift_ticks=params.get("cancel_drift_ticks", 2.0),
            tick_size=params.get("tick_size", 0.1),
            max_order_age_s=params.get("max_order_age_s", 5.0),
            obi_cancel_threshold=params.get("obi_cancel_threshold", 0.0),
            timing_guard=params.get("timing_guard", False),
            use_dobi_guard=params.get("use_dobi_guard", True),
            use_qty_drop_guard=params.get("use_qty_drop_guard", True),
            dobi_guard_threshold=params.get("dobi_guard_threshold", 0.3),
            qty_drop_frac=params.get("qty_drop_frac", 0.5),
            random_guard=params.get("random_guard", False),
            random_guard_frac=params.get("random_guard_frac", 0.15),
            random_seed=params.get("random_seed", 42),
        )
    else:
        raise ValueError(f"Unknown strategy: {name}. Add it to _build_strategy().")


# ── Per-day run ───────────────────────────────────────────────────────────────

def run_single_day(cfg: dict, date: str, output_dir: Path) -> dict:
    data_root = Path(cfg["backtest"]["data_root"])
    logger.info(f"Loading data for {date} from {data_root}")
    data = load_day(data_root, date)

    strategy = _build_strategy(cfg)
    ex_cfg = cfg["execution"]
    bt_cfg = cfg["backtest"]

    engine = BacktestEngine(
        strategy=strategy,
        maker_fee=ex_cfg["maker_fee"],
        taker_fee=ex_cfg["taker_fee"],
        max_inventory=bt_cfg["max_inventory"],
        snapshot_every_n_ob=1000,
        order_latency_ms=ex_cfg.get("order_latency_ms", 0.0),
        cancel_latency_ms=ex_cfg.get("cancel_latency_ms", 0.0),
        queue_position_frac=ex_cfg.get("queue_position_frac", 0.0),
    )

    logger.info(f"Running backtest for {date}...")
    snapshots = engine.run(
        ob_df=data["orderbook"],
        trades_df=data["trades"],
        fundings_df=data["fundings"],
    )

    fills = engine.order_manager.all_fills()
    metrics = compute_metrics(snapshots, fills, max_inventory_limit=bt_cfg["max_inventory"])

    # ── EOD forced liquidation ───────────────────────────────────────────────
    # Always compute EOD metrics; report cost of closing residual inventory
    # at last mid price with taker_fee (market order assumption).
    eod_inv      = engine.portfolio.inventory
    last_mid     = snapshots[-1].mid_price if snapshots else 0.0
    taker_fee    = ex_cfg["taker_fee"]
    forced_cost  = abs(eod_inv) * last_mid * taker_fee          # USD cost
    net_pnl_eod  = metrics["total_pnl"] - forced_cost           # unrealized already in total_pnl
    mm_realized  = metrics["realized_pnl"]                      # pure maker spread capture
    metrics["eod_inventory"]      = eod_inv
    metrics["mm_realized_pnl"]    = mm_realized
    metrics["forced_close_cost"]  = forced_cost
    metrics["net_pnl_eod"]        = net_pnl_eod

    print_metrics(metrics, label=f"{date} — {cfg['strategy']['name']}")

    # Save fills log
    output_dir.mkdir(parents=True, exist_ok=True)
    fills_path = output_dir / f"fills_{date}.json"
    fills_data = [
        {"order_id": f.order_id, "side": f.side.value,
         "price": f.price, "qty": f.qty, "ts": f.ts}
        for f in fills
    ]
    fills_path.write_text(json.dumps(fills_data, indent=2))
    logger.info(f"Fills log saved to {fills_path} ({len(fills)} fills)")

    # Save order/cancel/fill audit trail
    audit_path = output_dir / f"audit_{date}.json"
    audit_path.write_text(json.dumps(engine.order_manager.audit_log(), indent=2))

    # Save PnL/inventory snapshot time series (3-way PnL decomposition: spread-capture,
    # funding, mark-to-market) for downstream plotting and cross-strategy comparison.
    snap_path = output_dir / f"snapshots_{date}.json"
    snap_data = [
        {"ts": s.ts, "inventory": s.inventory, "mid_price": s.mid_price,
         "realized_pnl": s.realized_pnl, "unrealized_pnl": s.unrealized_pnl,
         "funding_pnl": s.funding_pnl, "total_pnl": s.total_pnl}
        for s in snapshots
    ]
    snap_path.write_text(json.dumps(snap_data, indent=2))

    # Save metrics
    metrics_path = output_dir / f"metrics_{date}.json"
    metrics_path.write_text(json.dumps(
        {k: (v if not isinstance(v, float) or v == v else None) for k, v in metrics.items()},
        indent=2
    ))

    return metrics


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Market-making backtest runner")
    parser.add_argument("--config", default="configs/baseline.yaml")
    parser.add_argument("--date", default=None,
                        help="Run a single date (YYYY-MM-DD). If not set, runs all dates in config.")
    args = parser.parse_args()

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        logger.error(f"Config not found: {cfg_path}")
        sys.exit(1)

    with open(cfg_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    dates = [args.date] if args.date else cfg["backtest"]["dates"]
    out_root = Path(cfg["output"]["logs_dir"])

    all_metrics = {}
    for date in dates:
        try:
            metrics = run_single_day(cfg, date, out_root)
            all_metrics[date] = metrics
        except Exception as e:
            logger.error(f"Failed on {date}: {e}", exc_info=True)

    logger.info("Backtest complete.")


if __name__ == "__main__":
    main()
