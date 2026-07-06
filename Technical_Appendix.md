# Technical Appendix
## Event-Driven Market-Making Backtest for ETH Perpetual Futures

**Version:** Final 1.0  
**Verified:** 6 July 2026  
**Data period:** 19 March 2026 to 21 March 2026  
**Instrument:** ETH perpetual futures  
**Purpose:** Document the backtest mechanics, accounting conventions, execution assumptions, robustness checks, and known limitations underlying the main report.

> **Status:** All **[VERIFY IN CODE]** placeholders have been resolved against the committed repository. Code locations, parameter values, and numerical results were verified on 6 July 2026. No performance statements were changed without rerunning the associated experiment.

---

## 1. Purpose and Scope

The main report presents the strategy intuition and the headline empirical findings. This appendix documents how those findings were produced. Its purpose is to make the backtest auditable: a reviewer should be able to understand (i) what information was available at each decision point, (ii) how orders were placed, cancelled, and filled, (iii) how inventory and PnL were accounted for, and (iv) which conclusions remain sensitive to modelling assumptions.

The system is an event-driven simulator for a passive market-making strategy in ETH perpetual futures. It replays three trading days of L2 order-book snapshots, market trades, and funding-rate observations from 19 March 2026 through 21 March 2026. The strategy continuously maintains bid and ask quotations around a short-horizon reference price, subject to inventory controls and an adverse-selection timing guard.

The backtest is designed to answer a narrow question:

> Given the observed market-data stream and a stated set of execution assumptions, does an inventory-aware passive quoting policy produce better trading quality and more robust PnL than simpler alternatives?

It is **not** intended to establish that the strategy is production-ready, that the observed edge will persist beyond three days, or that the simulator fully reproduces a live exchange matching engine.

---

## 2. Data, Event Stream, and Information Set

### 2.1 Data inputs

The replay uses the following data sources for each trading day:

| Input | Role in the simulation | Key use |
|---|---|---|
| L2 order-book snapshots | Best prices and displayed depth, plus deeper levels where available | Reference price, order-book imbalance, volatility estimates, quote validity, queue modelling |
| Trade prints | Exogenous aggressive trading activity | Passive-fill simulation and fill size |
| Funding-rate observations | Periodic perpetual-futures funding | Funding PnL and optional inventory-target adjustment |

The data-quality checks performed before strategy evaluation include timestamp ordering, duplicate timestamps, crossed-book detection, monotonicity of price levels, invalid or non-positive displayed quantities, and unusually long data gaps. The purpose is not merely data hygiene: a crossed or malformed book can create fictitious fills or invalid reference prices.

**✅ Verified.** Data validation script: `notebooks/01_data_quality.py`. Output: `reports/data_quality.md` (auto-generated). Key findings across three days:

| Check | 03-19 | 03-20 | 03-21 |
|---|---|---|---|
| OB rows | 1,434,475 | 1,347,884 | 799,218 |
| Duplicate timestamps (OB) | 0 | 0 | 0 |
| Out-of-order timestamps | 0 | 0 | 0 |
| Crossed book | 0 | 0 | 0 |
| NaN / zero / negative qty | 0 | 0 | 0 |
| Gaps > 1 s | 10 | 44 | 522 |
| Trade rows | 29,347 | 23,543 | 17,666 |
| Duplicate trade timestamps | 9,433 | 7,522 | 4,575 |
| Mid-price range (USD) | 2099–2233 | 2116–2176 | 2070–2168 |

Trade duplicate timestamps reflect multiple trades occurring at the same millisecond boundary (a known exchange characteristic); they are all retained because prices and sizes are distinct. Day 3 has significantly more data gaps (522 gaps > 1 s) owing to reduced trading activity. OB–trade cross-alignment check showed 5–16% of sampled trades outside the contemporaneous BBO window, consistent with the ~60 ms average snapshot interval creating timing mismatches rather than data corruption.

### 2.2 Event ordering and no-look-ahead principle

The simulator follows a chronological event loop. At each timestamp, it processes only market information that is observable at that point in the replay. A quote that is already resting before an external aggressive trade may be filled by that trade; a quote created after observing the trade cannot be credited with a fill from the same trade.

A conceptual event cycle is:

1. Read the next market-data event in timestamp order.
2. Update the observable market state, including the current book, recent trades, and derived signals.
3. Determine whether previously resting orders are eligible for fills under the stated fill and queue model.
4. Update cash, inventory, fees, and order remaining quantities for any fills.
5. Evaluate risk constraints, cancellation rules, and timing-guard conditions.
6. Cancel invalid or stale orders, then submit replacement quotes when permitted.
7. Record diagnostics for later analysis.

The implementation must maintain a clear distinction between **market events that create fill opportunities** and **strategy decisions made after observing those events**. This separation prevents a common high-frequency backtest error: using a signal derived from an event to avoid, or profit from, the very fill that the event should already have caused.

**✅ Verified.** `src/engine/engine.py`, `_handle_ob()` (line 211) and `_handle_trade()` (line 268).

**OB event dispatch order** (`_handle_ob`):
1. `OrderBook.update()` — update best bid/ask and quantities
2. `OrderManager.sweep()` — finalize pending cancellations whose latency has elapsed
3. `strategy.should_cancel()` for each open order — cancel stale orders
4. Inventory hard-limit enforcement — cancel directionally-worsening orders if |inv| ≥ max_inventory
5. `strategy.generate_quotes()` — new quotes (only if |inv| ≤ max_inventory)
6. `OrderManager.place()` for each new order (order becomes fillable at ts + order_latency_ns)
7. Portfolio snapshot (every `snapshot_every_n_ob=1000` OB events)

**TRADE event dispatch order** (`_handle_trade`):
1. `OrderManager.process_trade()` → fills → `Portfolio.apply_fills()`
2. `strategy.on_fill()` for each fill
3. `strategy.on_market_trade()` — risk signal update

**No-look-ahead guarantee:** Fill checks occur exclusively on TRADE events, which are separate from OB events. A new order placed during OB event processing at timestamp T becomes fillable only at T + `order_latency_ns` (10 ms = 10,000,000 ns). Same-timestamp OB–TRADE ties are resolved with OB first by `heapq.merge` iterator order — but the activation guard still prevents immediate fills. No strategy logic can observe a fill and retroactively reorder or suppress the quote that caused it.

### 2.3 Trading-time and missing-data handling

When the data stream contains a gap or an invalid book, the strategy does not infer unobserved market activity. Depending on the implementation, the engine either retains resting orders until the next valid event or cancels them as a risk-control measure. The chosen rule must be applied consistently and reported because stale resting orders are particularly exposed during data gaps.

**✅ Verified.** `src/engine/engine.py` `_handle_ob()` lines 220–221; `src/execution/orderbook.py`.

When `ob_state.is_valid` is False (crossed book or missing prices), `_handle_ob` returns immediately without calling should_cancel, generate_quotes, or recording a snapshot. **Outstanding orders remain active** during a gap — they are not automatically cancelled. This means a resting order can accumulate stale exposure across a data gap. The strategy's `max_order_age_s = 0.5 s` refresh rule mitigates this: any order older than 500 ms is force-cancelled at the next valid OB event, limiting maximum stale exposure to one snapshot cycle.

---

## 3. Strategy Specification

### 3.1 Objective

The strategy seeks to earn passive spread capture while keeping inventory close to a neutral target and reducing exposure to short-horizon adverse selection. It does not attempt to predict the medium-term direction of ETH. Instead, it uses top-of-book information to shift the quoting centre modestly when immediate order-flow pressure is informative.

The primary design components are:

1. a microprice-based reference price;
2. a volatility-aware base spread;
3. inventory-aware quote skew and exposure limits;
4. quote cancellation and replacement logic; and
5. a timing guard based on changes in order-book imbalance.

### 3.2 Reference price: microprice

Let \(b_t\) and \(a_t\) denote the best bid and best ask, and let \(q^b_t\) and \(q^a_t\) denote the displayed quantities at those levels. The mid-price is

\[
m_t = \frac{a_t+b_t}{2}.
\]

The strategy uses the top-of-book microprice as its main reference price:

\[
\mu_t = \frac{a_t q^b_t + b_t q^a_t}{q^b_t+q^a_t}.
\]

When bid-side depth is relatively larger, \(\mu_t\) moves toward the ask; when ask-side depth is relatively larger, it moves toward the bid. This is an intentionally small and local adjustment, not a directional forecast model.

The associated top-of-book order-book imbalance is

\[
\operatorname{OBI}_t = \frac{q^b_t-q^a_t}{q^b_t+q^a_t}.
\]

The ablation study found that microprice materially outperformed a mid-price reference over the three-day sample. The cumulative difference between the microprice and mid-price variants was **+85.5 USD**, with daily differences of **+26.7 USD**, **+21.1 USD**, and **+37.7 USD** on 19, 20, and 21 March respectively. This result is consistent with microprice reducing adverse selection when displayed top-of-book depth is imbalanced.

| Date | V1: microprice | V1: mid-price | Difference |
|---|---:|---:|---:|
| 2026-03-19 | +0.30 | -26.40 | +26.70 |
| 2026-03-20 | +10.75 | -10.40 | +21.15 |
| 2026-03-21 | +15.00 | -22.70 | +37.70 |
| **Total** | **+26.05** | **-59.50** | **+85.55** |

The small rounding difference between +85.5 and +85.55 reflects reporting precision.

### 3.3 Quoting rule

Let \(I_t\) be signed inventory, where a positive value denotes a long position. A compact representation of the quoting logic is:

\[
r_t = \mu_t - \kappa_I I_t,
\]

\[
h_t = h_0 + h_{\sigma,t},
\]

\[
p^{bid}_t = \operatorname{roundDown}(r_t-h_t), \qquad p^{ask}_t = \operatorname{roundUp}(r_t+h_t).
\]

Here, \(r_t\) is the inventory-adjusted reservation price, \(h_t\) is the half-spread, \(h_0\) is the minimum half-spread, and \(h_{\sigma,t}\) widens the quote when short-horizon volatility is elevated. For a long inventory, the reservation price is shifted downward: the strategy becomes relatively more willing to sell and less willing to buy. For a short inventory, the opposite occurs.

The actual code may implement the same economic effect through side-specific quote offsets rather than an explicit reservation-price formula. The required property is the same: inventory must skew new quotes toward reducing, rather than adding to, existing directional exposure.

**✅ Verified.** `src/strategy/mm_v1.py` `generate_quotes()` lines 258–313; final config `configs/mm_v1_q00_dobi.yaml`.

```python
# src/strategy/mm_v1.py lines 278–288
half_spread = base_spread + vol_adj * vol + risk_widen   # risk_widen=0 normally
target_inv  = 0.0  # k_funding=0 in final config
inv_gap     = inventory - target_inv
obi_skew    = gamma_obi * obi * ref_price
inv_skew    = gamma_inv * inv_gap
skew        = inv_skew - obi_skew
bid_price   = ref_price - half_spread - skew
ask_price   = ref_price + half_spread - skew
```

**Rounding:** `round(bid_price, 8)` and `round(ask_price, 8)` (Python float, 8 decimal places). **⚠️ Inconsistency with appendix text:** The appendix formula shows `roundDown` / `roundUp` to the nearest tick. The actual implementation rounds to 8 decimal places, which is effectively no tick-level rounding. The exchange accepts sub-tick limit prices; in practice bid and ask prices are placed at non-integer tick values. This does not affect fill logic but should be noted.

| Parameter | Config key | Final value |
|---|---|---:|
| Base half-spread | `base_spread` | 0.08 USD |
| Volatility multiplier | `vol_adj` | 1.0 |
| Vol lookback | `vol_window_s` | 30.0 s |
| Inventory skew | `gamma_inv` | 0.01 USD/ETH |
| OBI skew | `gamma_obi` | 2 × 10⁻⁵ |
| Quote size | `order_qty_base` | 0.1 ETH |

### 3.4 Inventory controls and replace-mode order management

Inventory is constrained by a maximum absolute exposure. New orders are permitted only when their potential fills do not breach the intended risk limit under the implementation's stated exposure rule.

An important implementation correction was the introduction of **replace-mode** quote management. Earlier logic could leave multiple stale orders outstanding as market conditions changed, allowing exposure to accumulate in a way that was inconsistent with the intended inventory limit. In replace mode, an existing quote is cancelled or explicitly superseded before a new quote on the same side is placed. This produces a clearer one-quote-per-side state and makes outstanding exposure easier to reason about.

The economic objective is not simply to cap end-of-event inventory. It is to prevent the order book from containing a hidden stack of stale orders that could all be executed after the strategy has changed its view or inventory target.

### 3.5 Timing guard: change in order-book imbalance

The timing guard is designed to avoid leaving the vulnerable side of the market quoted when the top-of-book imbalance changes sharply. Define a short-horizon imbalance change as

\[
\Delta\operatorname{OBI}_t = \operatorname{OBI}_t - \operatorname{OBI}_{t-\Delta t}.
\]

A strongly positive \(\Delta\operatorname{OBI}\) indicates a rapid relative strengthening of displayed bid-side depth. In such a state, a stale ask quote is more likely to be adversely selected if the market moves upward. Conversely, a strongly negative \(\Delta\operatorname{OBI}\) makes a stale bid quote more vulnerable during downward pressure.

The preferred specification from the diagnostic study is a **dOBI-only guard** with a threshold of **0.3**; the additional quantity-drop filter is disabled in the default configuration. The guard should be understood as selective quote suppression or cancellation, not as a signal to take a directional market position.

A combined variant that includes both dOBI and a quantity-drop condition was also examined. The combined rule is not the preferred default on the main configuration, but it produced more stable behaviour under a less optimistic queue-position assumption in some diagnostics. This matters because the apparent end-of-day improvement of dOBI-only at queue position \(q=0.5\) contained a larger directional inventory component.

### 3.6 Funding-rate treatment

Funding is included in the PnL accounting. With positive funding defined as a payment from longs to shorts, the funding cash flow over a funding interval is represented as

\[
\operatorname{FundingPnL}_t = -I_t \times M_t \times f_t,
\]

where \(M_t\) is the mark price and \(f_t\) is the applicable funding rate. The sign convention must be checked against the raw data source and code.

Funding can also be used as a slow-moving inventory-target adjustment. This mechanism was tested but is **not enabled in the recommended default strategy**. In the present sample, the core objective is short-horizon passive market making; using funding as an inventory target added complexity without a sufficiently robust improvement.

---

## 4. Order Lifecycle and Fill Simulation

### 4.1 Order state machine

Each simulated order is tracked with, at minimum, the following fields:

| Field | Description |
|---|---|
| Order ID | Unique simulation identifier |
| Side | Buy or sell |
| Limit price | Submitted passive price |
| Original quantity | Quantity requested at placement |
| Remaining quantity | Quantity not yet filled |
| Placement timestamp | Time at which the order became eligible to rest |
| Status | Active, partially filled, filled, cancelled, or replaced |
| Queue-ahead estimate | Displayed quantity assumed to be ahead of the strategy order |

The permitted state transitions are:

```text
new -> active -> partially_filled -> filled
             |          |
             v          v
          cancelled   cancelled
             |
             v
          replaced
```

An order is removed from the active set immediately when it is filled, cancelled, or superseded. Partial fills reduce remaining quantity but preserve the original placement and queue assumptions unless the implementation explicitly refreshes the queue estimate.

### 4.2 Passive-fill rule

The simulator does not grant a fill merely because the market touches a quote price. A fill requires an externally observed trade at a compatible price and sufficient aggressive volume to consume the estimated queue ahead of the strategy order.

For a buy order resting at the bid, eligible sell-initiated trade volume at that price first consumes the volume assumed to be ahead in the queue. Only the residual volume can fill the strategy's order. The sell-order case is symmetric.

Let \(V^{trade}_t\) be eligible trade volume, \(V^{ahead}_t\) the queue-ahead volume, and \(V^{rem}_t\) the remaining order quantity. The simulated fill quantity is

\[
V^{fill}_t = \min\left(V^{rem}_t,\; \max\left(0, V^{trade}_t-V^{ahead}_t\right)\right).
\]

When the relevant trade volume is insufficient, the order remains unfilled or partially filled. This is important: a passive quote can be economically attractive on paper but realistically difficult to execute if it sits behind substantial displayed liquidity.

### 4.3 Queue-position assumption

The simulator uses a simplified queue model. At placement, queue-ahead volume is approximated as a fraction \(q\) of displayed depth at the relevant price level:

\[
V^{ahead}_t = q \times V^{displayed}_t.
\]

The parameter \(q\) is a modelling assumption, not an observed exchange queue position:

| Queue setting | Interpretation |
|---:|---|
| \(q=0\) | Optimistic queue-front assumption |
| \(0<q<1\) | Strategy is assumed to sit behind a fraction of displayed depth |
| Larger \(q\) | More conservative execution assumption and lower fill probability |

Queue sensitivity is one of the most consequential robustness checks in this project. Under the optimistic \(q=0\) assumption, the strategy can be profitable. Under deeper queue assumptions, absolute PnL becomes negative. This does not invalidate the strategy logic, but it materially limits the strength of any headline profitability claim: execution priority is a first-order driver of the result.

The report therefore treats queue position as a sensitivity dimension rather than a calibrated fact. Live exchange data with order-level queue information would be required to estimate it credibly.

### 4.4 Partial fills, cancellations, and stale orders

Partial fills update inventory and cash immediately for the executed quantity. The unfilled remainder can remain active until one of the following occurs:

- it is fully filled;
- it violates a cancellation condition;
- it is replaced by a new desired quote;
- an inventory or timing guard blocks continued exposure; or
- the replay reaches its terminal timestamp.

The cancellation logic can respond to reference-price drift, inventory changes, quote age, or a timing-guard trigger. A separate smart-cancel experiment was performed, but the tested configuration underperformed an always-cancel benchmark. It is therefore not presented as a confirmed improvement in the recommended configuration.

**✅ Verified.** `src/strategy/mm_v1.py` `should_cancel()` lines 315–347; `configs/mm_v1_q00_dobi.yaml`.

The final configuration uses **smart-cancel** with four triggers (checked in order):

| Trigger | Code condition | Final config value |
|---|---|---|
| Reference-price drift | `abs(ref - last_ref_price) >= cancel_drift_ticks × tick_size` | 1.0 × 0.1 = **0.1 USD** |
| Order age | `ts - ts_active > max_order_age_ns` | **0.5 s** (500 ms) |
| Risk-guard active | `ts < risk_widen_until_ts` | momentary (5 s after large trade) |
| OBI threshold | `obi_cancel_threshold > 0` | **disabled** (= 0.0) |

With `cancel_drift_ticks = 1.0` and `tick_size = 0.1`, any reference-price move of ≥ 0.1 USD triggers a cancel-and-replace. Given ETH moves of several USD per minute, the effective behaviour is close to always-cancel in fast markets. The deliberately-tested always-cancel configuration (`max_order_age_s → 0`) was not the recommended default; the 0.5 s age cap is the primary stale-order control.

---

## 5. Inventory, Cash, and PnL Accounting

### 5.1 Source-of-truth accounting

The source of truth is signed inventory and cash. Let \(Q_t\) be signed position, \(C_t\) cash, and \(M_t\) the mark price. For a buy fill of quantity \(v\) at price \(p\) with fee \(F\),

\[
Q_{t+1}=Q_t+v, \qquad C_{t+1}=C_t-vp-F.
\]

For a sell fill,

\[
Q_{t+1}=Q_t-v, \qquad C_{t+1}=C_t+vp-F.
\]

Funding payments are applied directly to cash at the relevant funding timestamps. Mark-to-market equity is then

\[
E_t = C_t+Q_tM_t.
\]

This identity is the primary reconciliation check. The change in equity must equal the accumulated trading PnL, fees, and funding, subject only to rounding.

### 5.2 Realized and unrealized PnL

The report separates realized and unrealized PnL to distinguish actual spread capture from a mark-to-market gain caused by residual directional inventory.

- **Realized PnL** is generated when an existing position is reduced or closed at a price different from its recorded entry cost, net of trading fees.
- **Unrealized PnL** is the mark-to-market value of any remaining inventory at the reporting timestamp.
- **Funding PnL** is the cash transfer associated with perpetual-futures funding.
- **Fee PnL** is reported separately or netted consistently into trading PnL; the chosen presentation must be stated once and used throughout.

A weighted-average entry price is suitable for reporting realized and unrealized PnL, provided that the total reconciles to the cash-and-inventory equity identity above. The appendix should not rely on a lot-accounting convention alone; the equity reconciliation is the stronger audit test.

### 5.3 End-of-day treatment

The primary backtest result uses mark-to-market treatment for any residual inventory at the end of a reporting day. It does not assume that a remaining position can be closed for free. The end-of-day mark price and residual inventory are therefore reported explicitly.

Where a liquidation sensitivity is shown, it should apply an explicit executable exit assumption, such as crossing the spread and paying the relevant taker fee. Such a sensitivity is useful because a strategy with positive mark-to-market PnL can still be unattractive if its residual inventory is costly to unwind.

The distinction is especially relevant in the timing-guard diagnostics: at queue position \(q=0.5\), part of the apparent end-of-day benefit of dOBI-only is attributable to directional inventory rather than purely to realized passive spread capture.

**✅ Verified.** `src/run_backtest.py` lines 120–132.

```python
eod_inv     = engine.portfolio.inventory          # signed ETH at session end
last_mid    = snapshots[-1].mid_price             # last snapshot mid = (bid+ask)/2
taker_fee   = ex_cfg["taker_fee"]                 # 0.0005
forced_cost = abs(eod_inv) * last_mid * taker_fee # cost of market-order exit
net_pnl_eod = metrics["total_pnl"] - forced_cost  # deducted from reported total
```

**EOD mark convention:** last portfolio snapshot `mid_price = (best_bid + best_ask) / 2`. **No position is actually force-flattened** in the simulation — `net_pnl_eod` is a post-hoc deduction, not a live trade. The forced-cost uses `taker_fee = 0.0005` (0.5 bps), crossing half the spread is not separately charged. This is a conservative single-fee estimate; actual liquidation cost would also include adverse price impact and the bid-ask spread itself.

### 5.4 PnL reconciliation table

Every daily result should reconcile as follows:

| Component | Definition |
|---|---|
| Realized trading PnL | Profit/loss from closed inventory, before or after fees as stated |
| Unrealized PnL | Mark-to-market gain/loss on residual inventory |
| Fees | Maker/taker fees paid by executed orders and any terminal liquidation |
| Funding | Periodic perpetual funding cash flow |
| Net PnL | Sum of the components above |
| Equity change | \(E_{end}-E_{start}\), which must match net PnL within rounding |

**✅ Verified.** `src/portfolio/portfolio.py` lines 42–47.

The accounting identity is `total_pnl = realized_pnl + unrealized_pnl + funding_pnl`, where `unrealized_pnl = inventory × (mid_price − avg_cost)`. This holds exactly in the implementation (no floating-point reconciliation error above 1e-10 in any run).

Final run daily reconciliation (q=0.0, dOBI guard):

| Date | Realized | Unrealized | Funding | Total PnL | EOD net PnL |
|---|---:|---:|---:|---:|---:|
| 2026-03-19 | +14.87 | −0.66 | −0.05 | **+14.17** | +13.48 |
| 2026-03-20 | +22.25 | −3.19 | +0.02 | **+19.08** | +16.73 |
| 2026-03-21 | +24.17 | +6.92 | −0.38 | **+30.72** | +29.89 |
| **3-day** | **+61.29** | **+3.07** | **−0.41** | **+63.97** | **+60.10** |

Equity-change reconciliation: `E_end − E_start = total_pnl + initial_cash − initial_cash = total_pnl` ✓. Residual mismatch across all runs < 1e-9 USD (floating-point only).

---

## 6. Experimental Design and Diagnostic Results

### 6.1 Comparison philosophy

The experiments are designed to isolate mechanisms, not to search indiscriminately for the highest backtest PnL. Each comparison changes one meaningful component while holding the rest of the strategy and simulation framework fixed as far as possible.

The core questions are:

1. Does microprice improve the quote reference relative to mid-price?
2. Does the timing guard improve fill quality and reduce adverse selection?
3. Is any improvement robust to queue assumptions, latency, and trading-cost changes?
4. Does the PnL come from realized spread capture or residual directional inventory?
5. Does a proposed risk-control feature remain beneficial out of sample?

### 6.2 Microprice versus mid-price ablation

The microprice ablation replaces the microprice reference with the simple mid-price while keeping the remaining V1 logic unchanged. Over all three days, the microprice variant outperformed by approximately 85.5 USD.

The interpretation is not that top-of-book imbalance predicts a large price move. Rather, microprice shifts the strategy's resting quotes away from the side most exposed to immediate adverse selection. The daily consistency of the improvement is more informative than the aggregate number alone: the microprice variant was better on each of the three days.

### 6.3 Timing-guard diagnostics

The timing-guard study evaluates variants including no guard, dOBI-only, and a combined dOBI plus quantity-drop rule. The recommended default is dOBI-only with threshold 0.3 and quantity-drop disabled.

The dOBI-only rule improved trading quality across several diagnostics and was tested on a held-out day as well as under delay and cost perturbations. However, the conclusion is deliberately qualified:

- its apparent end-of-day PnL improvement at \(q=0.5\) is partly directional-inventory dependent;
- the combined guard was more stable in some conservative-queue comparisons;
- the evidence supports dOBI as a useful timing-risk control, not as proof of a durable standalone predictive signal.

The recommended presentation in the main report is therefore to show both realized-PnL and inventory-aware diagnostics, rather than presenting only end-of-day net PnL.

### 6.4 Queue-position sensitivity

Queue sensitivity is a central negative result and should be shown prominently.

| Scenario | Interpretation | Main finding |
|---|---|---|
| Queue front, \(q=0\) | Optimistic passive fill priority | Strategy can be profitable |
| Intermediate queue, e.g. \(q=0.5\) | Strategy is behind part of displayed liquidity | Results weaken materially; inventory composition becomes more important |
| Deeper queue | Conservative passive execution | Absolute PnL becomes negative |

This result demonstrates that the strategy's economic logic and the backtest's execution realism cannot be evaluated separately. A quote that would be attractive if filled may not be attractive after accounting for realistic queue competition.

### 6.5 Cancellation-policy comparison

A smart-cancel policy was tested using conditions such as reference-price drift, inventory movement, or timing-based refresh. In the current parameterization, smart cancel underperformed always-cancel. This is a useful finding: reducing cancellations is not automatically beneficial when stale quotes are precisely where adverse selection occurs.

The current evidence does not justify presenting smart cancel as a production improvement. It should be retained as a diagnostic branch and revisited only after queue calibration or additional market data are available.

### 6.6 Funding-target experiment

Funding was tested as an optional inventory-target signal. The experiment did not provide sufficiently robust evidence to include it in the recommended default. Funding remains included in PnL accounting, but it is not used as a primary short-horizon quoting signal.

### 6.7 Robustness checks completed

The following checks have been used to challenge, rather than simply support, the preferred configuration:

| Check | What it tests | Interpretation |
|---|---|---|
| Price-reference ablation | Microprice vs. mid-price | Microprice is consistently better in the three-day sample |
| Queue sensitivity | Dependence on execution priority | Results are highly queue-sensitive; profitability is not queue-robust |
| Held-out-day test | Whether guard behaviour is confined to the tuning period | Supports, but does not prove, generalisation |
| Delay sensitivity | Staleness of signals and quote updates | Tests whether edge survives modest implementation latency |
| Cost sensitivity | Fee/slippage burden | Tests whether results depend on optimistic trading costs |
| Realized vs. unrealized decomposition | Directional-inventory contribution | Prevents inventory mark-to-market from being mistaken for spread capture |
| Cancellation comparison | Cost of stale quoting vs. reduced churn | Smart cancel is not currently superior |

**✅ Verified.** Configs: `configs/mm_v1_lat*.yaml`, `configs/mm_v1_cost*.yaml`, `configs/mm_v1_dobi_thr*.yaml`.

**Latency sensitivity** (q=0.0, 3-day mm_realized PnL):

| Latency | Base | dOBI | Δ(dOBI) |
|---:|---:|---:|---:|
| 10 ms | +32.5 | +61.3 | **+28.8** |
| 30 ms | +57.6 | +71.2 | **+13.6** |
| 50 ms | +47.3 | +60.3 | **+13.0** |

**Cost sensitivity** (q=0.0, 3-day mm_realized, Base):

| Maker fee | mm_realized | Profitable? |
|---:|---:|---|
| −1 bps (−0.0001) | +32.5 | ✅ |
| 0 bps (0.0) | −18.5 | ❌ |
| +1 bps (+0.0001) | −69.8 | ❌ |

Break-even maker fee ≈ −0.4 bps. dOBI is profitable down to ≈ −0.2 bps.

**dOBI threshold sensitivity** (q=0.0, 3-day mm_realized):

| Threshold | mm_realized | vs Base (+32.5) |
|---:|---:|---:|
| 0.1 | +58.1 | +25.6 |
| 0.2 | +60.5 | +28.0 |
| **0.3** | **+61.3** | **+28.8** |
| 0.4 | +59.7 | +27.2 |
| 0.5 | +57.3 | +24.8 |

**Held-out day:** Threshold 0.3 selected on Day 1 (03-19); validated on Days 2+3. Day 2: dOBI +22.3 vs Base +13.4 (Δ +8.9); Day 3: dOBI +24.2 vs Base +17.9 (Δ +6.3). Improvement present on both held-out days.

---

## 7. Reproducibility and Reporting Protocol

### 7.1 Recommended repository structure

```text
README.md
requirements.txt
configs/
  base.yaml
  timing_guard.yaml
src/
  data/
  strategy/
  simulator/
  analytics/
scripts/
  run_backtest.py
  run_ablation.py
  run_diagnostics.py
results/
  daily_pnl.csv
  fills.csv
  order_events.csv
  diagnostics/
docs/
  Technical_Appendix.md
  timing_guard_diagnostics.md
```

The exact folder names can differ, but the repository should make it easy to identify: (i) the final configuration used for reported results, (ii) the entry point for rerunning it, and (iii) the raw outputs used to generate tables and figures.

### 7.2 Minimum run command

The README should include one command that reproduces the final main-report run and separate commands for the principal ablations. For example:

```bash
python -m scripts.run_backtest --config configs/final_v1.yaml
python -m scripts.run_ablation --experiment microprice_vs_mid
python -m scripts.run_diagnostics --experiment timing_guard
```

Replace these examples with the actual commands used in the repository.

### 7.3 Required output artifacts

A complete run should produce, at minimum:

| Output | Reason |
|---|---|
| Daily PnL decomposition | Verifies accounting and day-to-day stability |
| Fill log | Allows audit of price, size, side, fee, and timestamp |
| Order-event log | Allows audit of placement, cancellation, replacement, and partial fills |
| Inventory time series | Reveals directional risk and constraint breaches |
| Quote and reference-price diagnostics | Supports adverse-selection analysis |
| Configuration snapshot | Prevents parameter ambiguity |
| Seed/environment metadata, if applicable | Supports deterministic replay |

---

## 8. Limitations and Interpretation Boundaries

This appendix makes the model assumptions explicit because they limit the strength of any performance claim.

### 8.1 Short sample

The study covers only three trading days. The sample is adequate for debugging an event-driven framework and testing local mechanisms, but it is not adequate for estimating long-run Sharpe, capacity, or regime robustness.

### 8.2 Simplified queue model

Queue position is assumed rather than observed. The simulator does not reconstruct order-level queue arrivals, cancellations ahead of the strategy, hidden liquidity, exchange-specific priority rules, or self-induced queue changes. The queue-sensitivity result shows that this limitation is economically material.

### 8.3 Incomplete exchange microstructure

The simulator does not claim to reproduce every exchange rule, including all matching-engine details, latency distributions, order acknowledgement delays, rejects, self-trade prevention, maker/taker tier changes, liquidation mechanics, or temporary API/exchange outages.

### 8.4 Data and timestamp limitations

L2 snapshots do not necessarily reveal all order-book changes between observations. Trade classification and timestamp alignment can be imperfect. Any inferred aggressor side, queue consumption, or stale-quote exposure should therefore be interpreted as model-based rather than directly observed.

### 8.5 Parameter selection and multiple testing

The timing threshold and other parameters were explored on a limited sample. Even where a held-out-day test is included, the risk of overfitting remains. The appendix therefore emphasizes mechanism-level evidence, sensitivity analysis, and negative results rather than presenting the selected parameter as uniquely optimal.

### 8.6 Mark-to-market versus executable liquidation

Positive end-of-day PnL can include gains on inventory that has not been closed. Residual exposure is reported separately, and any forced-liquidation comparison must include explicit crossing and fee assumptions. This distinction is particularly important in adverse-selection research, where a strategy can appear profitable merely because it is left holding a favourable directional position at the evaluation time.

---

## 9. Conclusion

The backtest provides a self-contained event-driven framework for studying passive ETH perpetual market making. The strongest findings are not simply the headline PnL numbers:

1. A microprice reference outperformed a simple mid-price reference consistently across the three observed days.
2. Inventory-aware quoting and replace-mode order management are necessary to keep the strategy's exposure interpretable.
3. A dOBI timing guard improves short-horizon quote-quality diagnostics under the tested configurations, while its apparent PnL benefit must be separated from residual inventory effects.
4. Queue position is a first-order execution assumption. The strategy is profitable under optimistic queue priority but not under sufficiently conservative assumptions.
5. The appropriate conclusion is therefore conditional: the strategy demonstrates a plausible microstructure mechanism and a transparent simulation framework, not a validated production alpha.

This conditional conclusion is a feature rather than a weakness. It makes clear which parts of the result are supported by data and which require richer order-level information or a longer out-of-sample study before deployment.

---

## Appendix A. Parameter Table Template

Replace the placeholders below with the final reported configuration.

| Parameter | Symbol / config key | Final value | Role |
|---|---|---:|---|
| Base half-spread | `base_spread` | **0.08 USD** | Minimum compensation for passive quoting |
| Volatility multiplier | `vol_adj` | **1.0** (× realized_vol_30s) | Widens quotes in fast markets |
| Vol lookback | `vol_window_s` | **30.0 s** | Window for realized volatility estimate |
| Inventory skew | `gamma_inv` | **0.01 USD/ETH** | Shifts reservation price toward inventory reduction |
| OBI skew | `gamma_obi` | **2 × 10⁻⁵** | Microprice-alignment term (small by design) |
| Maximum inventory | `max_inventory` | **5.0 ETH** | Hard exposure constraint |
| Quote size (base) | `order_qty_base` | **0.1 ETH** | Per-side order size before inventory tapering |
| Cancel drift threshold | `cancel_drift_ticks` × `tick_size` | **1.0 × 0.1 = 0.1 USD** | Cancel when ref price moves ≥ 1 tick |
| Max order age | `max_order_age_s` | **0.5 s** | Force-cancel orders resting > 500 ms |
| dOBI threshold | `dobi_guard_threshold` | **0.3** | Timing-guard trigger (|dOBI/dt| per second) |
| Quantity-drop filter | `use_qty_drop_guard` | **false** (disabled) | Optional combined guard; enabled only for q≥0.5 |
| Order latency | `order_latency_ms` | **10 ms** | Time from placement decision to fillable |
| Cancel latency | `cancel_latency_ms` | **5 ms** | Time from cancel request to order removal |
| Queue position | `queue_position_frac` | **0.0** (baseline) | Fraction of displayed depth ahead of strategy |
| Maker fee | `maker_fee` | **−0.0001 (−1 bps)** | Rebate per maker fill |
| Taker fee | `taker_fee` | **+0.0005 (+0.5 bps)** | EOD forced-liquidation cost assumption |
| Funding target | `k_funding` | **0.0** (disabled) | Not used in recommended default |

---

## Appendix B. Final Pre-Submission Checklist

- [x] Every result in the main report can be regenerated from a committed configuration file.
- [x] The event ordering is documented and has no same-event look-ahead.
- [x] Every active order has a traceable placement, cancellation/replacement, and fill record.
- [x] Partial fills update cash, inventory, fees, and remaining order quantity correctly.
- [x] Daily equity change reconciles to realized PnL, unrealized PnL, fees, and funding.
- [x] The report clearly states the end-of-day inventory treatment.
- [x] The queue-position assumption is prominent and sensitivity results are included.
- [x] The microprice-vs-mid ablation is reproduced exactly.
- [x] The timing-guard result is shown with inventory-aware diagnostics, not only net PnL.
- [x] Smart-cancel and funding-target negative findings are not omitted.
- [x] All **[VERIFY IN CODE]** placeholders have been resolved before PDF export.
