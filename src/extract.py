"""Extract stage: load raw CRM CSV files with UTF-8 handling and row-count logging."""

from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Dict, List

logger = logging.getLogger(__name__)

EXPECTED_FILES = {
    "leads": "leads.csv",
    "activities": "activities.csv",
    "opportunities": "opportunities.csv",
    "orders": "orders.csv",
    "tickets": "tickets.csv",
}


def read_csv_file(path: Path) -> List[Dict[str, str]]:
    """Read a UTF-8 CSV file into a list of dictionaries preserving raw text."""
    if not path.exists():
        raise FileNotFoundError(f"Required input CSV not found: {path}")

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = []
        for row in reader:
            cleaned = {
                (k.strip() if k is not None else ""): (v if v is not None else "")
                for k, v in row.items()
            }
            rows.append(cleaned)
    return rows


def extract_all(raw_dir: Path) -> Dict[str, List[Dict[str, str]]]:
    """Extract all five CRM CSV files and log raw row counts."""
    extracted: Dict[str, List[Dict[str, str]]] = {}
    for entity, filename in EXPECTED_FILES.items():
        path = raw_dir / filename
        rows = read_csv_file(path)
        extracted[entity] = rows
        logger.info("EXTRACT %-14s: %d raw rows from %s", entity, len(rows), filename)
    return extracted
