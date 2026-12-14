"""Transform stage: clean, validate, quarantine, deduplicate, and re-attach child records."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y", "%d-%B-%Y")

VALID_LEAD_STATUSES = {
    "new": "New",
    "working": "Working",
    "qualified": "Qualified",
    "converted": "Converted",
    "lost": "Lost",
    "disqualified": "Disqualified",
}

VALID_OPP_STAGES = {
    "qualification": "Qualification",
    "proposal": "Proposal",
    "negotiation": "Negotiation",
    "closed won": "Closed Won",
    "closed lost": "Closed Lost",
}

VALID_TICKET_STATUSES = {
    "open": "Open",
    "pending": "Pending",
    "escalated": "Escalated",
    "closed": "Closed",
}

VALID_TICKET_SEVERITIES = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
}


@dataclass
class RejectRecord:
    source_file: str
    record_id: str
    reason_code: str
    reason_detail: str
    raw_payload: str


@dataclass
class TransformResult:
    leads: List[Dict[str, Any]]
    lead_id_map: Dict[str, str]
    activities: List[Dict[str, Any]]
    opportunities: List[Dict[str, Any]]
    orders: List[Dict[str, Any]]
    tickets: List[Dict[str, Any]]
    rejects: List[RejectRecord] = field(default_factory=list)
    metrics: Dict[str, int] = field(default_factory=dict)


def parse_date(raw_value: str) -> Optional[date]:
    """Parse mixed CRM date formats into a date object, or return None if invalid."""
    text = (raw_value or "").strip()
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(raw_value: str) -> Optional[float]:
    """Parse currency strings such as '$60,000' or '5000' into a non-negative float."""
    text = (raw_value or "").strip()
    if not text:
        return None
    cleaned = text.replace("$", "").replace(",", "").replace(" ", "")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if value < 0:
        return None
    return round(value, 2)


def parse_int(raw_value: str) -> Optional[int]:
    """Parse positive integer fields such as company_size; blank becomes None."""
    text = (raw_value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        value = int(float(text))
    except ValueError:
        return None
    return value if value >= 0 else None


def normalize_email(raw_value: str) -> Tuple[Optional[str], Optional[str]]:
    """Trim/lowercase email and validate syntax. Returns (normalized_email, error_code)."""
    text = (raw_value or "").strip().lower()
    if not text:
        return None, "MISSING_EMAIL"
    if ".." in text or not EMAIL_REGEX.match(text):
        return None, "INVALID_EMAIL"
    return text, None


def normalize_phone(raw_value: str) -> Tuple[Optional[str], bool]:
    """Clean phone number; treat placeholders like '12345' (<7 digits) as None."""
    text = (raw_value or "").strip()
    if not text:
        return None, False
    digits = re.sub(r"\D", "", text)
    if len(digits) < 7 or digits in {"1234567", "0000000", "1234567890"}:
        return None, False
    return text, True


def normalize_name(raw_value: str) -> str:
    """Trim and Title-case names while preserving internal hyphens."""
    text = " ".join((raw_value or "").strip().split())
    if not text:
        return ""
    return text.title()


def normalize_country(raw_value: str, country_map: Dict[str, str]) -> Optional[str]:
    """Standardize country names and codes via lookup map."""
    text = " ".join((raw_value or "").strip().split())
    if not text:
        return None
    key = text.lower()
    return country_map.get(key, text.title())


def normalize_enum(raw_value: str, lookup: Dict[str, str], default: Optional[str] = None) -> Optional[str]:
    text = " ".join((raw_value or "").strip().split()).lower()
    if not text:
        return default
    return lookup.get(text, default)


def _add_reject(
    rejects: List[RejectRecord],
    source_file: str,
    record_id: str,
    reason_code: str,
    reason_detail: str,
    row: Dict[str, Any],
) -> None:
    rejects.append(
        RejectRecord(
            source_file=source_file,
            record_id=record_id or "<missing_id>",
            reason_code=reason_code,
            reason_detail=reason_detail,
            raw_payload=json.dumps(row, ensure_ascii=False),
        )
    )


def _choose_survivor(
    group: List[Dict[str, Any]],
    lead_ids_with_orders: set,
    lead_ids_with_opps: set,
) -> Dict[str, Any]:
    """Pick canonical survivor: has order > has opportunity > earliest created_date > smallest lead_id."""
    return min(
        group,
        key=lambda r: (
            0 if r["lead_id"] in lead_ids_with_orders else 1,
            0 if r["lead_id"] in lead_ids_with_opps else 1,
            r["created_date"],
            r["lead_id"],
        ),
    )


def _merge_lead_group(
    group: List[Dict[str, Any]],
    survivor: Dict[str, Any],
    status_rank: Dict[str, int],
) -> Dict[str, Any]:
    """Merge duplicate leads into one golden record, backfilling missing attributes."""
    merged = dict(survivor)
    # Sort duplicates newest-first so backfill prefers freshest non-null metadata
    others_newest_first = sorted(
        [r for r in group if r["lead_id"] != survivor["lead_id"]],
        key=lambda r: (r["created_date"], r["lead_id"]),
        reverse=True,
    )

    backfill_fields = ("first_name", "last_name", "phone", "company", "company_size", "industry", "country", "source", "owner")
    for field_name in backfill_fields:
        if merged.get(field_name) in (None, ""):
            for candidate in others_newest_first:
                if candidate.get(field_name) not in (None, ""):
                    merged[field_name] = candidate[field_name]
                    if field_name == "phone":
                        merged["has_valid_phone"] = candidate["has_valid_phone"]
                    break

    # Keep earliest created_date across all duplicates for accurate lead age
    merged["created_date"] = min(r["created_date"] for r in group)

    # Keep furthest funnel status (unless any record is Converted, which wins)
    statuses = [r["lead_status"] for r in group if r.get("lead_status")]
    if statuses:
        merged["lead_status"] = max(statuses, key=lambda s: status_rank.get(s, 0))

    merged["merged_duplicate_count"] = len(group) - 1
    return merged


def transform_all(
    raw_data: Dict[str, List[Dict[str, str]]],
    as_of_date: date,
    rules: Dict[str, Any],
) -> TransformResult:
    """Clean, validate, quarantine, deduplicate leads, and re-attach all child records."""
    rejects: List[RejectRecord] = []
    country_map: Dict[str, str] = rules.get("country_map", {})
    status_rank: Dict[str, int] = rules.get("lead_status_rank", {})

    # Pre-scan raw orders and opportunities so survivorship prefers leads with commercial history
    raw_order_lead_ids = {(r.get("lead_id") or "").strip() for r in raw_data["orders"] if (r.get("lead_id") or "").strip()}
    raw_opp_lead_ids = {(r.get("lead_id") or "").strip() for r in raw_data["opportunities"] if (r.get("lead_id") or "").strip()}

    # 1. Clean & validate leads
    cleaned_leads: List[Dict[str, Any]] = []
    seen_lead_ids = set()
    for row in raw_data["leads"]:
        lead_id = (row.get("lead_id") or "").strip()
        if not lead_id:
            _add_reject(rejects, "leads.csv", "", "MISSING_LEAD_ID", "lead_id is blank", row)
            continue
        if lead_id in seen_lead_ids:
            _add_reject(rejects, "leads.csv", lead_id, "DUPLICATE_LEAD_ID", f"Duplicate lead_id {lead_id}", row)
            continue
        seen_lead_ids.add(lead_id)

        email, email_err = normalize_email(row.get("email", ""))
        if email_err:
            _add_reject(
                rejects,
                "leads.csv",
                lead_id,
                email_err,
                f"Email '{row.get('email', '')}' failed validation",
                row,
            )
            continue

        created_dt = parse_date(row.get("created_date", ""))
        if created_dt is None:
            _add_reject(
                rejects,
                "leads.csv",
                lead_id,
                "INVALID_DATE",
                f"Unparseable created_date '{row.get('created_date', '')}'",
                row,
            )
            continue

        phone, has_valid_phone = normalize_phone(row.get("phone", ""))
        lead_status = normalize_enum(row.get("lead_status", ""), VALID_LEAD_STATUSES, default="New")

        cleaned_leads.append(
            {
                "lead_id": lead_id,
                "first_name": normalize_name(row.get("first_name", "")),
                "last_name": normalize_name(row.get("last_name", "")),
                "email": email,
                "phone": phone,
                "has_valid_phone": has_valid_phone,
                "company": (row.get("company") or "").strip() or None,
                "company_size": parse_int(row.get("company_size", "")),
                "industry": (row.get("industry") or "").strip() or None,
                "country": normalize_country(row.get("country", ""), country_map),
                "source": (row.get("source") or "").strip() or "Unknown",
                "lead_status": lead_status,
                "created_date": created_dt.isoformat(),
                "owner": (row.get("owner") or "").strip() or None,
            }
        )

    # 2. Deduplicate leads by normalized email & build lead_id_map
    email_groups: Dict[str, List[Dict[str, Any]]] = {}
    for lead in cleaned_leads:
        email_groups.setdefault(lead["email"], []).append(lead)

    canonical_leads: List[Dict[str, Any]] = []
    lead_id_map: Dict[str, str] = {}
    duplicate_leads_merged = 0

    for _, group in sorted(email_groups.items()):
        survivor = _choose_survivor(group, raw_order_lead_ids, raw_opp_lead_ids)
        golden = _merge_lead_group(group, survivor, status_rank)
        canonical_leads.append(golden)
        for member in group:
            lead_id_map[member["lead_id"]] = golden["lead_id"]
        if len(group) > 1:
            duplicate_leads_merged += len(group) - 1

    canonical_leads.sort(key=lambda r: r["lead_id"])
    logger.info(
        "TRANSFORM leads       : %d clean -> %d canonical (%d duplicates merged, %d quarantined)",
        len(cleaned_leads),
        len(canonical_leads),
        duplicate_leads_merged,
        sum(1 for r in rejects if r.source_file == "leads.csv"),
    )

    # 3. Clean & re-attach activities
    clean_activities: List[Dict[str, Any]] = []
    seen_activity_ids = set()
    for row in raw_data["activities"]:
        act_id = (row.get("activity_id") or "").strip()
        raw_lead_id = (row.get("lead_id") or "").strip()
        if not act_id:
            _add_reject(rejects, "activities.csv", "", "MISSING_ACTIVITY_ID", "activity_id is blank", row)
            continue
        if act_id in seen_activity_ids:
            _add_reject(
                rejects,
                "activities.csv",
                act_id,
                "DUPLICATE_ACTIVITY_ID",
                f"Duplicate activity_id {act_id}",
                row,
            )
            continue
        seen_activity_ids.add(act_id)

        act_date = parse_date(row.get("activity_date", ""))
        if act_date is None:
            _add_reject(
                rejects,
                "activities.csv",
                act_id,
                "INVALID_DATE",
                f"Unparseable activity_date '{row.get('activity_date', '')}'",
                row,
            )
            continue
        if act_date > as_of_date:
            _add_reject(
                rejects,
                "activities.csv",
                act_id,
                "FUTURE_ACTIVITY_DATE",
                f"activity_date {act_date.isoformat()} is after as_of_date {as_of_date.isoformat()}",
                row,
            )
            continue

        canonical_lead_id = lead_id_map.get(raw_lead_id)
        if not canonical_lead_id:
            _add_reject(
                rejects,
                "activities.csv",
                act_id,
                "ORPHAN_LEAD_ID",
                f"lead_id '{raw_lead_id}' does not match any clean lead",
                row,
            )
            continue

        clean_activities.append(
            {
                "activity_id": act_id,
                "lead_id": canonical_lead_id,
                "original_lead_id": raw_lead_id,
                "activity_type": (row.get("activity_type") or "").strip().lower(),
                "activity_date": act_date.isoformat(),
            }
        )

    logger.info(
        "TRANSFORM activities  : %d clean (%d quarantined)",
        len(clean_activities),
        sum(1 for r in rejects if r.source_file == "activities.csv"),
    )

    # 4. Clean & re-attach opportunities
    clean_opportunities: List[Dict[str, Any]] = []
    seen_opp_ids = set()
    for row in raw_data["opportunities"]:
        opp_id = (row.get("opp_id") or "").strip()
        raw_lead_id = (row.get("lead_id") or "").strip()
        if not opp_id or opp_id in seen_opp_ids:
            _add_reject(rejects, "opportunities.csv", opp_id, "DUPLICATE_OR_MISSING_ID", "Invalid opp_id", row)
            continue
        seen_opp_ids.add(opp_id)

        amount = parse_amount(row.get("amount", ""))
        if amount is None:
            _add_reject(
                rejects,
                "opportunities.csv",
                opp_id,
                "INVALID_AMOUNT",
                f"Unparseable or negative amount '{row.get('amount', '')}'",
                row,
            )
            continue

        close_dt = parse_date(row.get("close_date", ""))
        if close_dt is None:
            _add_reject(
                rejects,
                "opportunities.csv",
                opp_id,
                "INVALID_DATE",
                f"Unparseable close_date '{row.get('close_date', '')}'",
                row,
            )
            continue

        canonical_lead_id = lead_id_map.get(raw_lead_id)
        if not canonical_lead_id:
            _add_reject(
                rejects,
                "opportunities.csv",
                opp_id,
                "ORPHAN_LEAD_ID",
                f"lead_id '{raw_lead_id}' does not match any clean lead",
                row,
            )
            continue

        stage = normalize_enum(row.get("stage", ""), VALID_OPP_STAGES)
        if not stage:
            _add_reject(
                rejects,
                "opportunities.csv",
                opp_id,
                "INVALID_STAGE",
                f"Unknown opportunity stage '{row.get('stage', '')}'",
                row,
            )
            continue

        clean_opportunities.append(
            {
                "opp_id": opp_id,
                "lead_id": canonical_lead_id,
                "original_lead_id": raw_lead_id,
                "stage": stage,
                "amount": amount,
                "close_date": close_dt.isoformat(),
            }
        )

    logger.info(
        "TRANSFORM opportunities: %d clean (%d quarantined)",
        len(clean_opportunities),
        sum(1 for r in rejects if r.source_file == "opportunities.csv"),
    )

    # 5. Clean & re-attach orders
    clean_orders: List[Dict[str, Any]] = []
    seen_order_ids = set()
    for row in raw_data["orders"]:
        order_id = (row.get("order_id") or "").strip()
        raw_lead_id = (row.get("lead_id") or "").strip()
        if not order_id or order_id in seen_order_ids:
            _add_reject(rejects, "orders.csv", order_id, "DUPLICATE_OR_MISSING_ID", "Invalid order_id", row)
            continue
        seen_order_ids.add(order_id)

        order_dt = parse_date(row.get("order_date", ""))
        contract_end_dt = parse_date(row.get("contract_end_date", ""))
        if order_dt is None or contract_end_dt is None:
            _add_reject(
                rejects,
                "orders.csv",
                order_id,
                "INVALID_DATE",
                f"Unparseable order_date '{row.get('order_date', '')}' or contract_end_date '{row.get('contract_end_date', '')}'",
                row,
            )
            continue

        amount = parse_amount(row.get("amount", ""))
        if amount is None:
            _add_reject(
                rejects,
                "orders.csv",
                order_id,
                "INVALID_AMOUNT",
                f"Unparseable or negative amount '{row.get('amount', '')}'",
                row,
            )
            continue

        canonical_lead_id = lead_id_map.get(raw_lead_id)
        if not canonical_lead_id:
            _add_reject(
                rejects,
                "orders.csv",
                order_id,
                "ORPHAN_LEAD_ID",
                f"lead_id '{raw_lead_id}' does not match any clean lead",
                row,
            )
            continue

        clean_orders.append(
            {
                "order_id": order_id,
                "lead_id": canonical_lead_id,
                "original_lead_id": raw_lead_id,
                "order_date": order_dt.isoformat(),
                "amount": amount,
                "contract_end_date": contract_end_dt.isoformat(),
            }
        )

    logger.info(
        "TRANSFORM orders      : %d clean (%d quarantined)",
        len(clean_orders),
        sum(1 for r in rejects if r.source_file == "orders.csv"),
    )

    # 6. Clean & re-attach tickets
    clean_tickets: List[Dict[str, Any]] = []
    seen_ticket_ids = set()
    for row in raw_data["tickets"]:
        ticket_id = (row.get("ticket_id") or "").strip()
        raw_lead_id = (row.get("lead_id") or "").strip()
        if not ticket_id or ticket_id in seen_ticket_ids:
            _add_reject(rejects, "tickets.csv", ticket_id, "DUPLICATE_OR_MISSING_ID", "Invalid ticket_id", row)
            continue
        seen_ticket_ids.add(ticket_id)

        opened_dt = parse_date(row.get("opened_date", ""))
        if opened_dt is None:
            _add_reject(
                rejects,
                "tickets.csv",
                ticket_id,
                "INVALID_DATE",
                f"Unparseable opened_date '{row.get('opened_date', '')}'",
                row,
            )
            continue

        status = normalize_enum(row.get("status", ""), VALID_TICKET_STATUSES)
        severity = normalize_enum(row.get("severity", ""), VALID_TICKET_SEVERITIES)
        if not status or not severity:
            _add_reject(
                rejects,
                "tickets.csv",
                ticket_id,
                "INVALID_ENUM",
                f"Invalid status '{row.get('status', '')}' or severity '{row.get('severity', '')}'",
                row,
            )
            continue

        canonical_lead_id = lead_id_map.get(raw_lead_id)
        if not canonical_lead_id:
            _add_reject(
                rejects,
                "tickets.csv",
                ticket_id,
                "ORPHAN_LEAD_ID",
                f"lead_id '{raw_lead_id}' does not match any clean lead",
                row,
            )
            continue

        clean_tickets.append(
            {
                "ticket_id": ticket_id,
                "lead_id": canonical_lead_id,
                "original_lead_id": raw_lead_id,
                "opened_date": opened_dt.isoformat(),
                "status": status,
                "severity": severity,
            }
        )

    logger.info(
        "TRANSFORM tickets     : %d clean (%d quarantined)",
        len(clean_tickets),
        sum(1 for r in rejects if r.source_file == "tickets.csv"),
    )

    metrics = {
        "raw_leads": len(raw_data["leads"]),
        "clean_leads_pre_dedup": len(cleaned_leads),
        "canonical_leads": len(canonical_leads),
        "duplicate_leads_merged": duplicate_leads_merged,
        "clean_activities": len(clean_activities),
        "clean_opportunities": len(clean_opportunities),
        "clean_orders": len(clean_orders),
        "clean_tickets": len(clean_tickets),
        "total_rejects": len(rejects),
    }

    return TransformResult(
        leads=canonical_leads,
        lead_id_map=lead_id_map,
        activities=clean_activities,
        opportunities=clean_opportunities,
        orders=clean_orders,
        tickets=clean_tickets,
        rejects=rejects,
        metrics=metrics,
    )
