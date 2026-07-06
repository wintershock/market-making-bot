# ETH Perpetual Futures Market-Making Backtesting System

An event-driven market-making strategy and backtesting framework for ETH perpetual futures, featuring core modules including microprice-based reference pricing, inventory-aware quoting, and a dOBI timing guard.

**Data range:** 2026-03-19 to 2026-03-21, covering 3 days of L2 order book snapshots, trade-by-trade executions, and funding rates.

---

## Strategy Overview

This project implements an event-driven backtesting framework for an ETH perpetual futures market-making strategy. The strategy is not intended to predict ETH’s short- to medium-term direction. Instead, it aims to capture bid-ask spreads through two-sided quoting while controlling inventory risk and reducing exposure to adverse selection from strongly directional order flow.

The final strategy consists of the following components:

1. **Microprice as the Quote Center**
   Uses microprice, which incorporates top-of-book bid and ask quantities, rather than a simple mid-price, as the reference price for two-sided quotes. This allows quotes to react immediately to order book imbalance (OBI).

2. **Inventory-Aware Quoting and Position Constraints**
   Quote prices and order sizes dynamically adjust with the current inventory. When the strategy is net long, it reduces its willingness to buy and increases its willingness to sell; when net short, the opposite applies. A hard inventory limit is also enforced to prevent excessive directional exposure during one-sided markets.

3. **dOBI Timing Guard**
   When order book imbalance deteriorates rapidly over a very short period, the strategy temporarily suppresses new quotes on the side exposed to higher adverse-selection risk. The goal is not simply to reduce trading frequency, but to filter out fills that are more likely to be followed by unfavorable price movements.

4. **Event-Driven Order and Fill Simulation**
   The backtester explicitly simulates order placement, cancellation, order activation latency, partial fills, inventory updates, and realized / unrealized PnL. It also supports fill-pressure stress testing under different queue-position assumptions.

5. **Funding Rate Treatment**
   Funding rates were previously tested as an input for adjusting the target inventory. However, experiments showed that their direct contribution to returns was small, while the induced inventory shifts introduced more noise. Therefore, funding is not used as a primary inventory-driving signal in the recommended final configuration.

## Key Findings

2. **Microprice materially improves execution quality:** Using microprice as the quoting reference reduces adverse selection. Compared with the mid-price version, PnL per fill improves by approximately 2×.

3. **The dOBI Timing Guard is validated as effective:** Under the signal-quality-reliable queue = 0.0 scenario, the dOBI guard increases mm_realized from +32.5 to +61.3 USD (+28.8 USD, approximately 89%). The bad-fill rate declines by 4 percentage points, post-fill 200ms adverse selection improves by approximately 0.15bps, and the effect is consistent across all three days.

4. **Absolute PnL is highly sensitive to queue assumptions:** As queue priority increases from 0.0 to 0.8, the Base strategy’s 3-day mm_realized declines from +32.5 to -79.0 USD. The dOBI / Combined guards improve results across all three queue scenarios, but cannot fundamentally eliminate the disadvantage caused by poor queue position.

---

## Final Strategy Configuration

```text
Reference price     : microprice (order-book-pressure-weighted mid-price)
Inventory control   : inventory-aware spread skew + size scaling
Timing protection   : dOBI guard (threshold = 0.3, validated through 3-day discovery + validation)
Qty-drop guard      : enabled when queue pressure ≥ 0.5; disabled otherwise
Funding target      : disabled (minimal PnL contribution and introduces inventory noise)
Order management    : replace-mode quoting, max_age = 0.5s, drift threshold = 1 tick
```

---

## Core Metrics Summary (3-Day Aggregate, queue = 0.0)

| Metric                                          |      Base | dOBI (Recommended) |     Δ     |
| ----------------------------------------------- | --------: | :----------------: | :-------: |
| total PnL (including unrealized PnL)            | +26.0 USD |      +64.0 USD     |   +38.0   |
| **mm_realized PnL** (pure market-making profit) | +32.5 USD |    **+61.3 USD**   | **+28.8** |
| **EOD net PnL** (after forced closeout)         | +22.2 USD |    **+60.1 USD**   | **+37.9** |
| Number of fills                                 |     9,170 |        8,121       |    -11%   |
| Filled volume (ETH)                             |     684.5 |        598.9       |    -12%   |
| Maximum inventory                               |  2.92 ETH |      2.66 ETH      |           |
| Bad-fill rate                                   |      ~14% |      **~10%**      |  **-4pp** |
| Adverse selection (200ms)                       |  Baseline |    **-0.15bps**    |           |
| Maximum drawdown                                |  87.8 USD |    **86.9 USD**    |           |

> **Note:** mm_realized = portfolio.realized_pnl, representing locked-in profit from completed two-sided trades and excluding unrealized PnL.
> EOD net PnL = total_pnl − |end-of-day inventory| × closing mid-price × taker_fee (0.05%).

---

## Main Limitations

1. **Queue position cannot be reconstructed:** L2 snapshots cannot recover the true order queue. The queue priority assumption directly determines absolute profitability. When queue_position_frac ≥ 0.5, all strategy variants produce losses over the 3-day test period.

2. **Sensitivity to maker rebates and cost assumptions:** The current configuration assumes a -1bps maker rebate (maker_fee = -0.0001). Removing the rebate (maker_fee = 0) reduces the Base strategy’s 3-day mm_realized by approximately $147, substantially narrowing the profitability window.

3. **A 3-day sample is insufficient to establish tradable alpha:** The experiments validate the mechanism—signal → execution quality → profit—rather than statistically significant positive expected returns. Long-term performance requires more data and live-trading validation.

---

## Project Structure

```text
market-making-bot/
├── src/
│   ├── engine/          # Event-driven backtesting engine (OrderManager, matching logic)
│   ├── strategy/        # Market-making strategy (mm_v1: microprice + inventory skew + dOBI guard)
│   ├── portfolio/       # Inventory and PnL accounting (realized / unrealized / funding)
│   ├── metrics/         # Metric calculations (Sharpe, maximum drawdown, EOD liquidation cost)
│   ├── data/            # Data loading and preprocessing
│   └── run_backtest.py  # Single-configuration backtest entry point
├── configs/             # Experiment configurations (YAML)
│   ├── mm_v1_q00_dobi.yaml      ← Recommended final configuration
│   ├── mm_v1_q00_base.yaml
│   ├── mm_v1_q05_*.yaml
│   ├── mm_v1_q08_*.yaml
│   └── mm_v1_lat*.yaml          ← Latency sensitivity experiments
├── outputs/             # Fill logs (JSON), metrics (JSON), charts
├── tests/               # Unit tests (54 tests, all passed)
├── docs/                # Research diagnostic reports
├── Report.pdf
├── Technical_Appendix.pdf
├── README.md
└── requirements.txt
```

---

## Reproduction Instructions

### 1. Environment Setup

```bash
pip install -r requirements.txt
```

Python ≥ 3.10 + polars / pandas / pyyaml / matplotlib / pytest.

### 2. Run the Recommended Strategy (queue = 0.0, dOBI guard)

```bash
python src/run_backtest.py --config configs/mm_v1_q00_dobi.yaml
```

Outputs are saved in `outputs/q00_dobi/`, including:

* `fills_YYYY-MM-DD.json` — trade-by-trade fill logs
* `metrics_YYYY-MM-DD.json` — daily metrics, including EOD liquidation fields

### 3. Run the Full Set of Comparison Experiments

```bash
# queue × strategy (9 configurations)
python src/run_backtest.py --config configs/mm_v1_q00_base.yaml
python src/run_backtest.py --config configs/mm_v1_q00_dobi.yaml
python src/run_backtest.py --config configs/mm_v1_q00_combined.yaml
# ... repeat similarly for q05 / q08

# Latency sensitivity (6 configurations)
python src/run_backtest.py --config configs/mm_v1_lat10_base2.yaml
python src/run_backtest.py --config configs/mm_v1_lat30_base2.yaml
python src/run_backtest.py --config configs/mm_v1_lat50_base2.yaml
```

### 4. Run Unit Tests

```bash
python -m pytest tests/ -q   # Expected: 54 passed
```

---

## Report Index

| File                                  | Contents                                                                                 |
| ------------------------------------- | ---------------------------------------------------------------------------------------- |
| `Report.pdf`                          | Strategy design, key results, PnL attribution, and robustness summary (8–12 pages)       |
| `Technical_Appendix.pdf`              | Complete experiment tables, signal diagnostics, audit validation, and code documentation |
| `docs/11.timing_guard_diagnostics.md` | Full Timing Guard diagnostics, including EOD validation and latency re-experiments       |
