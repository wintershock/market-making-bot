"""Generate 4 key figures for the report."""
import json, pathlib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np

OUTPUT_DIR = pathlib.Path("outputs")
FIG_DIR = pathlib.Path("outputs/figures")
FIG_DIR.mkdir(exist_ok=True)

DAYS = ["2026-03-19", "2026-03-20", "2026-03-21"]
DAY_LABELS = ["Day 1\n(03-19)", "Day 2\n(03-20)", "Day 3\n(03-21)"]

plt.rcParams.update({
    "font.size": 12,
    "axes.titlesize": 14,
    "axes.labelsize": 12,
    "figure.dpi": 150,
    "savefig.dpi": 150,
    "savefig.bbox": "tight",
})

# ── helpers ──────────────────────────────────────────────────────────────

def load_metrics(subdir):
    p = OUTPUT_DIR / subdir
    rows = []
    for d in DAYS:
        f = p / f"metrics_{d}.json"
        if f.exists():
            rows.append(json.loads(f.read_text()))
        else:
            rows.append({})
    return rows

# ── Figure 1: Baseline vs V1 — PnL decomposition + inventory ─────────────

def fig1_baseline_vs_v1():
    baseline = load_metrics("order_and_fill_logs")
    v1 = load_metrics("q00_base")

    fig, axes = plt.subplots(1, 2, figsize=(14, 5.5))

    # Left: PnL decomposition (stacked bar)
    ax = axes[0]
    x = np.arange(3)
    width = 0.35

    # Baseline stacks
    bl_real = [m.get("realized_pnl", 0) for m in baseline]
    bl_unreal = [m.get("unrealized_pnl", 0) for m in baseline]
    bl_fund = [m.get("funding_pnl", 0) for m in baseline]

    # V1 stacks
    v1_real = [m.get("realized_pnl", 0) for m in v1]
    v1_unreal = [m.get("unrealized_pnl", 0) for m in v1]
    v1_fund = [m.get("funding_pnl", 0) for m in v1]

    # For baseline, unrealized is huge — scale note
    ax.bar(x - width/2, bl_real, width, label="Realized", color="#2196F3", edgecolor="white")
    ax.bar(x - width/2, bl_unreal, width, bottom=bl_real, label="Unrealized", color="#FF9800", edgecolor="white")
    ax.bar(x - width/2, bl_fund, width, bottom=[r+u for r,u in zip(bl_real, bl_unreal)],
           label="Funding", color="#9E9E9E", edgecolor="white")

    ax.bar(x + width/2, v1_real, width, label="Realized (V1)", color="#1565C0", edgecolor="white")
    ax.bar(x + width/2, v1_unreal, width, bottom=v1_real, label="Unrealized (V1)", color="#E65100", edgecolor="white")
    ax.bar(x + width/2, v1_fund, width, bottom=[r+u for r,u in zip(v1_real, v1_unreal)],
           label="Funding (V1)", color="#616161", edgecolor="white")

    ax.set_xticks(x)
    ax.set_xticklabels(DAY_LABELS)
    ax.set_ylabel("PnL (USD)")
    ax.set_title("PnL Decomposition: Baseline vs V1")
    ax.axhline(0, color="black", linewidth=0.8)
    ax.legend(fontsize=9, loc="upper right")

    # Annotate baseline total
    for i, m in enumerate(baseline):
        total = m.get("total_pnl", 0)
        ax.annotate(f"{total:.0f}", (i - width/2, total + 15), ha="center", fontsize=9, color="#2196F3", fontweight="bold")
    for i, m in enumerate(v1):
        total = m.get("total_pnl", 0)
        ax.annotate(f"{total:.1f}", (i + width/2, total + 5 if total >= 0 else total - 12), ha="center", fontsize=9, color="#1565C0", fontweight="bold")

    # Right: Max inventory
    ax2 = axes[1]
    bl_max = [m.get("max_inventory", 0) for m in baseline]
    bl_min = [m.get("min_inventory", 0) for m in baseline]
    v1_max = [m.get("max_inventory", 0) for m in v1]
    v1_min = [m.get("min_inventory", 0) for m in v1]

    ax2.bar(x - width/2, bl_max, width, label="Baseline max", color="#EF5350", edgecolor="white")
    ax2.bar(x - width/2, bl_min, width, label="Baseline min", color="#EF5350", alpha=0.5, edgecolor="white")
    ax2.bar(x + width/2, v1_max, width, label="V1 max", color="#42A5F5", edgecolor="white")
    ax2.bar(x + width/2, v1_min, width, label="V1 min", color="#42A5F5", alpha=0.5, edgecolor="white")

    ax2.axhline(5, color="red", linestyle="--", linewidth=1.2, label="max_inventory limit (±5)")
    ax2.axhline(-5, color="red", linestyle="--", linewidth=1.2)
    ax2.set_xticks(x)
    ax2.set_xticklabels(DAY_LABELS)
    ax2.set_ylabel("Inventory (ETH)")
    ax2.set_title("Inventory Range: Baseline vs V1")
    ax2.legend(fontsize=9)
    ax2.axhline(0, color="black", linewidth=0.5)

    fig.suptitle("Figure 1: Baseline vs V1 — PnL Source & Inventory Control", fontsize=15, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(FIG_DIR / "fig1_baseline_vs_v1.png")
    plt.close()
    print("Saved fig1_baseline_vs_v1.png")

# ── Figure 2: Mid vs Microprice — cumulative realized PnL ────────────────

def fig2_mid_vs_micro():
    mid = load_metrics("ablation_mid")
    micro = load_metrics("q00_base")

    fig, axes = plt.subplots(1, 2, figsize=(14, 5.5))

    # Left: Daily realized PnL
    ax = axes[0]
    x = np.arange(3)
    width = 0.35
    mid_real = [m.get("realized_pnl", 0) for m in mid]
    micro_real = [m.get("realized_pnl", 0) for m in micro]

    bars1 = ax.bar(x - width/2, mid_real, width, label="Mid-price", color="#EF5350", edgecolor="white")
    bars2 = ax.bar(x + width/2, micro_real, width, label="Microprice", color="#66BB6A", edgecolor="white")

    ax.set_xticks(x)
    ax.set_xticklabels(DAY_LABELS)
    ax.set_ylabel("Realized PnL (USD)")
    ax.set_title("Daily Realized PnL: Mid vs Microprice")
    ax.axhline(0, color="black", linewidth=0.8)
    ax.legend()

    for bar in bars1:
        h = bar.get_height()
        ax.annotate(f"{h:.1f}", (bar.get_x() + bar.get_width()/2, h - 3 if h < 0 else h + 1), ha="center", fontsize=9)
    for bar in bars2:
        h = bar.get_height()
        ax.annotate(f"{h:.1f}", (bar.get_x() + bar.get_width()/2, h - 3 if h < 0 else h + 1), ha="center", fontsize=9)

    # Right: Cumulative realized PnL
    ax2 = axes[1]
    mid_cum = np.cumsum(mid_real)
    micro_cum = np.cumsum(micro_real)

    ax2.plot(x, mid_cum, "o-", color="#EF5350", linewidth=2.5, markersize=8, label="Mid-price")
    ax2.plot(x, micro_cum, "s-", color="#66BB6A", linewidth=2.5, markersize=8, label="Microprice")
    ax2.fill_between(x, mid_cum, micro_cum, alpha=0.15, color="#66BB6A")

    ax2.set_xticks(x)
    ax2.set_xticklabels(DAY_LABELS)
    ax2.set_ylabel("Cumulative Realized PnL (USD)")
    ax2.set_title("Cumulative Realized PnL: Mid vs Microprice")
    ax2.axhline(0, color="black", linewidth=0.8)
    ax2.legend()

    # Annotate final values
    ax2.annotate(f"{mid_cum[-1]:.1f}", (x[-1], mid_cum[-1] - 5), ha="center", fontsize=11, color="#EF5350", fontweight="bold")
    ax2.annotate(f"{micro_cum[-1]:.1f}", (x[-1], micro_cum[-1] + 3), ha="center", fontsize=11, color="#66BB6A", fontweight="bold")
    ax2.annotate(f"Δ = +{micro_cum[-1]-mid_cum[-1]:.1f}", (x[-1] - 0.5, (mid_cum[-1]+micro_cum[-1])/2),
                fontsize=12, color="#333", fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.3", facecolor="wheat", alpha=0.8))

    fig.suptitle("Figure 3: Microprice vs Mid-price — Largest Single Improvement (Δ = +88 USD)", fontsize=14, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(FIG_DIR / "fig2_mid_vs_micro.png")
    plt.close()
    print("Saved fig2_mid_vs_micro.png")

# ── Figure 3: Fill quality — Base / Random / dOBI ─────────────────────────

def fig3_fill_quality():
    # Data from docs/11.timing_guard_diagnostics.md Section 7
    # 3-day aggregate
    configs = ["Base", "Random\nGuard", "dOBI"]
    fills = [9170, 8757, 8121]
    pnl_per_fill = [3.55, 4.17, 7.55]  # m$
    bad_fill_pct = [36.7, 35.0, 32.4]  # approximate for random (between base and dobi)
    adv_200ms = [0.681, 0.640, 0.544]  # approximate for random

    # Daily data from docs
    daily_bad = {
        "Base": [43.3, 38.5, 28.2],
        "dOBI": [38.9, 34.2, 24.1],
    }
    daily_adv = {
        "Base": [0.842, 0.691, 0.509],
        "dOBI": [0.664, 0.569, 0.398],
    }

    fig, axes = plt.subplots(1, 3, figsize=(16, 5.5))

    # Panel 1: PnL per fill
    ax = axes[0]
    colors = ["#78909C", "#AB47BC", "#43A047"]
    bars = ax.bar(configs, pnl_per_fill, color=colors, edgecolor="white", width=0.6)
    ax.set_ylabel("PnL / fill (m$)")
    ax.set_title("PnL per Fill")
    ax.axhline(0, color="black", linewidth=0.5)
    for bar, val in zip(bars, pnl_per_fill):
        ax.annotate(f"{val:.2f}", (bar.get_x() + bar.get_width()/2, val + 0.2), ha="center", fontsize=11, fontweight="bold")
    ax.annotate("2.13×", (2, 8.5), fontsize=13, color="#43A047", fontweight="bold", ha="center",
                bbox=dict(boxstyle="round,pad=0.3", facecolor="#E8F5E9", alpha=0.9))

    # Panel 2: Bad fill rate (daily)
    ax2 = axes[1]
    x = np.arange(3)
    width = 0.35
    bars_b = ax2.bar(x - width/2, daily_bad["Base"], width, label="Base", color="#78909C", edgecolor="white")
    bars_d = ax2.bar(x + width/2, daily_bad["dOBI"], width, label="dOBI", color="#43A047", edgecolor="white")
    ax2.set_xticks(x)
    ax2.set_xticklabels(["Day 1", "Day 2", "Day 3"])
    ax2.set_ylabel("Bad-fill rate (%)")
    ax2.set_title("Bad-fill Rate by Day")
    ax2.legend()
    for bar in bars_b:
        ax2.annotate(f"{bar.get_height():.1f}%", (bar.get_x() + bar.get_width()/2, bar.get_height() + 0.5), ha="center", fontsize=9)
    for bar in bars_d:
        ax2.annotate(f"{bar.get_height():.1f}%", (bar.get_x() + bar.get_width()/2, bar.get_height() + 0.5), ha="center", fontsize=9)

    # Panel 3: Adverse selection 200ms (daily)
    ax3 = axes[2]
    bars_b = ax3.bar(x - width/2, daily_adv["Base"], width, label="Base", color="#78909C", edgecolor="white")
    bars_d = ax3.bar(x + width/2, daily_adv["dOBI"], width, label="dOBI", color="#43A047", edgecolor="white")
    ax3.set_xticks(x)
    ax3.set_xticklabels(["Day 1", "Day 2", "Day 3"])
    ax3.set_ylabel("Adverse selection 200ms (bps)")
    ax3.set_title("Adverse Selection by Day")
    ax3.legend()
    for bar in bars_b:
        ax3.annotate(f"{bar.get_height():.3f}", (bar.get_x() + bar.get_width()/2, bar.get_height() + 0.01), ha="center", fontsize=8)
    for bar in bars_d:
        ax3.annotate(f"{bar.get_height():.3f}", (bar.get_x() + bar.get_width()/2, bar.get_height() + 0.01), ha="center", fontsize=8)

    fig.suptitle("Figure 4: Fill Quality — Base vs Random vs dOBI (q=0.0)", fontsize=14, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(FIG_DIR / "fig3_fill_quality.png")
    plt.close()
    print("Saved fig3_fill_quality.png")

# ── Figure 4: Queue pressure — mm_realized PnL ────────────────────────────

def fig4_queue_pressure():
    queues = [0.0, 0.5, 0.8]
    base_mm = [32.53, -43.80, -79.02]
    dobi_mm = [61.30, -50.64, -44.08]
    combined_mm = [61.83, -36.60, -36.39]

    fig, axes = plt.subplots(1, 2, figsize=(14, 5.5))

    # Left: mm_realized PnL
    ax = axes[0]
    ax.plot(queues, base_mm, "o--", color="#EF5350", linewidth=2.5, markersize=10, label="Base")
    ax.plot(queues, dobi_mm, "s-", color="#43A047", linewidth=2.5, markersize=10, label="dOBI")
    ax.plot(queues, combined_mm, "^-", color="#1565C0", linewidth=2.5, markersize=10, label="Combined")

    ax.axhline(0, color="black", linewidth=0.8)
    ax.set_xlabel("queue_position_frac")
    ax.set_ylabel("3-day mm_realized PnL (USD)")
    ax.set_title("mm_realized PnL vs Queue Pressure")
    ax.set_xticks(queues)
    ax.legend()
    ax.grid(True, alpha=0.3)

    # Annotate values
    for q, v in zip(queues, base_mm):
        ax.annotate(f"{v:+.1f}", (q, v - 5 if v < 0 else v + 3), ha="center", fontsize=10, color="#EF5350")
    for q, v in zip(queues, dobi_mm):
        ax.annotate(f"{v:+.1f}", (q, v + 5 if v > 0 else v - 5), ha="center", fontsize=10, color="#43A047")
    for q, v in zip(queues, combined_mm):
        ax.annotate(f"{v:+.1f}", (q, v + 5 if v > 0 else v - 5), ha="center", fontsize=10, color="#1565C0")

    # Right: EOD net PnL
    base_eod = [22.24, -43.79, -76.00]
    dobi_eod = [60.10, -17.10, -33.01]
    combined_eod = [58.73, -4.26, -32.84]

    ax2 = axes[1]
    ax2.plot(queues, base_eod, "o--", color="#EF5350", linewidth=2.5, markersize=10, label="Base")
    ax2.plot(queues, dobi_eod, "s-", color="#43A047", linewidth=2.5, markersize=10, label="dOBI")
    ax2.plot(queues, combined_eod, "^-", color="#1565C0", linewidth=2.5, markersize=10, label="Combined")

    ax2.axhline(0, color="black", linewidth=0.8)
    ax2.set_xlabel("queue_position_frac")
    ax2.set_ylabel("3-day EOD net PnL (USD)")
    ax2.set_title("EOD net PnL vs Queue Pressure")
    ax2.set_xticks(queues)
    ax2.legend()
    ax2.grid(True, alpha=0.3)

    for q, v in zip(queues, base_eod):
        ax2.annotate(f"{v:+.1f}", (q, v - 5 if v < 0 else v + 3), ha="center", fontsize=10, color="#EF5350")
    for q, v in zip(queues, dobi_eod):
        ax2.annotate(f"{v:+.1f}", (q, v + 5 if v > 0 else v - 5), ha="center", fontsize=10, color="#43A047")
    for q, v in zip(queues, combined_eod):
        ax2.annotate(f"{v:+.1f}", (q, v + 5 if v > 0 else v - 5), ha="center", fontsize=10, color="#1565C0")

    fig.suptitle("Figure 5: Queue Pressure Impact — Mechanism Valid, Tradeability Constrained", fontsize=14, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(FIG_DIR / "fig4_queue_pressure.png")
    plt.close()
    print("Saved fig4_queue_pressure.png")

# ── Run all ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    fig1_baseline_vs_v1()
    fig2_mid_vs_micro()
    fig3_fill_quality()
    fig4_queue_pressure()
    print("\nAll 4 figures saved to outputs/figures/")
