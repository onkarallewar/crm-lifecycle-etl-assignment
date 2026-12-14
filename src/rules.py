"""Rules engine: compute lead scores and classify/route every canonical lead."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

OPEN_OPP_STAGES = {"Qualification", "Proposal", "Negotiation"}
ACTIVE_TICKET_STATUSES = {"Open", "Pending", "Escalated"}


def _recency_multiplier(days_ago: int, recency_tiers: List[Dict[str, Any]]) -> float:
    for tier in recency_tiers:
        if days_ago <= int(tier["max_days"]):
            return float(tier["multiplier"])
    return 0.25


def compute_lead_score(
    activities: List[Dict[str, Any]],
    as_of_date: date,
    scoring_cfg: Dict[str, Any],
) -> float:
    """Compute recency-weighted lead score from valid non-future activities."""
    weights: Dict[str, float] = scoring_cfg["activity_weights"]
    recency_tiers: List[Dict[str, Any]] = scoring_cfg["recency_multipliers"]

    score = 0.0
    for act in activities:
        act_date = date.fromisoformat(act["activity_date"])
        days_ago = (as_of_date - act_date).days
        if days_ago < 0:
            continue
        base = float(weights.get(act["activity_type"], 0.0))
        mult = _recency_multiplier(days_ago, recency_tiers)
        score += base * mult
    return round(score, 2)


def classify_and_route_leads(
    leads: List[Dict[str, Any]],
    activities: List[Dict[str, Any]],
    opportunities: List[Dict[str, Any]],
    orders: List[Dict[str, Any]],
    tickets: List[Dict[str, Any]],
    as_of_date: date,
    rules: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Classify each canonical lead into exactly one lifecycle stage, team, priority, and reason."""
    scoring_cfg = rules["scoring"]
    t = rules["thresholds"]
    rule_version = rules.get("rule_version", "v1.0.0")

    acts_by_lead: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in activities:
        acts_by_lead[row["lead_id"]].append(row)

    opps_by_lead: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in opportunities:
        opps_by_lead[row["lead_id"]].append(row)

    orders_by_lead: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in orders:
        orders_by_lead[row["lead_id"]].append(row)

    tickets_by_lead: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in tickets:
        tickets_by_lead[row["lead_id"]].append(row)

    routed: List[Dict[str, Any]] = []
    team_counts: Dict[str, int] = defaultdict(int)

    for lead in leads:
        lead_id = lead["lead_id"]
        lead_acts = acts_by_lead[lead_id]
        lead_opps = opps_by_lead[lead_id]
        lead_orders = orders_by_lead[lead_id]
        lead_tickets = tickets_by_lead[lead_id]

        score = compute_lead_score(lead_acts, as_of_date, scoring_cfg)
        customer_ltv = round(sum(o["amount"] for o in lead_orders), 2)
        company_size = lead.get("company_size") or 0
        created_date = date.fromisoformat(lead["created_date"])
        days_since_created = (as_of_date - created_date).days

        last_activity_date: Optional[date] = (
            max(date.fromisoformat(a["activity_date"]) for a in lead_acts) if lead_acts else None
        )
        days_since_last_act = (as_of_date - last_activity_date).days if last_activity_date else None

        has_recent_demo = any(
            a["activity_type"] == "demo_request"
            and 0 <= (as_of_date - date.fromisoformat(a["activity_date"])).days <= int(t["recent_demo_urgent_days"])
            for a in lead_acts
        )

        # Customer attributes
        is_customer = len(lead_orders) > 0
        latest_contract_end: Optional[date] = (
            max(date.fromisoformat(o["contract_end_date"]) for o in lead_orders) if is_customer else None
        )
        latest_order_date: Optional[date] = (
            max(date.fromisoformat(o["order_date"]) for o in lead_orders) if is_customer else None
        )

        # Active high-risk support tickets (Escalated or Open/Pending High severity)
        urgent_tickets = [
            tk
            for tk in lead_tickets
            if tk["status"] == "Escalated"
            or (tk["status"] in ACTIVE_TICKET_STATUSES and tk["severity"] == "High")
        ]

        # Open & closed-lost opportunities
        open_opps = [o for o in lead_opps if o["stage"] in OPEN_OPP_STAGES]
        closed_lost_opps = [o for o in lead_opps if o["stage"] == "Closed Lost"]
        max_open_opp_amount = max((o["amount"] for o in open_opps), default=0.0)

        stage = ""
        team = ""
        priority = ""
        reason = ""

        # --- PRECEDENCE 1-5: CUSTOMER STAGES ---
        if is_customer:
            days_to_renewal = (latest_contract_end - as_of_date).days  # type: ignore[operator]
            days_since_order = (as_of_date - latest_order_date).days  # type: ignore[operator]

            if urgent_tickets:
                top_tk = sorted(
                    urgent_tickets,
                    key=lambda x: (0 if x["status"] == "Escalated" else 1, x["opened_date"]),
                )[0]
                stage = "Customer - At Risk"
                team = "Service"
                priority = "P1"
                reason = (
                    f"Customer (LTV ${customer_ltv:,.0f}) has {top_tk['status']} {top_tk['severity']}-severity "
                    f"ticket {top_tk['ticket_id']}; Service overrides Renewals/Sales"
                )
            elif 0 <= days_to_renewal <= int(t["renewal_window_days"]):
                stage = "Customer - Renewal Window"
                team = "Renewals"
                priority = "P1" if days_to_renewal <= int(t["renewal_urgent_days"]) else "P2"
                reason = (
                    f"Contract ends {latest_contract_end.isoformat()} ({days_to_renewal}d left); "
                    f"within {t['renewal_window_days']}d renewal window (LTV ${customer_ltv:,.0f})"
                )
            elif days_to_renewal < 0:
                stage = "Customer - Churned"
                team = "Win-back"
                priority = "P2" if customer_ltv >= float(t["enterprise_opp_amount"]) else "P3"
                reason = (
                    f"Contract lapsed on {latest_contract_end.isoformat()} ({abs(days_to_renewal)}d ago); "
                    f"routed for Win-back (LTV ${customer_ltv:,.0f})"
                )
            elif 0 <= days_since_order <= int(t["onboarding_window_days"]):
                stage = "Customer - Onboarding"
                team = "Customer Success (Onboarding)"
                priority = "P2"
                reason = (
                    f"New customer ordered on {latest_order_date.isoformat()} ({days_since_order}d ago); "
                    f"within {t['onboarding_window_days']}d onboarding window"
                )
            else:
                stage = "Customer - Active"
                team = "Account Management"
                priority = "P3"
                reason = (
                    f"Active customer (LTV ${customer_ltv:,.0f}) with contract through "
                    f"{latest_contract_end.isoformat()} ({days_to_renewal}d remaining)"
                )

        # --- PRECEDENCE 6: OPEN OPPORTUNITY ---
        elif open_opps:
            is_enterprise = (
                max_open_opp_amount >= float(t["enterprise_opp_amount"])
                or company_size >= int(t["enterprise_company_size"])
            )
            stage = "Opportunity"
            team = "Enterprise Sales" if is_enterprise else "Inside Sales"
            priority = "P1" if is_enterprise else "P2"
            top_opp = max(open_opps, key=lambda o: o["amount"])
            reason = (
                f"Open opportunity {top_opp['opp_id']} ({top_opp['stage']}, ${top_opp['amount']:,.0f}); "
                f"company_size={company_size or 'unknown'}"
            )

        # --- PRECEDENCE 7: DISQUALIFIED ---
        elif lead["lead_status"] == "Disqualified":
            stage = "Disqualified"
            team = "Suppression (Do Not Contact)"
            priority = "P4"
            reason = "Lead marked Disqualified with no orders or open opportunities; suppressed from outreach"

        # --- PRECEDENCE 8: LOST ---
        elif closed_lost_opps or lead["lead_status"] == "Lost":
            stage = "Lost"
            team = "Reactivation"
            priority = "P4"
            if closed_lost_opps:
                reason = f"Closed Lost opportunity ({closed_lost_opps[0]['opp_id']}) with no active deal; routed to Reactivation"
            else:
                reason = "Lead status is Lost with no open opportunity; routed to Reactivation"

        # --- PRECEDENCE 9: SQL ---
        elif score >= float(t["sql_score"]) or lead["lead_status"] == "Qualified":
            is_enterprise = company_size >= int(t["enterprise_company_size"])
            stage = "SQL"
            team = "Enterprise Sales" if is_enterprise else "Inside Sales"
            if has_recent_demo:
                priority = "P1"
            elif is_enterprise:
                priority = "P2"
            else:
                priority = "P3"
            trigger = (
                f"score {score:.1f} >= {t['sql_score']}"
                if score >= float(t["sql_score"])
                else f"lead_status=Qualified (score {score:.1f})"
            )
            reason = f"Sales Qualified ({trigger}); company_size={company_size or 'unknown'}"

        # --- PRECEDENCE 10: MQL ---
        elif score >= float(t["mql_score"]):
            stage = "MQL"
            team = "Marketing Nurture"
            priority = "P3"
            reason = f"Marketing Qualified (score {score:.1f} >= {t['mql_score']}; below SQL threshold {t['sql_score']})"

        # --- PRECEDENCE 11: DORMANT ---
        elif (
            (days_since_last_act is not None and days_since_last_act > int(t["dormant_inactivity_days"]))
            or (days_since_last_act is None and days_since_created > int(t["dormant_inactivity_days"]))
        ):
            stage = "Dormant"
            team = "Reactivation"
            priority = "P4"
            if days_since_last_act is not None:
                reason = f"No activity in {days_since_last_act}d (>{t['dormant_inactivity_days']}d) and score {score:.1f}"
            else:
                reason = f"Zero activities since creation {days_since_created}d ago (>{t['dormant_inactivity_days']}d)"

        # --- PRECEDENCE 12: SUBSCRIBER ---
        else:
            stage = "Subscriber"
            team = "Marketing Nurture"
            priority = "P4"
            reason = f"Early-stage lead (score {score:.1f} < {t['mql_score']}, created {lead['created_date']})"

        team_counts[team] += 1
        routed.append(
            {
                "lead_id": lead_id,
                "as_of_date": as_of_date.isoformat(),
                "rule_version": rule_version,
                "lead_score": score,
                "customer_ltv": customer_ltv,
                "open_opp_value": round(max_open_opp_amount, 2),
                "latest_contract_end_date": latest_contract_end.isoformat() if latest_contract_end else None,
                "last_activity_date": last_activity_date.isoformat() if last_activity_date else None,
                "lifecycle_stage": stage,
                "assigned_team": team,
                "priority": priority,
                "routing_reason": reason,
            }
        )

    logger.info("ROUTING complete      : %d leads routed across %d teams", len(routed), len(team_counts))
    for team_name, count in sorted(team_counts.items()):
        logger.info("  -> %-30s: %d leads", team_name, count)

    return routed
