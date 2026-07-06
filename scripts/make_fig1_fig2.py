"""
New Figure 1: PnL source diagnosis (waterfall)
New Figure 2: Inventory constraint validation (bar + breach annotations)
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
import pathlib

FIG_DIR = pathlib.Path("outputs/figures")
FIG_DIR.mkdir(exist_ok=True)

# ── exact 3-day totals from metrics JSON ─────────────────────────────────
# Initial Prototype (outputs/order_and_fill_logs)
PROTO = dict(realized=-5.09, unrealized=972.48, funding=-8.81, total=958.58)

# Controlled V1 Base (outputs/q00_base)
V1 = dict(realized=32.53, unrealized=-5.91, funding=-0.59, total=26.04)

# per-day max |inventory| and breach counts
DAYS = ["03-19", "03-20", "03-21"]
# prototype: max_inv / min_inv from metrics
PROTO_MAX_ABS = [max(4.31, 7.50), max(14.61, 5.07), max(1.33, 5.59)]   # = [7.50, 14.61, 5.59]
PROTO_BREACH  = [1431, 1345, 798]
V1_MAX_ABS    = [max(1.99, 2.92), max(2.40, 1.65), max(2.47, 2.64)]    # = [2.92, 2.40, 2.64]
V1_BREACH     = [0, 0, 0]

COLOR_POS = "#43A047"   # green
COLOR_NEG = "#EF5350"   # red
COLOR_TOT = "#1565C0"   # blue
COLOR_FUND = "#9E9E9E"  # grey

# ── Figure 1 helpers ─────────────────────────────────────────────────────

def proto_composition_ax(ax):
    """Left panel: Initial Prototype — horizontal proportional stacked bar + data table."""
    total = PROTO["total"]  # 958.58
    components = [
        ("Unrealized PnL", PROTO["unrealized"], "#FF9800"),
        ("Realized PnL",   PROTO["realized"],   COLOR_NEG),
        ("Funding PnL",    PROTO["funding"],     COLOR_FUND),
    ]

    # ── proportional stacked bar (% of |total|) ──
    left = 0.0
    bar_y = 0.72
    bar_h = 0.22
    pcts = []
    for label, val, color in components:
        pct = val / total * 100
        pcts.append(pct)
        width = abs(pct) / 100
        x0 = left if pct >= 0 else left - width
        rect = mpatches.FancyBboxPatch(
            (x0, bar_y), width, bar_h,
            boxstyle="square,pad=0", linewidth=0.5,
            facecolor=color, edgecolor="white",
            transform=ax.transAxes, clip_on=False, zorder=4,
        )
        ax.add_patch(rect)
        # label inside bar if wide enough
        mid_x = x0 + (width / 2 if pct >= 0 else -width / 2)
        if abs(pct) > 4:
            ax.text(mid_x + (0 if abs(pct) > 4 else 0), bar_y + bar_h / 2,
                    f"{pct:+.1f}%", ha="center", va="center",
                    fontsize=9, fontweight="bold", color="white",
                    transform=ax.transAxes, zorder=5)
        left += pct / 100 if pct >= 0 else 0  # only advance for positive

    # bar label
    ax.text(0.5, bar_y + bar_h + 0.035, "3-day PnL composition (% of total PnL)",
            ha="center", va="bottom", fontsize=10, transform=ax.transAxes)

    # ── data table ──
    rows = [
        ("Component",       "USD",      "% of total"),
        ("Unrealized PnL",  "+972.5",   "101.5%  ★"),
        ("Realized PnL",    "  −5.1",   "  −0.5%"),
        ("Funding PnL",     "  −8.8",   "  −0.9%"),
        ("─────────────",   "─────",    "─────────"),
        ("Total PnL",       "+958.6",   "100%"),
    ]
    col_x = [0.04, 0.52, 0.76]
    row_y_start = 0.56
    row_h = 0.085
    for r_i, row in enumerate(rows):
        y = row_y_start - r_i * row_h
        bold = r_i == 0 or r_i == len(rows) - 1
        highlight = r_i == 1  # unrealized row
        if highlight:
            ax.axhspan(y - 0.005, y + row_h - 0.005, xmin=0.02, xmax=0.98,
                       color="#FFF3CD", transform=ax.transAxes, zorder=3)
        for c_i, (cx, txt) in enumerate(zip(col_x, row)):
            ax.text(cx, y + 0.025, txt,
                    ha="left", va="bottom", fontsize=10,
                    fontweight="bold" if bold else "normal",
                    color="#B71C1C" if (highlight and c_i > 0) else "black",
                    transform=ax.transAxes, family="monospace")

    # ── key callout ──
    callout = (
        "★  99%+ of reported PnL is unrealized inventory mark-to-market.\n"
        "    Realized PnL = −5.1 USD  →  strategy did NOT earn from market-making."
    )
    ax.text(0.5, 0.04, callout, ha="center", va="bottom",
            transform=ax.transAxes, fontsize=9.5,
            bbox=dict(boxstyle="round,pad=0.5", facecolor="#FFEBEE", edgecolor="#EF9A9A"),
            style="italic")

    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.set_title("Initial Prototype  (3-day total: +958.6 USD)",
                 fontsize=11, fontweight="bold", pad=10)


def waterfall_v1_ax(ax):
    """Right panel: Controlled V1 Base — waterfall chart."""
    components = [
        ("Realized\nPnL",    V1["realized"],    COLOR_POS),
        ("Unrealized\nPnL",  V1["unrealized"],  COLOR_NEG),
        ("Funding\nPnL",     V1["funding"],     COLOR_FUND),
    ]
    # running cumulative
    cumul = 0.0
    bottoms, heights, colors, labels = [], [], [], []
    for lbl, val, col in components:
        bottoms.append(cumul if val >= 0 else cumul + val)
        heights.append(abs(val))
        colors.append(col)
        labels.append(lbl)
        # connector line
        next_cumul = cumul + val
        x_idx = len(bottoms) - 1
        ax.plot([x_idx + 0.42, x_idx + 0.58], [cumul + val, cumul + val],
                color="#888", lw=1.2, zorder=5)
        cumul = next_cumul

    # total bar (standalone from 0)
    bottoms.append(0.0)
    heights.append(V1["total"])
    colors.append(COLOR_TOT)
    labels.append("Total\nPnL")

    bars = ax.bar(range(4), heights, bottom=bottoms, color=colors,
                  edgecolor="white", linewidth=0.8, width=0.6, zorder=4)

    # annotate
    vals = [V1["realized"], V1["unrealized"], V1["funding"], V1["total"]]
    for i, (bot, h, val) in enumerate(zip(bottoms, heights, vals)):
        top = bot + h
        sign = "+" if val >= 0 else ""
        offset = 0.7 if val >= 0 else -1.2
        ax.text(i, top + offset, f"{sign}{val:.1f}",
                ha="center", va="bottom" if val >= 0 else "top",
                fontsize=11, fontweight="bold",
                color=colors[i] if i < 3 else COLOR_TOT)

    ax.set_xticks(range(4))
    ax.set_xticklabels(labels, fontsize=10)
    ax.axhline(0, color="black", linewidth=0.7)
    ax.set_ylabel("3-day PnL (USD)", fontsize=10)
    ax.set_ylim(-12, 42)
    ax.grid(axis="y", alpha=0.25)
    ax.set_title("Controlled V1 Base  (3-day total: +26.0 USD)",
                 fontsize=11, fontweight="bold", pad=10)

    # callout
    ax.text(0.97, 0.06,
            "Realized PnL = +32.5 USD  ← dominant\n"
            "Inventory breaches = 0\n"
            "EOD net PnL = +22.2 USD",
            transform=ax.transAxes, ha="right", va="bottom", fontsize=9,
            bbox=dict(boxstyle="round,pad=0.45", facecolor="#E8F5E9", edgecolor="#A5D6A7"),
            family="monospace")


def make_fig1():
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14, 6.2),
                                   gridspec_kw={"wspace": 0.08})

    proto_composition_ax(ax1)
    waterfall_v1_ax(ax2)

    fig.suptitle(
        "Figure 1.  Establishing a Credible PnL Measure:\n"
        "Initial Prototype vs Controlled V1 Base",
        fontsize=13, fontweight="bold", y=1.02,
    )
    fig.savefig(FIG_DIR / "fig1_pnl_source.png", bbox_inches="tight", dpi=150)
    plt.close()
    print("Saved fig1_pnl_source.png")


# ── Figure 2 ─────────────────────────────────────────────────────────────

def make_fig2():
    fig, ax = plt.subplots(figsize=(10, 5.5))

    x = np.arange(3)
    w = 0.35

    bars_p = ax.bar(x - w / 2, PROTO_MAX_ABS, w, label="Initial Prototype",
                    color="#EF5350", edgecolor="white")
    bars_v = ax.bar(x + w / 2, V1_MAX_ABS, w, label="Controlled V1 Base",
                    color="#42A5F5", edgecolor="white")

    # limit line
    ax.axhline(5, color="#B71C1C", linestyle="--", linewidth=1.8, zorder=5,
               label="Configured limit = 5 ETH")

    # annotate prototype bars
    for bar, mx, br in zip(bars_p, PROTO_MAX_ABS, PROTO_BREACH):
        ypos = bar.get_height() + 0.25
        ax.text(bar.get_x() + bar.get_width() / 2, ypos,
                f"|inv|={mx:.1f}\nBreaches={br:,}",
                ha="center", va="bottom", fontsize=8.5, color="#B71C1C", fontweight="bold")

    # annotate V1 bars
    for bar, mx, br in zip(bars_v, V1_MAX_ABS, V1_BREACH):
        ypos = bar.get_height() + 0.25
        ax.text(bar.get_x() + bar.get_width() / 2, ypos,
                f"|inv|={mx:.2f}\nBreaches={br}",
                ha="center", va="bottom", fontsize=8.5, color="#0D47A1", fontweight="bold")

    ax.set_xticks(x)
    ax.set_xticklabels([f"Day {i+1}\n({d})" for i, d in enumerate(DAYS)], fontsize=11)
    ax.set_ylabel("Maximum absolute inventory (ETH)", fontsize=11)
    ax.set_ylim(0, max(PROTO_MAX_ABS) * 1.22)
    ax.legend(fontsize=10, loc="upper right")
    ax.grid(axis="y", alpha=0.25)

    # caption
    caption = (
        "The initial prototype breached the configured 5 ETH limit on all three days because\n"
        "resting orders remained executable after inventory approached the limit.\n"
        "The controlled V1 Base eliminated all breaches via hard constraints and order replacement."
    )
    ax.text(0.5, -0.22, caption, transform=ax.transAxes, ha="center", va="top",
            fontsize=9, style="italic", color="#444",
            bbox=dict(boxstyle="round,pad=0.4", facecolor="#F5F5F5", edgecolor="#BDBDBD"))

    ax.set_title(
        "Figure 2.  Inventory Constraint Validation:\n"
        "Maximum Absolute Inventory and Limit Breaches",
        fontsize=13, fontweight="bold", pad=10,
    )

    plt.tight_layout()
    fig.savefig(FIG_DIR / "fig2_inventory_constraint.png", bbox_inches="tight")
    plt.close()
    print("Saved fig2_inventory_constraint.png")


# ── run ───────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    make_fig1()
    make_fig2()
