"""Load stage: idempotent SQLite warehouse load + per-team work-queue and rejects CSV export."""

from __future__ import annotations

import csv
import logging
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from src.transform import RejectRecord, TransformResult

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS leads (
    lead_id TEXT PRIMARY KEY,
    first_name TEXT,
    last_name TEXT,
    email TEXT NOT NULL UNIQUE,
    phone TEXT,
    has_valid_phone INTEGER NOT NULL,
    company TEXT,
    company_size INTEGER,
    industry TEXT,
    country TEXT,
    source TEXT,
    lead_status TEXT,
    created_date TEXT NOT NULL,
    owner TEXT,
    merged_duplicate_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS lead_id_map (
    source_lead_id TEXT PRIMARY KEY,
    canonical_lead_id TEXT NOT NULL,
    FOREIGN KEY (canonical_lead_id) REFERENCES leads(lead_id)
);

CREATE TABLE IF NOT EXISTS activities (
    activity_id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL,
    original_lead_id TEXT NOT NULL,
    activity_type TEXT NOT NULL,
    activity_date TEXT NOT NULL,
    FOREIGN KEY (lead_id) REFERENCES leads(lead_id)
);

CREATE TABLE IF NOT EXISTS opportunities (
    opp_id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL,
    original_lead_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    amount REAL NOT NULL,
    close_date TEXT NOT NULL,
    FOREIGN KEY (lead_id) REFERENCES leads(lead_id)
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL,
    original_lead_id TEXT NOT NULL,
    order_date TEXT NOT NULL,
    amount REAL NOT NULL,
    contract_end_date TEXT NOT NULL,
    FOREIGN KEY (lead_id) REFERENCES leads(lead_id)
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL,
    original_lead_id TEXT NOT NULL,
    opened_date TEXT NOT NULL,
    status TEXT NOT NULL,
    severity TEXT NOT NULL,
    FOREIGN KEY (lead_id) REFERENCES leads(lead_id)
);

CREATE TABLE IF NOT EXISTS lead_routing (
    lead_id TEXT PRIMARY KEY,
    as_of_date TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    lead_score REAL NOT NULL,
    customer_ltv REAL NOT NULL,
    open_opp_value REAL NOT NULL,
    latest_contract_end_date TEXT,
    last_activity_date TEXT,
    lifecycle_stage TEXT NOT NULL,
    assigned_team TEXT NOT NULL,
    priority TEXT NOT NULL,
    routing_reason TEXT NOT NULL,
    FOREIGN KEY (lead_id) REFERENCES leads(lead_id)
);

-- Historical daily snapshot table (preserves stage history across rule/date changes)
CREATE TABLE IF NOT EXISTS lead_lifecycle_history (
    as_of_date TEXT NOT NULL,
    lead_id TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    lead_score REAL NOT NULL,
    lifecycle_stage TEXT NOT NULL,
    assigned_team TEXT NOT NULL,
    priority TEXT NOT NULL,
    routing_reason TEXT NOT NULL,
    PRIMARY KEY (as_of_date, lead_id, rule_version)
);

CREATE TABLE IF NOT EXISTS rejects (
    source_file TEXT NOT NULL,
    record_id TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    reason_detail TEXT NOT NULL,
    raw_payload TEXT NOT NULL,
    PRIMARY KEY (source_file, record_id, reason_code)
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    as_of_date TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    run_timestamp_utc TEXT NOT NULL,
    raw_leads INTEGER NOT NULL,
    canonical_leads INTEGER NOT NULL,
    duplicate_leads_merged INTEGER NOT NULL,
    total_rejects INTEGER NOT NULL,
    PRIMARY KEY (as_of_date, rule_version)
);
"""


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def load_to_sqlite(
    db_path: Path,
    transform_result: TransformResult,
    routed_leads: List[Dict[str, Any]],
    as_of_date: str,
    rule_version: str,
) -> None:
    """Idempotently load cleaned tables, routing, snapshots, and rejects into SQLite."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF;")
        conn.executescript(SCHEMA_SQL)

        with conn:
            # Replace current-state snapshot tables atomically for strict idempotency
            for table in ("lead_routing", "tickets", "orders", "opportunities", "activities", "lead_id_map", "leads", "rejects"):
                conn.execute(f"DELETE FROM {table};")

            conn.executemany(
                """
                INSERT INTO leads (
                    lead_id, first_name, last_name, email, phone, has_valid_phone,
                    company, company_size, industry, country, source, lead_status,
                    created_date, owner, merged_duplicate_count
                ) VALUES (
                    :lead_id, :first_name, :last_name, :email, :phone, :has_valid_phone,
                    :company, :company_size, :industry, :country, :source, :lead_status,
                    :created_date, :owner, :merged_duplicate_count
                )
                """,
                [
                    {**lead, "has_valid_phone": int(bool(lead["has_valid_phone"]))}
                    for lead in transform_result.leads
                ],
            )

            conn.executemany(
                "INSERT INTO lead_id_map (source_lead_id, canonical_lead_id) VALUES (?, ?)",
                list(transform_result.lead_id_map.items()),
            )

            conn.executemany(
                """
                INSERT INTO activities (activity_id, lead_id, original_lead_id, activity_type, activity_date)
                VALUES (:activity_id, :lead_id, :original_lead_id, :activity_type, :activity_date)
                """,
                transform_result.activities,
            )

            conn.executemany(
                """
                INSERT INTO opportunities (opp_id, lead_id, original_lead_id, stage, amount, close_date)
                VALUES (:opp_id, :lead_id, :original_lead_id, :stage, :amount, :close_date)
                """,
                transform_result.opportunities,
            )

            conn.executemany(
                """
                INSERT INTO orders (order_id, lead_id, original_lead_id, order_date, amount, contract_end_date)
                VALUES (:order_id, :lead_id, :original_lead_id, :order_date, :amount, :contract_end_date)
                """,
                transform_result.orders,
            )

            conn.executemany(
                """
                INSERT INTO tickets (ticket_id, lead_id, original_lead_id, opened_date, status, severity)
                VALUES (:ticket_id, :lead_id, :original_lead_id, :opened_date, :status, :severity)
                """,
                transform_result.tickets,
            )

            conn.executemany(
                """
                INSERT INTO lead_routing (
                    lead_id, as_of_date, rule_version, lead_score, customer_ltv, open_opp_value,
                    latest_contract_end_date, last_activity_date, lifecycle_stage, assigned_team,
                    priority, routing_reason
                ) VALUES (
                    :lead_id, :as_of_date, :rule_version, :lead_score, :customer_ltv, :open_opp_value,
                    :latest_contract_end_date, :last_activity_date, :lifecycle_stage, :assigned_team,
                    :priority, :routing_reason
                )
                """,
                routed_leads,
            )

            # Idempotent snapshot upsert for (as_of_date, rule_version)
            conn.execute(
                "DELETE FROM lead_lifecycle_history WHERE as_of_date = ? AND rule_version = ?;",
                (as_of_date, rule_version),
            )
            conn.executemany(
                """
                INSERT INTO lead_lifecycle_history (
                    as_of_date, lead_id, rule_version, lead_score, lifecycle_stage,
                    assigned_team, priority, routing_reason
                ) VALUES (
                    :as_of_date, :lead_id, :rule_version, :lead_score, :lifecycle_stage,
                    :assigned_team, :priority, :routing_reason
                )
                """,
                routed_leads,
            )

            conn.executemany(
                """
                INSERT OR REPLACE INTO rejects (source_file, record_id, reason_code, reason_detail, raw_payload)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (r.source_file, r.record_id, r.reason_code, r.reason_detail, r.raw_payload)
                    for r in transform_result.rejects
                ],
            )

            conn.execute(
                """
                INSERT OR REPLACE INTO pipeline_runs (
                    as_of_date, rule_version, run_timestamp_utc,
                    raw_leads, canonical_leads, duplicate_leads_merged, total_rejects
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    as_of_date,
                    rule_version,
                    datetime.now(timezone.utc).isoformat(),
                    transform_result.metrics["raw_leads"],
                    transform_result.metrics["canonical_leads"],
                    transform_result.metrics["duplicate_leads_merged"],
                    transform_result.metrics["total_rejects"],
                ),
            )

        conn.execute("PRAGMA foreign_keys = ON;")
        logger.info("LOAD SQLite           : loaded warehouse cleanly to %s", db_path)
    finally:
        conn.close()


def write_outputs(
    output_dir: Path,
    leads: List[Dict[str, Any]],
    routed_leads: List[Dict[str, Any]],
    rejects: List[RejectRecord],
) -> Dict[str, Path]:
    """Write per-team work-queue CSV files and output/rejects.csv."""
    queues_dir = output_dir / "queues"
    queues_dir.mkdir(parents=True, exist_ok=True)

    # Clear stale queue CSVs so re-runs are strictly idempotent
    for existing in queues_dir.glob("*.csv"):
        existing.unlink()

    lead_by_id = {lead["lead_id"]: lead for lead in leads}
    by_team: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for route in routed_leads:
        lead = lead_by_id[route["lead_id"]]
        by_team[route["assigned_team"]].append(
            {
                "priority": route["priority"],
                "lead_id": lead["lead_id"],
                "first_name": lead["first_name"],
                "last_name": lead["last_name"],
                "email": lead["email"],
                "phone": lead["phone"] or "",
                "company": lead["company"] or "",
                "company_size": lead["company_size"] if lead["company_size"] is not None else "",
                "country": lead["country"] or "",
                "owner": lead["owner"] or "",
                "lifecycle_stage": route["lifecycle_stage"],
                "assigned_team": route["assigned_team"],
                "lead_score": route["lead_score"],
                "customer_ltv": route["customer_ltv"],
                "open_opp_value": route["open_opp_value"],
                "latest_contract_end_date": route["latest_contract_end_date"] or "",
                "routing_reason": route["routing_reason"],
            }
        )

    queue_columns = [
        "priority",
        "lead_id",
        "first_name",
        "last_name",
        "email",
        "phone",
        "company",
        "company_size",
        "country",
        "owner",
        "lifecycle_stage",
        "assigned_team",
        "lead_score",
        "customer_ltv",
        "open_opp_value",
        "latest_contract_end_date",
        "routing_reason",
    ]

    written_files: Dict[str, Path] = {}
    for team_name, rows in sorted(by_team.items()):
        rows.sort(
            key=lambda r: (
                r["priority"],
                -float(r["customer_ltv"]),
                -float(r["open_opp_value"]),
                -float(r["lead_score"]),
                r["lead_id"],
            )
        )
        queue_path = queues_dir / f"{_slugify(team_name)}.csv"
        with queue_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=queue_columns)
            writer.writeheader()
            writer.writerows(rows)
        written_files[team_name] = queue_path

    rejects_path = output_dir / "rejects.csv"
    with rejects_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["source_file", "record_id", "reason_code", "reason_detail", "raw_payload"],
        )
        writer.writeheader()
        for rec in rejects:
            writer.writerow(
                {
                    "source_file": rec.source_file,
                    "record_id": rec.record_id,
                    "reason_code": rec.reason_code,
                    "reason_detail": rec.reason_detail,
                    "raw_payload": rec.raw_payload,
                }
            )
    written_files["rejects"] = rejects_path
    logger.info(
        "LOAD CSV outputs      : wrote %d team queues to %s and %d rejects to %s",
        len(by_team),
        queues_dir,
        len(rejects),
        rejects_path,
    )
    return written_files
