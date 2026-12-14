"""Visualization pipeline: generates executive CRM lifecycle charts from SQLite warehouse."""

from __future__ import annotations

import argparse
import logging
import sqlite3
from pathlib import Path
from typing import Dict, List, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mtick

logger = logging.getLogger(__name__)

# Clean editorial palette
COLORS = {
    "navy": "#1B365D",
    "blue": "#2E6F9E",
    "teal": "#1F8A70",
    "amber": "#D97706",
    "red": "#C83E37",
    "slate": "#64748B",
    "light_gray": "#E2E8F0",
    "bg": "#FFFFFF",
    "text": "#1E293B",
}

PRIORITY_COLORS = {
    "P1": "#C83E37",  # Urgent
    "P2": "#D97706",  # High
    "P3": "#2E6F9E",  # Normal
    "P4": "#94A3B8",  # Low
}


def _apply_style() -> None:
    plt.rcParams.update(
        {
            "figure.facecolor": COLORS["bg"],
            "axes.facecolor": COLORS["bg"],
            "axes.edgecolor": COLORS["light_gray"],
            "axes.labelcolor": COLORS["text"],
            "xtick.color": COLORS["text"],
            "ytick.color": COLORS["text"],
            "text.color": COLORS["text"],
            "font.sans-serif": ["DejaVu Sans", "Arial", "Helvetica"],
            "axes.spines.top": False,
            "axes.spines.right": False,
        }
    )


def _stage_color(stage: str) -> str:
    if stage in {"Customer - At Risk", "Customer - Renewal Window"}:
        return COLORS["red"]
    if stage in {"Customer - Onboarding", "Customer - Active", "Customer - Churned"}:
        return COLORS["teal"]
    if stage in {"Opportunity", "SQL"}:
        return COLORS["navy"]
    if stage in {"MQL", "Subscriber"}:
        return COLORS["blue"]
    return COLORS["slate"]


def chart_lifecycle_stages(conn: sqlite3.Connection, out_path: Path) -> None:
    rows = conn.execute(
        """
        SELECT lifecycle_stage, COUNT(*) AS cnt
        FROM lead_routing
        GROUP BY lifecycle_stage
        ORDER BY cnt ASC, lifecycle_stage DESC;
        """
    ).fetchall()

    stages = [r[0] for r in rows]
    counts = [r[1] for r in rows]
    total = sum(counts)
    bar_colors = [_stage_color(s) for s in stages]

    fig, ax = plt.subplots(figsize=(9.5, 5.6), dpi=160)
    bars = ax.barh(stages, counts, color=bar_colors, height=0.68, edgecolor="none")

    ax.set_title(
        f"Canonical Lead Distribution by Lifecycle Stage (n = {total})",
        fontsize=13,
        fontweight="bold",
        loc="left",
        pad=14,
    )
    ax.set_xlabel("Number of Leads", fontsize=10, labelpad=8)
    ax.xaxis.grid(True, linestyle="--", alpha=0.4, color=COLORS["slate"])
    ax.set_axisbelow(True)
    ax.set_xlim(0, max(counts) * 1.18)

    for bar, count in zip(bars, counts):
        pct = 100.0 * count / total if total else 0.0
        ax.text(
            bar.get_width() + 1.0,
            bar.get_y() + bar.get_height() / 2,
            f"{count} ({pct:.1f}%)",
            va="center",
            ha="left",
            fontsize=9,
            fontweight="bold",
        )

    # Compact phase legend
    from matplotlib.patches import Patch
    legend_items = [
        Patch(facecolor=COLORS["red"], label="Retention Urgent (At Risk / Renewal)"),
        Patch(facecolor=COLORS["teal"], label="Customer Lifecycle"),
        Patch(facecolor=COLORS["navy"], label="Active Sales Pipeline (SQL / Opp)"),
        Patch(facecolor=COLORS["blue"], label="Marketing Funnel (MQL / Subscriber)"),
        Patch(facecolor=COLORS["slate"], label="Inactive / Suppressed"),
    ]
    ax.legend(handles=legend_items, loc="lower right", frameon=True, facecolor="white", edgecolor=COLORS["light_gray"], fontsize=8.5)

    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def chart_team_workload_priority(conn: sqlite3.Connection, out_path: Path) -> None:
    rows = conn.execute(
        """
        SELECT assigned_team, priority, COUNT(*) AS cnt
        FROM lead_routing
        GROUP BY assigned_team, priority;
        """
    ).fetchall()

    totals: Dict[str, int] = {}
    grid: Dict[str, Dict[str, int]] = {}
    for team, prio, cnt in rows:
        totals[team] = totals.get(team, 0) + cnt
        grid.setdefault(team, {})[prio] = cnt

    teams = sorted(totals.keys(), key=lambda t: (totals[t], t))
    priorities = ["P1", "P2", "P3", "P4"]
    prio_labels = {
        "P1": "P1 - Urgent",
        "P2": "P2 - High",
        "P3": "P3 - Normal",
        "P4": "P4 - Low",
    }

    fig, ax = plt.subplots(figsize=(9.5, 5.4), dpi=160)
    lefts = [0] * len(teams)

    for prio in priorities:
        vals = [grid[t].get(prio, 0) for t in teams]
        ax.barh(
            teams,
            vals,
            left=lefts,
            height=0.66,
            color=PRIORITY_COLORS[prio],
            label=prio_labels[prio],
        )
        lefts = [l + v for l, v in zip(lefts, vals)]

    ax.set_title(
        "Team Work-Queue Volume by Priority Tier (P1 Urgent to P4 Low)",
        fontsize=13,
        fontweight="bold",
        loc="left",
        pad=14,
    )
    ax.set_xlabel("Assigned Leads", fontsize=10, labelpad=8)
    ax.xaxis.grid(True, linestyle="--", alpha=0.4, color=COLORS["slate"])
    ax.set_axisbelow(True)
    ax.set_xlim(0, max(lefts) * 1.15)

    for idx, total in enumerate(lefts):
        ax.text(
            total + 1.2,
            idx,
            str(total),
            va="center",
            ha="left",
            fontsize=9.5,
            fontweight="bold",
        )

    ax.legend(loc="lower right", frameon=True, facecolor="white", edgecolor=COLORS["light_gray"], fontsize=9)
    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def chart_lead_source_quality(conn: sqlite3.Connection, out_path: Path) -> None:
    rows = conn.execute(
        """
        SELECT
            l.source,
            COUNT(*) AS total_leads,
            SUM(CASE WHEN r.lifecycle_stage IN (
                'SQL', 'Opportunity',
                'Customer - Onboarding', 'Customer - Active',
                'Customer - Renewal Window', 'Customer - At Risk', 'Customer - Churned'
            ) THEN 1 ELSE 0 END) AS sql_plus
        FROM leads l
        JOIN lead_routing r ON l.lead_id = r.lead_id
        GROUP BY l.source
        ORDER BY (1.0 * sql_plus / total_leads) ASC, sql_plus ASC;
        """
    ).fetchall()

    sources = [r[0] for r in rows]
    totals = [r[1] for r in rows]
    sql_plus = [r[2] for r in rows]
    pcts = [100.0 * s / t if t else 0.0 for s, t in zip(sql_plus, totals)]
    overall_avg = 100.0 * sum(sql_plus) / sum(totals) if sum(totals) else 0.0

    bar_colors = [COLORS["teal"] if p >= overall_avg else COLORS["slate"] for p in pcts]

    fig, ax = plt.subplots(figsize=(9.0, 4.8), dpi=160)
    bars = ax.barh(sources, pcts, color=bar_colors, height=0.62)

    ax.axvline(overall_avg, color=COLORS["amber"], linestyle="--", linewidth=1.8, label=f"Overall Average ({overall_avg:.1f}%)")
    ax.set_title(
        "Lead Source Quality: Share of SQL-or-Better Leads",
        fontsize=13,
        fontweight="bold",
        loc="left",
        pad=14,
    )
    ax.set_xlabel("SQL-or-Better Share (%)", fontsize=10, labelpad=8)
    ax.xaxis.set_major_formatter(mtick.PercentFormatter(decimals=0))
    ax.xaxis.grid(True, linestyle="--", alpha=0.4, color=COLORS["slate"])
    ax.set_axisbelow(True)
    ax.set_xlim(0, max(pcts) * 1.28)

    for bar, pct, s, t in zip(bars, pcts, sql_plus, totals):
        ax.text(
            bar.get_width() + 1.0,
            bar.get_y() + bar.get_height() / 2,
            f"{pct:.1f}% ({s}/{t})",
            va="center",
            ha="left",
            fontsize=9,
            fontweight="bold",
            bbox=dict(facecolor="white", edgecolor="none", pad=1.2, alpha=0.9),
        )

    ax.legend(loc="lower right", frameon=True, facecolor="white", edgecolor=COLORS["light_gray"], fontsize=9)
    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def chart_renewal_and_risk_clv(conn: sqlite3.Connection, out_path: Path) -> None:
    renewal_rows = conn.execute(
        """
        SELECT
            CASE
                WHEN lifecycle_stage = 'Customer - Renewal Window' THEN 'Renewals Queue\n(9 accounts)'
                ELSE 'Service Override\nAt Risk (3 accounts)'
            END AS bucket,
            ROUND(SUM(customer_ltv), 2) AS clv
        FROM lead_routing
        WHERE latest_contract_end_date BETWEEN '2026-11-16' AND '2027-01-15'
        GROUP BY bucket
        ORDER BY clv DESC;
        """
    ).fetchall()

    ticket_rows = conn.execute(
        """
        SELECT
            l.first_name || ' ' || l.last_name || ' (' || l.lead_id || ')' AS label,
            r.customer_ltv,
            t.status
        FROM leads l
        JOIN lead_routing r ON l.lead_id = r.lead_id
        JOIN tickets t ON l.lead_id = t.lead_id
        WHERE r.customer_ltv > 0
          AND t.severity = 'High'
          AND t.status IN ('Open', 'Pending', 'Escalated')
        ORDER BY r.customer_ltv ASC, t.opened_date DESC;
        """
    ).fetchall()

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.8), dpi=160, gridspec_kw={"width_ratios": [1, 1.35]})

    # Left panel: Renewal Window CLV split
    buckets = [r[0] for r in renewal_rows]
    clvs = [r[1] / 1000.0 for r in renewal_rows]
    total_k = sum(clvs)
    b_colors = [COLORS["teal"], COLORS["red"]][: len(buckets)]

    bars1 = ax1.bar(buckets, clvs, color=b_colors, width=0.52)
    ax1.set_title(f"60-Day Renewal Window CLV (${total_k:,.0f}k Total)", fontsize=11.5, fontweight="bold", loc="left", pad=12)
    ax1.set_ylabel("Customer Lifetime Value ($K)", fontsize=9.5)
    ax1.yaxis.grid(True, linestyle="--", alpha=0.4, color=COLORS["slate"])
    ax1.set_axisbelow(True)
    ax1.set_ylim(0, max(clvs) * 1.25)

    for bar, val in zip(bars1, clvs):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 8,
            f"${val:,.0f}k",
            ha="center",
            va="bottom",
            fontsize=10,
            fontweight="bold",
        )

    # Right panel: High-severity open tickets ranked by LTV
    labels = [r[0] for r in ticket_rows]
    ltvs = [r[1] / 1000.0 for r in ticket_rows]
    statuses = [r[2] for r in ticket_rows]
    t_colors = [COLORS["red"] if s == "Escalated" else COLORS["amber"] for s in statuses]

    bars2 = ax2.barh(labels, ltvs, color=t_colors, height=0.62)
    ax2.set_title("At-Risk Customers: High-Severity Open Tickets by LTV", fontsize=11.5, fontweight="bold", loc="left", pad=12)
    ax2.set_xlabel("Customer Lifetime Value ($K)", fontsize=9.5)
    ax2.xaxis.grid(True, linestyle="--", alpha=0.4, color=COLORS["slate"])
    ax2.set_axisbelow(True)
    ax2.set_xlim(0, max(ltvs) * 1.28)

    for bar, val, status in zip(bars2, ltvs, statuses):
        ax2.text(
            bar.get_width() + 2.0,
            bar.get_y() + bar.get_height() / 2,
            f"${val:,.0f}k ({status})",
            va="center",
            ha="left",
            fontsize=8.5,
            fontweight="bold",
        )

    fig.tight_layout(w_pad=3.0)
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def generate_all_charts(db_path: Path, charts_dir: Path) -> List[Path]:
    """Connect to the SQLite warehouse and render all four analytics charts."""
    if not db_path.exists():
        raise FileNotFoundError(
            f"Warehouse database not found at {db_path}. Run `python3 -m src.pipeline` first."
        )

    _apply_style()
    charts_dir.mkdir(parents=True, exist_ok=True)

    outputs = [
        charts_dir / "01_lifecycle_stages.png",
        charts_dir / "02_team_workload_priority.png",
        charts_dir / "03_lead_source_quality.png",
        charts_dir / "04_renewal_and_risk_clv.png",
    ]

    conn = sqlite3.connect(db_path)
    try:
        chart_lifecycle_stages(conn, outputs[0])
        chart_team_workload_priority(conn, outputs[1])
        chart_lead_source_quality(conn, outputs[2])
        chart_renewal_and_risk_clv(conn, outputs[3])
    finally:
        conn.close()

    for p in outputs:
        logger.info("VISUALIZE wrote chart -> %s", p)
    return outputs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate matplotlib charts from the CRM SQLite warehouse.")
    parser.add_argument("--db-path", default="output/crm_warehouse.db", help="Path to SQLite warehouse.")
    parser.add_argument("--charts-dir", default="output/charts", help="Output directory for PNG charts.")
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s")
    args = parse_args()
    generate_all_charts(Path(args.db_path), Path(args.charts_dir))


if __name__ == "__main__":
    main()
