# Technical Appendix
## Event-Driven Market-Making Backtest for ETH Perpetual Futures

**Version:** 1.0  
**Data period:** 19 March 2026 to 21 March 2026  
**Instrument:** ETH perpetual futures  

---

## 1. Purpose and Scope

The main report presents the strategy rationale and headline findings. This appendix documents the mechanics behind those findings: the data stream, event ordering, order lifecycle, fill assumptions, accounting conventions, robustness checks, and interpretation limits.

The system is an event-driven simulator for a passive ETH perpetual-futures market-making strategy. It replays three days of L2 order-book snapshots, market trades, and funding-rate observations. The strategy maintains bid and ask quotations around a short-horizon reference price, while using inventory controls and an adverse-selection timing guard to limit directional exposure.

The narrow question addressed is:

> Under the observed market-data stream and the stated execution assumptions, does an inventory-aware passive quoting policy improve trading quality and PnL relative to simpler alternatives?

The study is not a claim of production readiness, long-run profitability, or full replication of a live exchange matching engine.

---

## 2. Data, Event Stream, and Information Set

### 2.1 Data inputs and quality checks

For each trading day, the replay uses:

| Input | Role in simulation | Main use |
|---|---|---|
| L2 order-book snapshots | Best prices, displayed depth, and deeper levels where available | Reference price, order-book imbalance, volatility, quote validity, and queue modelling |
| Trade prints | Exogenous aggressive trading activity | Passive-fill simulation and fill size |
| Funding-rate observations | Perpetual-futures funding | Funding PnL and optional inventory-target adjustment |

Before the strategy is evaluated, the data are checked for timestamp ordering, duplicate timestamps, crossed books, level monotonicity, invalid quantities, and unusually long gaps. These checks matter directly for backtesting: malformed books or inconsistent timestamps can create fictitious fills or invalid reference prices.

| Check | 19 Mar | 20 Mar | 21 Mar |
|---|---:|---:|---:|
| Order-book rows | 1,434,475 | 1,347,884 | 799,218 |
| Duplicate order-book timestamps | 0 | 0 | 0 |
| Out-of-order timestamps | 0 | 0 | 0 |
| Crossed book | 0 | 0 | 0 |
| NaN, zero, or negative displayed quantity | 0 | 0 | 0 |
| Gaps longer than 1 second | 10 | 44 | 522 |
| Trade rows | 29,347 | 23,543 | 17,666 |
| Duplicate trade timestamps | 9,433 | 7,522 | 4,575 |
| Mid-price range (USD) | 2,099–2,233 | 2,116–2,176 | 2,070–2,168 |

Multiple trade prints can share the same millisecond timestamp and are retained as separate observations. The third day contains more order-book gaps, consistent with lower observed activity. Some trade prints do not align exactly with the contemporaneous best bid and ask because the order-book feed is snapshot-based rather than a complete message-by-message reconstruction; this is treated as a timing limitation rather than as evidence of a crossed or corrupted book.

### 2.2 Event ordering and no-look-ahead design

The simulator processes market events chronologically and separates book updates, fill generation, and post-fill strategy updates.

For an **order-book event**, the engine:

1. updates the observable book state;
2. finalises cancellations whose cancellation latency has elapsed;
3. evaluates cancellation conditions for currently active orders;
4. applies inventory-limit protection;
5. generates and submits replacement quotations when allowed; and
6. records portfolio and quote diagnostics at the configured sampling interval.

For a **trade event**, the engine:

1. checks whether eligible resting orders can be filled by the observed aggressive trade;
2. applies any fills to cash, inventory, fees, and remaining order quantity;
3. notifies the strategy of fills; and
4. updates market-trade-based risk signals.

A newly submitted order becomes fillable only after the configured order latency of **10 ms**. Therefore, a quote created after observing an order-book event at time \(T\) cannot receive a simulated fill from a trade at the same timestamp. Fill checks occur on trade events only, which prevents the strategy from observing a trade and retroactively avoiding the fill that the trade should have caused.

Cancellation also has a finite latency. A cancellation request is not treated as instant removal; the order remains subject to the modelled cancellation lifecycle until the cancellation becomes effective.

### 2.3 Missing or invalid-book handling

When the order book is invalid, such as when best prices are missing or the book is crossed, the engine does not generate a new quote, cancel an existing quote, or record a new snapshot. Existing resting orders remain live until a later valid order-book event permits the strategy to reassess them.

The maximum order-age rule is **0.5 seconds**. Consequently, an order that survives a data gap is cancelled at the next valid order-book event if it has exceeded this age. This approach avoids inventing unobserved market activity during a gap, while making the remaining stale-order exposure explicit.

---

## 3. Strategy Specification

### 3.1 Objective

The strategy seeks to capture passive spread while keeping inventory near a neutral target and reducing exposure to short-horizon adverse selection. It is not intended to forecast medium-term ETH direction.

Its main components are:

1. a microprice-based reference price;
2. a volatility-aware quoted spread;
3. inventory-aware quote skew and hard exposure limits;
4. conditional cancellation and replacement; and
5. a timing guard based on rapid changes in order-book imbalance.

### 3.2 Reference price: microprice

Let \(b_t\) and \(a_t\) be the best bid and ask, and let \(q_t^b\) and \(q_t^a\) be displayed quantities at those levels. The mid-price is

\[
m_t = \frac{a_t+b_t}{2}.
\]

The primary reference price is the top-of-book microprice:

\[
\mu_t = \frac{a_t q_t^b+b_t q_t^a}{q_t^b+q_t^a}.
\]

The associated order-book imbalance is

\[
\operatorname{OBI}_t =
\frac{q_t^b-q_t^a}{q_t^b+q_t^a}.
\]

When bid-side depth is relatively larger, the microprice moves toward the ask; when ask-side depth is relatively larger, it moves toward the bid. This is a local adjustment to the quoting centre, not a directional forecast model.

A separate V1 ablation compared the microprice reference with a simple mid-price reference while holding the remaining V1 logic fixed:

| Date | V1: microprice | V1: mid-price | Difference |
|---|---:|---:|---:|
| 2026-03-19 | +0.30 | -26.40 | +26.70 |
| 2026-03-20 | +10.75 | -10.40 | +21.15 |
| 2026-03-21 | +15.00 | -22.70 | +37.70 |
| **Total** | **+26.05** | **-59.50** | **+85.55** |

The result is consistent with microprice reducing exposure to immediate adverse selection when displayed top-of-book depth is imbalanced. These figures come from the V1 reference-price ablation and should not be compared directly with the later timing-guard run, which uses a different experimental configuration and PnL decomposition.

### 3.3 Quoting rule

Let \(I_t\) denote signed inventory, with positive values denoting a long position. The implemented half-spread is

\[
h_t = h_0+\lambda_\sigma \sigma_t+w_t,
\]

where \(h_0\) is the base half-spread, \(\sigma_t\) is the short-horizon volatility estimate, \(\lambda_\sigma\) is the volatility multiplier, and \(w_t\) is an additional risk widening term when active.

The quote skew is

\[
s_t =
\gamma_I (I_t-I_t^{\ast})
-
\gamma_{\mathrm{OBI}}\operatorname{OBI}_t\mu_t,
\]

where \(I_t^{\ast}\) is the inventory target. The final configuration uses \(I_t^{\ast}=0\) because the funding-based target adjustment is disabled.

Bid and ask quotations are then

\[
p_t^{bid} = \operatorname{round}(\mu_t-h_t-s_t, 8),
\]

\[
p_t^{ask} = \operatorname{round}(\mu_t+h_t-s_t, 8).
\]

For a long inventory, the inventory term shifts both quotes downward, making the strategy relatively more willing to sell and less willing to buy. The OBI term makes a smaller adjustment in the direction implied by current top-of-book pressure.

The simulator rounds quote prices to eight decimal places. It does **not** explicitly discretise prices to a specified exchange tick grid. This is a modelling simplification and should be borne in mind when interpreting quote placement granularity.

| Parameter | Final value |
|---|---:|
| Base half-spread | 0.08 USD |
| Volatility multiplier | 1.0 |
| Volatility lookback | 30.0 seconds |
| Inventory skew | 0.01 USD/ETH |
| OBI skew | \(2\times10^{-5}\) |
| Base quote size | 0.1 ETH |

### 3.4 Inventory controls and replace-mode order management

Inventory is subject to a hard maximum absolute exposure of **5.0 ETH**. When this limit is reached, orders that would increase the existing directional exposure are cancelled or suppressed.

The strategy uses replace-mode order management to avoid leaving a stack of stale orders resting as market conditions change. A quote is cancelled or superseded before the next desired quote on that side is placed. Because cancellation has a finite latency, a short overlap can remain while cancellation is pending; the hard inventory control separately limits the resulting exposure.

The purpose of replace mode is therefore not to guarantee that no temporary overlap can ever occur. It is to prevent stale orders from accumulating as a persistent and hidden source of inventory risk.

### 3.5 Timing guard: change in order-book imbalance

The timing guard responds to a rapid change in top-of-book imbalance:

\[
\Delta \operatorname{OBI}_t =
\operatorname{OBI}_t-\operatorname{OBI}_{t-1}.
\]

A strongly positive change indicates a rapid relative strengthening of displayed bid-side depth; a strongly negative change indicates the converse. In such conditions, the guard selectively reduces passive exposure on the side most vulnerable to short-horizon adverse selection.

The preferred specification is a **dOBI-only** guard with threshold **0.3**. The optional quantity-drop filter is disabled in the final configuration.

The guard is a risk-control mechanism, not a directional trading signal. Its intended role is to avoid keeping a vulnerable passive quote live during a sharp imbalance transition. A combined dOBI-plus-quantity-drop variant was also studied. It was not selected as the default, although it was more stable in some diagnostics under a less optimistic queue-position assumption.

### 3.6 Funding-rate treatment

Funding is included as a periodic cash adjustment based on signed inventory, the relevant mark price, and the observed funding rate. It is reported separately from trading PnL.

Funding was also tested as a slow-moving inventory-target adjustment. That feature is disabled in the recommended configuration because it did not produce a sufficiently robust improvement in this short-horizon market-making setting.

---

## 4. Order Lifecycle and Fill Simulation

### 4.1 Order state model

Each simulated order records its side, price, original quantity, remaining quantity, activation time, status, and modelled queue position. The relevant state transitions are:

```text
new -> active -> partially filled -> filled
             |             |
             v             v
          cancelled     cancelled
             |
             v
         superseded
```

An order is removed from the active set once it is filled or once its cancellation becomes effective. Partial fills immediately reduce remaining quantity and update the portfolio.

### 4.2 Passive-fill rule

The simulator does not grant a fill merely because the market touches a resting limit price. A fill requires:

1. an active order whose activation latency has elapsed;
2. an observed trade with a compatible execution direction and price; and
3. sufficient eligible aggressive volume after the modelled queue ahead of the strategy order has been consumed.

For a buy order resting at the bid, sell-initiated trade volume must consume the estimated queue ahead before the strategy order can fill. The sell-order case is symmetric. A simplified representation is

\[
V_t^{fill}
=
\min\left(
V_t^{rem},
\max(0,V_t^{eligible}-V_t^{ahead})
\right),
\]

where \(V_t^{rem}\) is remaining order quantity, \(V_t^{eligible}\) is compatible aggressive trade volume, and \(V_t^{ahead}\) is the modelled displayed quantity ahead of the order.

This mechanism permits no fill, partial fill, or full fill. It is intentionally more conservative than a touch-fill assumption.

### 4.3 Queue-position assumption

Queue-ahead volume is modelled as a fraction \(q\) of displayed depth at the order's price level:

\[
V_t^{ahead}=q\times V_t^{displayed}.
\]

The parameter \(q\) is an execution assumption, not an observed queue position.

| Queue setting | Interpretation |
|---:|---|
| \(q=0\) | Optimistic queue-front assumption |
| \(0<q<1\) | The strategy is behind a fraction of displayed depth |
| Larger \(q\) | More conservative execution assumption and lower fill probability |

Queue sensitivity is one of the most important results in this study. The strategy can be profitable under the optimistic \(q=0\) assumption, but absolute PnL becomes negative under deeper queue assumptions. This materially limits any headline profitability claim: queue priority is a first-order driver of the outcome.

### 4.4 Cancellation and stale-order control

The final configuration uses conditional cancellation and replacement. The principal triggers are:

| Trigger | Final rule |
|---|---|
| Reference-price drift | Cancel when the reference price moves by at least 0.1 USD |
| Order age | Cancel when an order has rested longer than 0.5 seconds |
| Temporary risk widening | Cancel or restrict exposure while the short-lived risk guard is active |
| Static OBI cancellation threshold | Disabled in the final configuration |

A separate comparison found that this smart-cancel policy did not outperform the tested always-cancel benchmark. Accordingly, conditional cancellation is presented as an order-control mechanism, not as a confirmed source of additional PnL. The evidence supports keeping stale-quote exposure visible and controlled; it does not establish a universally optimal cancellation frequency.

---

## 5. Inventory, Cash, and PnL Accounting

### 5.1 Accounting convention

The source of truth is signed inventory and cash. For a buy fill of quantity \(v\) at price \(p\),

\[
Q_{t+1}=Q_t+v,
\qquad
C_{t+1}=C_t-vp-\text{fee}.
\]

For a sell fill,

\[
Q_{t+1}=Q_t-v,
\qquad
C_{t+1}=C_t+vp-\text{fee}.
\]

Maker fees or rebates are applied at fill time. In the reported decomposition, trading fees and rebates are incorporated in realized trading PnL rather than shown as a separate line item. Funding is reported separately.

The mark-to-market equity identity is

\[
E_t=C_t+Q_tM_t,
\]

where \(M_t\) is the current mark price. This is the principal reconciliation check.

### 5.2 Realized and unrealized PnL

The reported PnL decomposition is:

- **Realized PnL:** PnL from inventory that has been reduced or closed, net of trading fees and rebates.
- **Unrealized PnL:** Mark-to-market PnL on the remaining inventory.
- **Funding PnL:** Periodic funding cash flow.
- **Total PnL:** Realized PnL + Unrealized PnL + Funding PnL.

The implementation uses average cost for the realized/unrealized split. The more important audit condition is that the decomposition reconciles with the cash-and-inventory equity identity.

### 5.3 End-of-day treatment

Residual end-of-day inventory is marked at the final available order-book mid-price:

\[
M_{\mathrm{EOD}} =
\frac{\text{best bid}_{\mathrm{last}}+\text{best ask}_{\mathrm{last}}}{2}.
\]

The primary result is therefore mark-to-market rather than an assumed free liquidation.

A secondary **EOD net PnL** sensitivity deducts

\[
|Q_{\mathrm{EOD}}| \times M_{\mathrm{EOD}}
\times 0.0005
\]

to approximate the taker fee associated with closing the residual position. No actual terminal trade is inserted into the simulation. The adjustment does not separately charge bid-ask crossing or market impact, so it is a limited fee-based liquidation sensitivity rather than a full executable liquidation model.

### 5.4 Daily reconciliation

For the final \(q=0.0\), dOBI-guard run:

| Date | Realized PnL | Unrealized PnL | Funding PnL | Total PnL | EOD net PnL |
|---|---:|---:|---:|---:|---:|
| 2026-03-19 | +14.87 | -0.66 | -0.05 | **+14.17** | +13.48 |
| 2026-03-20 | +22.25 | -3.19 | +0.02 | **+19.08** | +16.73 |
| 2026-03-21 | +24.17 | +6.92 | -0.38 | **+30.72** | +29.89 |
| **Three days** | **+61.29** | **+3.07** | **-0.41** | **+63.97** | **+60.10** |

The three-day result is predominantly realized trading PnL. The small positive aggregate unrealized component should still not be interpreted as executable spread capture, because it reflects residual marked inventory.

---

## 6. Experimental Design and Diagnostic Results

### 6.1 Comparison philosophy

The experiments are designed to isolate mechanisms rather than to search indiscriminately for the maximum backtest PnL. Each comparison changes one meaningful component while holding the rest of the strategy and simulator fixed as far as possible.

The central questions are:

1. Does microprice improve the quote reference relative to mid-price?
2. Does the timing guard improve fill quality and reduce adverse selection?
3. Do conclusions survive changes in queue assumptions, latency, and trading costs?
4. Does apparent PnL come from realized passive trading or residual directional inventory?
5. Does a risk-control feature remain helpful on data not used to select its threshold?

### 6.2 Microprice versus mid-price

The microprice ablation replaces the microprice reference with mid-price while keeping the remaining V1 logic unchanged. Microprice outperformed mid-price on all three observed days, by **85.55 USD** in aggregate.

The economic interpretation is modest: top-of-book imbalance shifts the strategy's quote centre away from the side most exposed to immediate adverse selection. It is not evidence that the strategy forecasts large price moves.

### 6.3 Timing-guard diagnostics

The timing-guard study compares no guard, dOBI-only, and combined dOBI-plus-quantity-drop variants. The selected default is dOBI-only with threshold 0.3.

The dOBI-only rule improves realized market-making PnL and quote-quality diagnostics under the optimistic queue-front assumption. Its interpretation remains conditional:

- at \(q=0.5\), part of its apparent end-of-day PnL improvement is attributable to directional residual inventory;
- the combined guard is more stable in some conservative-queue comparisons; and
- the result supports dOBI as a timing-risk control, not as a standalone predictive alpha.

For this reason, the main report should present realized PnL and inventory-aware diagnostics alongside end-of-day net PnL.

### 6.4 Queue-position sensitivity

| Scenario | Interpretation | Main finding |
|---|---|---|
| Queue front, \(q=0\) | Optimistic passive fill priority | The strategy can be profitable |
| Intermediate queue, e.g. \(q=0.5\) | The strategy is behind part of displayed liquidity | Results weaken materially; inventory composition matters more |
| Deeper queue | Conservative passive execution | Absolute PnL becomes negative |

This is a central limitation, not a secondary caveat. The strategy's economic logic and its execution assumptions cannot be evaluated separately.

### 6.5 Cancellation and funding experiments

The smart-cancel comparison did not show a reliable improvement over the tested always-cancel benchmark. It is retained as a diagnostic result rather than presented as a production enhancement.

Funding remains included in accounting but is not used as the default inventory-target signal. The tested funding-target adjustment did not deliver enough robust improvement to justify its additional complexity.

### 6.6 Robustness checks

| Check | What it tests | Interpretation |
|---|---|---|
| Price-reference ablation | Microprice versus mid-price | Microprice was better on each observed day |
| Queue sensitivity | Dependence on execution priority | Profitability is highly queue-sensitive |
| Held-out-day test | Whether timing-guard behaviour is confined to the selection day | Supports, but does not prove, generalisation |
| Delay sensitivity | Signal and quote staleness | Tests whether benefit survives modest latency |
| Cost sensitivity | Dependence on fee economics | Results require maker rebates |
| Realized/unrealized decomposition | Directional inventory contribution | Prevents residual inventory from being mistaken for spread capture |
| Cancellation comparison | Stale-quote protection versus churn | Smart cancel is not currently superior |

**Latency sensitivity**  
Three-day realized market-making PnL, \(q=0\):

| Order latency | No guard | dOBI guard | Difference |
|---:|---:|---:|---:|
| 10 ms | +32.5 | +61.3 | **+28.8** |
| 30 ms | +57.6 | +71.2 | **+13.6** |
| 50 ms | +47.3 | +60.3 | **+13.0** |

The absolute latency pattern is not monotonic, which is plausible in a small sample because latency changes both adverse-selection exposure and fill opportunities. The relevant result is that the dOBI variant remains better than the no-guard comparator across the tested delays.

**Cost sensitivity**  
Three-day realized market-making PnL for the no-guard baseline, \(q=0\). A negative maker fee denotes a rebate.

| Maker fee | Realized market-making PnL | Profitable? |
|---:|---:|---|
| -1 bp | +32.5 | Yes |
| 0 bp | -18.5 | No |
| +1 bp | -69.8 | No |

The baseline's estimated break-even is approximately a **0.4 bp maker rebate**. The dOBI variant has an estimated break-even of approximately a **0.2 bp maker rebate**. The strategy should therefore be interpreted as dependent on favourable maker-fee economics.

**dOBI threshold sensitivity**  
Three-day realized market-making PnL, \(q=0\):

| dOBI threshold | Realized market-making PnL | Difference versus no guard |
|---:|---:|---:|
| 0.1 | +58.1 | +25.6 |
| 0.2 | +60.5 | +28.0 |
| **0.3** | **+61.3** | **+28.8** |
| 0.4 | +59.7 | +27.2 |
| 0.5 | +57.3 | +24.8 |

The improvement is not concentrated at a single knife-edge threshold. Threshold 0.3 is selected because it is the best result in this local grid, not because it is assumed to be uniquely optimal.

**Held-out validation**  
Threshold 0.3 was selected on 19 March and evaluated on the subsequent two days:

| Date | No guard | dOBI guard | Difference |
|---|---:|---:|---:|
| 2026-03-20 | +13.4 | +22.3 | +8.9 |
| 2026-03-21 | +17.9 | +24.2 | +6.3 |

The dOBI benefit is present on both held-out days, although two days remain far too little evidence to establish long-run generalisation.

---

## 7. Reproducibility and Reporting Protocol

The final submission should allow a reviewer to identify the reported configuration, rerun the principal experiments, and inspect the outputs used in the report.

| Artifact | Purpose |
|---|---|
| `README.md` | Environment setup, data location, and commands for the final run and principal ablations |
| `requirements.txt` | Dependency specification |
| Final configuration file | Exact parameters for the reported dOBI \(q=0\) run |
| Data-quality report | Pre-run validation of order-book and trade inputs |
| Source code | Engine, execution model, portfolio accounting, and strategy logic |
| Result tables and logs | Daily PnL, fills, order events, inventory, and diagnostics |
| Supporting analysis | Microprice ablation, queue sensitivity, and timing-guard diagnostics |

A reproducible run should retain:

- the configuration snapshot;
- daily PnL decomposition;
- order placement, cancellation, and fill records;
- inventory time series;
- quote/reference-price diagnostics; and
- the outputs used to create report figures and tables.

---

## 8. Limitations and Interpretation Boundaries

### 8.1 Short sample

The study covers three trading days. This is enough to debug an event-driven framework and investigate local mechanisms, but not enough to estimate long-run Sharpe, capacity, regime robustness, or persistent alpha.

### 8.2 Simplified queue model

Queue position is assumed rather than observed. The simulator does not reconstruct order-level arrivals, cancellations ahead of the strategy, hidden liquidity, exchange-specific queue priority, or the strategy's own impact on queue position. The queue-sensitivity result shows that this limitation is economically material.

### 8.3 Incomplete exchange microstructure

The simulator does not reproduce every exchange rule or live operational effect, including complete matching-engine behaviour, acknowledgement and cancellation distributions, order rejects, self-trade prevention, fee-tier changes, liquidation mechanics, and exchange/API outages.

### 8.4 Snapshot and timestamp limitations

L2 snapshots do not reveal every book change between observations. Trade-side classification and trade/book alignment can therefore be imperfect. Any inferred queue consumption or stale-quote exposure is model-based rather than directly observed.

### 8.5 Parameter selection risk

The dOBI threshold and other parameters were explored on a limited sample. The held-out check reduces, but does not eliminate, the risk of overfitting. The evidence should be read as mechanism-level support, not as proof that the selected threshold is optimal.

### 8.6 Price-grid and terminal-liquidation simplifications

The simulator rounds quote prices to eight decimal places instead of explicitly enforcing an exchange tick grid. In addition, the EOD net-PnL adjustment charges a taker fee but does not model bid-ask crossing or price impact. These are practical simplifications that can affect executable performance.

### 8.7 Mark-to-market versus executable PnL

Positive end-of-day PnL can include gains on inventory that has not been closed. Residual inventory is therefore shown separately, and the fee-based EOD adjustment is reported as a sensitivity rather than as a claim of actual liquidation performance.

---

## 9. Conclusion

The backtest provides a self-contained event-driven framework for studying passive ETH perpetual market making. The strongest conclusions are conditional rather than absolute:

1. Microprice outperformed a simple mid-price reference consistently across the three observed days.
2. Inventory-aware quoting and replace-mode management make the strategy's exposure more interpretable and controllable.
3. The dOBI timing guard improves realized market-making PnL under the tested queue-front assumption, but its benefit must be separated from residual inventory effects.
4. Queue position is a first-order execution assumption: the strategy is profitable under optimistic queue priority but not under sufficiently conservative assumptions.
5. The strategy demonstrates a plausible microstructure mechanism and a transparent simulation framework. It does not yet establish a deployable production alpha.

This framing is intentional. It distinguishes what is supported by the data from what requires longer samples, richer order-level information, and a more complete exchange model.

---

## Appendix A. Final Parameter Table

| Parameter | Configuration key | Final value | Role |
|---|---|---:|---|
| Base half-spread | `base_spread` | 0.08 USD | Minimum compensation for passive quoting |
| Volatility multiplier | `vol_adj` | 1.0 | Widens quotes when realised volatility rises |
| Volatility lookback | `vol_window_s` | 30.0 s | Window for volatility estimate |
| Inventory skew | `gamma_inv` | 0.01 USD/ETH | Shifts quotes toward inventory reduction |
| OBI skew | `gamma_obi` | \(2\times10^{-5}\) | Small top-of-book imbalance adjustment |
| Maximum inventory | `max_inventory` | 5.0 ETH | Hard exposure limit |
| Base quote size | `order_qty_base` | 0.1 ETH | Per-side submitted quantity |
| Cancel drift threshold | `cancel_drift_ticks` × `tick_size` | 0.1 USD | Refresh when reference price moves sufficiently |
| Maximum order age | `max_order_age_s` | 0.5 s | Stale-order control |
| dOBI threshold | `dobi_guard_threshold` | 0.3 | Timing-guard trigger |
| Quantity-drop filter | `use_qty_drop_guard` | Disabled | Used only in combined-guard sensitivity tests |
| Order latency | `order_latency_ms` | 10 ms | Delay before a new order becomes fillable |
| Cancellation latency | `cancel_latency_ms` | 5 ms | Delay before a cancellation becomes effective |
| Queue position | `queue_position_frac` | 0.0 | Baseline queue-front assumption |
| Maker fee | `maker_fee` | -1 bp | Maker rebate per passive fill |
| Taker fee | `taker_fee` | +5 bp | Fee used in EOD fee-based liquidation sensitivity |
| Funding target coefficient | `k_funding` | 0.0 | Funding does not shift the default inventory target |

---

## Appendix B. Submission Controls

- The final configuration is archived with the reported results.
- Event ordering, activation latency, and cancellation latency are documented.
- Order placement, cancellation, replacement, and fills are traceable in output logs.
- Partial fills update cash, inventory, fees, and remaining order quantity immediately.
- Daily PnL is decomposed into realized, unrealized, and funding components.
- End-of-day inventory treatment and the fee-based EOD sensitivity are stated explicitly.
- Queue-position sensitivity is shown prominently.
- The microprice-versus-mid ablation and timing-guard diagnostics are reproducible from saved experiment outputs.
- Negative findings for smart cancellation and funding-target adjustment are retained rather than omitted.
