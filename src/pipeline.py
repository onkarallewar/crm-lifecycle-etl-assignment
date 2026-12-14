"""CLI entry point for the CRM Lifecycle ETL pipeline."""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from pathlib import Path
from typing import Any, Dict

from src.extract import extract_all
from src.load import load_to_sqlite, write_outputs
from src.rules import classify_and_route_leads
from src.transform import transform_all

logger = logging.getLogger(__name__)


def load_rules(rules_path: Path) -> Dict[str, Any]:
    with rules_path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def run_pipeline(
    as_of_date: date,
    raw_dir: Path,
    db_path: Path,
    output_dir: Path,
    rules_path: Path,
) -> Dict[str, Any]:
    """Execute Extract -> Transform -> Rules -> Load end to end."""
    rules = load_rules(rules_path)
    rule_version = rules.get("rule_version", "v1.0.0")
    logger.info(
        "Starting CRM Lifecycle ETL (as_of_date=%s, rule_version=%s)",
        as_of_date.isoformat(),
        rule_version,
    )

    raw_data = extract_all(raw_dir)
    transformed = transform_all(raw_data, as_of_date=as_of_date, rules=rules)
    routed = classify_and_route_leads(
        leads=transformed.leads,
        activities=transformed.activities,
        opportunities=transformed.opportunities,
        orders=transformed.orders,
        tickets=transformed.tickets,
        as_of_date=as_of_date,
        rules=rules,
    )

    load_to_sqlite(
        db_path=db_path,
        transform_result=transformed,
        routed_leads=routed,
        as_of_date=as_of_date.isoformat(),
        rule_version=rule_version,
    )
    written_files = write_outputs(
        output_dir=output_dir,
        leads=transformed.leads,
        routed_leads=routed,
        rejects=transformed.rejects,
    )

    logger.info("Pipeline completed successfully.")
    return {
        "metrics": transformed.metrics,
        "routed_count": len(routed),
        "written_files": {k: str(v) for k, v in written_files.items()},
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the CRM Lifecycle ETL pipeline.")
    parser.add_argument(
        "--as-of-date",
        default="2026-11-16",
        help="Reference 'today' date in YYYY-MM-DD format (default: 2026-11-16).",
    )
    parser.add_argument("--raw-dir", default="data/raw", help="Directory containing raw CSV files.")
    parser.add_argument(
        "--db-path",
        default="output/crm_warehouse.db",
        help="Output SQLite warehouse path.",
    )
    parser.add_argument("--output-dir", default="output", help="Directory for team queues and rejects.csv.")
    parser.add_argument("--rules-path", default="config/rules.json", help="Path to rules JSON configuration.")
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
    )
    args = parse_args()
    run_pipeline(
        as_of_date=date.fromisoformat(args.as_of_date),
        raw_dir=Path(args.raw_dir),
        db_path=Path(args.db_path),
        output_dir=Path(args.output_dir),
        rules_path=Path(args.rules_path),
    )


if __name__ == "__main__":
    main()
