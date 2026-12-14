"""Automated tests for cleaning, deduplication, scoring, routing precedence, and idempotency."""

from __future__ import annotations

import csv
import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from src.pipeline import load_rules, run_pipeline
from src.rules import classify_and_route_leads, compute_lead_score
from src.transform import (
    normalize_country,
    normalize_email,
    normalize_phone,
    parse_amount,
    parse_date,
    transform_all,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RULES = load_rules(PROJECT_ROOT / "config" / "rules.json")
AS_OF = date(2026, 11, 16)


class TestCleaningLogic(unittest.TestCase):
    def test_parse_mixed_date_formats(self) -> None:
        self.assertEqual(parse_date("2026-11-16"), date(2026, 11, 16))
        self.assertEqual(parse_date("30/10/2027"), date(2027, 10, 30))
        self.assertEqual(parse_date("25-Dec-2026"), date(2026, 12, 25))
        self.assertIsNone(parse_date("not-a-date"))
        self.assertIsNone(parse_date(""))

    def test_parse_currency_amounts(self) -> None:
        self.assertEqual(parse_amount("5000"), 5000.0)
        self.assertEqual(parse_amount("$60,000"), 60000.0)
        self.assertEqual(parse_amount(" $120,000.50 "), 120000.5)
        self.assertIsNone(parse_amount("-500"))
        self.assertIsNone(parse_amount("N/A"))

    def test_email_normalization_and_validation(self) -> None:
        email, err = normalize_email("  HANA.PATEL@EXAMPLE.COM ")
        self.assertEqual(email, "hana.patel@example.com")
        self.assertIsNone(err)

        self.assertEqual(normalize_email(""), (None, "MISSING_EMAIL"))
        self.assertEqual(normalize_email("john.doe@@mail.com"), (None, "INVALID_EMAIL"))
        self.assertEqual(normalize_email("no-at-sign.com"), (None, "INVALID_EMAIL"))

    def test_phone_placeholder_handling(self) -> None:
        self.assertEqual(normalize_phone("12345"), (None, False))
        self.assertEqual(normalize_phone(""), (None, False))
        self.assertEqual(normalize_phone("+91 9834347841"), ("+91 9834347841", True))

    def test_country_standardization(self) -> None:
        cmap = RULES["country_map"]
        self.assertEqual(normalize_country("USA", cmap), "United States")
        self.assertEqual(normalize_country("US", cmap), "United States")
        self.assertEqual(normalize_country("india", cmap), "India")
        self.assertEqual(normalize_country("IN", cmap), "India")
        self.assertEqual(normalize_country("UK", cmap), "United Kingdom")


class TestDedupAndQuarantine(unittest.TestCase):
    def test_dedup_reattaches_children_and_quarantines_bad_rows(self) -> None:
        raw = {
            "leads": [
                {
                    "lead_id": "L001",
                    "first_name": "emma",
                    "last_name": "roy",
                    "email": "emma@example.com",
                    "phone": "12345",
                    "company": "Zen Co",
                    "company_size": "",
                    "industry": "Tech",
                    "country": "US",
                    "source": "Website",
                    "lead_status": "new",
                    "created_date": "2026-05-01",
                    "owner": "",
                },
                {
                    "lead_id": "L002",
                    "first_name": "Emma",
                    "last_name": "Roy",
                    "email": " EMMA@EXAMPLE.COM ",
                    "phone": "+1 415 555 0199",
                    "company": "Zen Co",
                    "company_size": "300",
                    "industry": "Tech",
                    "country": "United States",
                    "source": "Website",
                    "lead_status": "Qualified",
                    "created_date": "2026-06-01",
                    "owner": "a.rao",
                },
                {
                    "lead_id": "L800",
                    "first_name": "Bad",
                    "last_name": "Email",
                    "email": "bad@@example.com",
                    "phone": "",
                    "company": "",
                    "company_size": "",
                    "industry": "",
                    "country": "",
                    "source": "Website",
                    "lead_status": "New",
                    "created_date": "2026-06-01",
                    "owner": "",
                },
            ],
            "activities": [
                {"activity_id": "A1", "lead_id": "L002", "activity_type": "demo_request", "activity_date": "2026-11-10"},
                {"activity_id": "A1", "lead_id": "L002", "activity_type": "demo_request", "activity_date": "2026-11-10"},
                {"activity_id": "A2", "lead_id": "L001", "activity_type": "web_visit", "activity_date": "2026-12-20"},
            ],
            "opportunities": [],
            "orders": [
                {"order_id": "O1", "lead_id": "L002", "order_date": "2026-10-01", "amount": "$24,000", "contract_end_date": "2027-10-01"}
            ],
            "tickets": [
                {"ticket_id": "T1", "lead_id": "L001", "opened_date": "01/11/2026", "status": "Open", "severity": "Low"}
            ],
        }

        res = transform_all(raw, as_of_date=AS_OF, rules=RULES)
        self.assertEqual(len(res.leads), 1)
        # L002 has an order so it is chosen as canonical survivor; earliest created_date & metadata merged
        survivor = res.leads[0]
        self.assertEqual(survivor["lead_id"], "L002")
        self.assertEqual(survivor["created_date"], "2026-05-01")
        self.assertEqual(survivor["company_size"], 300)
        self.assertEqual(survivor["owner"], "a.rao")

        # Child ticket on L001 remapped to L002
        self.assertEqual(res.tickets[0]["lead_id"], "L002")

        # Quarantine reasons captured cleanly
        reason_codes = {r.reason_code for r in res.rejects}
        self.assertIn("INVALID_EMAIL", reason_codes)
        self.assertIn("DUPLICATE_ACTIVITY_ID", reason_codes)
        self.assertIn("FUTURE_ACTIVITY_DATE", reason_codes)


class TestScoringAndRoutingPrecedence(unittest.TestCase):
    def _base_lead(self, lead_id: str, **overrides) -> dict:
        lead = {
            "lead_id": lead_id,
            "first_name": "Test",
            "last_name": "User",
            "email": f"{lead_id.lower()}@example.com",
            "phone": None,
            "has_valid_phone": False,
            "company": "Acme",
            "company_size": 50,
            "industry": "Tech",
            "country": "India",
            "source": "Website",
            "lead_status": "New",
            "created_date": "2026-11-01",
            "owner": None,
            "merged_duplicate_count": 0,
        }
        lead.update(overrides)
        return lead

    def test_lead_score_recency_decay(self) -> None:
        acts = [
            {"activity_id": "A1", "lead_id": "L1", "activity_type": "demo_request", "activity_date": "2026-11-10"},  # 30 * 1.0
            {"activity_id": "A2", "lead_id": "L1", "activity_type": "meeting", "activity_date": "2026-09-20"},       # 25 * 0.5 = 12.5
            {"activity_id": "A3", "lead_id": "L1", "activity_type": "call", "activity_date": "2026-05-01"},          # 15 * 0.25 = 3.75
        ]
        self.assertEqual(compute_lead_score(acts, AS_OF, RULES["scoring"]), 46.25)

    def test_service_overrides_renewal_window(self) -> None:
        leads = [self._base_lead("L1")]
        orders = [{"order_id": "O1", "lead_id": "L1", "order_date": "2025-12-01", "amount": 50000.0, "contract_end_date": "2026-12-01"}]
        tickets = [{"ticket_id": "T1", "lead_id": "L1", "opened_date": "2026-11-12", "status": "Escalated", "severity": "High"}]

        routed = classify_and_route_leads(leads, [], [], orders, tickets, AS_OF, RULES)
        self.assertEqual(routed[0]["lifecycle_stage"], "Customer - At Risk")
        self.assertEqual(routed[0]["assigned_team"], "Service")
        self.assertEqual(routed[0]["priority"], "P1")

    def test_renewal_churn_onboarding_active_stages(self) -> None:
        leads = [
            self._base_lead("L_REN"),
            self._base_lead("L_CHURN"),
            self._base_lead("L_ONB"),
            self._base_lead("L_ACT"),
        ]
        orders = [
            {"order_id": "O1", "lead_id": "L_REN", "order_date": "2025-12-10", "amount": 10000.0, "contract_end_date": "2026-12-10"},
            {"order_id": "O2", "lead_id": "L_CHURN", "order_date": "2025-09-01", "amount": 10000.0, "contract_end_date": "2026-09-01"},
            {"order_id": "O3", "lead_id": "L_ONB", "order_date": "2026-11-01", "amount": 10000.0, "contract_end_date": "2027-11-01"},
            {"order_id": "O4", "lead_id": "L_ACT", "order_date": "2026-06-01", "amount": 10000.0, "contract_end_date": "2027-06-01"},
        ]
        routed = {r["lead_id"]: r for r in classify_and_route_leads(leads, [], [], orders, [], AS_OF, RULES)}
        self.assertEqual(routed["L_REN"]["assigned_team"], "Renewals")
        self.assertEqual(routed["L_REN"]["priority"], "P1")
        self.assertEqual(routed["L_CHURN"]["assigned_team"], "Win-back")
        self.assertEqual(routed["L_ONB"]["assigned_team"], "Customer Success (Onboarding)")
        self.assertEqual(routed["L_ACT"]["assigned_team"], "Account Management")

    def test_prospect_routing_enterprise_vs_inside_and_dormant(self) -> None:
        leads = [
            self._base_lead("L_ENT_OPP", company_size=50),
            self._base_lead("L_SMB_SQL", company_size=40, lead_status="Qualified"),
            self._base_lead("L_DORM", created_date="2026-01-01"),
            self._base_lead("L_DISQ", lead_status="Disqualified"),
        ]
        opps = [{"opp_id": "P1", "lead_id": "L_ENT_OPP", "stage": "Proposal", "amount": 80000.0, "close_date": "2026-12-15"}]
        routed = {r["lead_id"]: r for r in classify_and_route_leads(leads, [], opps, [], [], AS_OF, RULES)}
        self.assertEqual(routed["L_ENT_OPP"]["assigned_team"], "Enterprise Sales")
        self.assertEqual(routed["L_SMB_SQL"]["assigned_team"], "Inside Sales")
        self.assertEqual(routed["L_DORM"]["lifecycle_stage"], "Dormant")
        self.assertEqual(routed["L_DORM"]["assigned_team"], "Reactivation")
        self.assertEqual(routed["L_DISQ"]["lifecycle_stage"], "Disqualified")


class TestPipelineIdempotency(unittest.TestCase):
    def test_rerunning_pipeline_does_not_duplicate_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_dir = tmp_path / "raw"
            raw_dir.mkdir()
            out_dir = tmp_path / "out"
            db_path = out_dir / "warehouse.db"

            files = {
                "leads.csv": [
                    ["lead_id", "first_name", "last_name", "email", "phone", "company", "company_size", "industry", "country", "source", "lead_status", "created_date", "owner"],
                    ["L1", "Asha", "Mehta", "asha@acme.com", "+91 9876543210", "Acme", "300", "SaaS", "India", "Referral", "Qualified", "2026-10-01", "a.rao"],
                ],
                "activities.csv": [
                    ["activity_id", "lead_id", "activity_type", "activity_date"],
                    ["A1", "L1", "demo_request", "2026-11-12"],
                ],
                "opportunities.csv": [["opp_id", "lead_id", "stage", "amount", "close_date"]],
                "orders.csv": [["order_id", "lead_id", "order_date", "amount", "contract_end_date"]],
                "tickets.csv": [["ticket_id", "lead_id", "opened_date", "status", "severity"]],
            }
            for fname, rows in files.items():
                with (raw_dir / fname).open("w", encoding="utf-8", newline="") as handle:
                    csv.writer(handle).writerows(rows)

            run_pipeline(AS_OF, raw_dir, db_path, out_dir, PROJECT_ROOT / "config" / "rules.json")
            run_pipeline(AS_OF, raw_dir, db_path, out_dir, PROJECT_ROOT / "config" / "rules.json")

            conn = sqlite3.connect(db_path)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM lead_routing").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM lead_lifecycle_history").fetchone()[0], 1)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
