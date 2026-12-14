"""Run the warehouse analytics SQL and print each result as a table."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path
from typing import Iterator


def _statements(sql: str) -> Iterator[str]:
    pending = ""
    for line in sql.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            if pending.strip():
                yield pending
            pending = ""


def _print_result(cursor: sqlite3.Cursor) -> None:
    if cursor.description is None:
        return

    headers = [column[0] for column in cursor.description]
    rows = [
        ["" if value is None else str(value) for value in row]
        for row in cursor.fetchall()
    ]
    widths = [
        max(len(header), *(len(row[index]) for row in rows))
        for index, header in enumerate(headers)
    ]

    print(" | ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(" | ".join(value.ljust(widths[index]) for index, value in enumerate(row)))
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run CRM warehouse analytics queries.")
    parser.add_argument("--db-path", type=Path, default=Path("output/crm_warehouse.db"))
    parser.add_argument("--sql-path", type=Path, default=Path("sql/analytics.sql"))
    args = parser.parse_args()

    sql = args.sql_path.read_text(encoding="utf-8")
    with sqlite3.connect(args.db_path) as connection:
        for statement in _statements(sql):
            _print_result(connection.execute(statement))


if __name__ == "__main__":
    main()
