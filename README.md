# CRM Lifecycle ETL Pipeline

An idempotent, config-driven ETL pipeline that cleans raw CRM extracts, deduplicates leads while preserving child history, scores engagement, classifies every lead into a single lifecycle stage and owning team, loads a relational SQLite warehouse, exports prioritized per-team work queues, and generates executive analytics charts.

## Project Layout
```text
├── config/
│   └── rules.json              # Scoring weights, thresholds, country/status maps (v1.0.0)
├── data/raw/                   # Provided synthetic CRM CSV extracts
├── docs/
│   ├── lifecycle_design.md     # Part A: Stages, scoring, team ownership, precedence & assumptions
│   └── decisions.md            # Part D: Cleaning decisions, trade-offs, production ops & rule versioning
├── output/
│   ├── crm_warehouse.db        # SQLite relational warehouse (generated on run)
│   ├── rejects.csv             # Quarantined records with explicit reason codes
│   ├── queues/                 # One prioritized work-queue CSV per team
│   └── charts/                 # Auto-generated matplotlib visuals from SQLite warehouse
├── sql/
│   └── analytics.sql           # Part C: Five warehouse queries with verified results
├── src/
│   ├── extract.py              # UTF-8 CSV extraction & raw row-count logging
│   ├── transform.py            # Cleaning, validation, quarantine, dedup & child re-attachment
│   ├── rules.py                # Recency-weighted lead scoring & top-down routing engine
│   ├── load.py                 # Idempotent SQLite load, history snapshots & CSV queue exports
│   ├── pipeline.py             # CLI entry point (--as-of-date parameterized)
│   ├── run_analytics.py        # Run Part C analytics SQL with Python's built-in SQLite
│   └── visualize.py            # Optional visualization pipeline (matplotlib charts from SQLite)
├── tests/
│   └── test_pipeline.py        # Automated tests (cleaning, dedup, scoring, routing, idempotency)
└── requirements-viz.txt        # Optional dependency for chart generation (matplotlib)
```

## Quick Start
Requires **Python 3.9+**. The core ETL pipeline and tests use **only the Python standard library** (zero installs, no credentials required).

### 1. Run the ETL pipeline
```bash
python3 -m src.pipeline --as-of-date 2026-11-16
```
Re-running the same command is strictly **idempotent**—warehouse tables, daily snapshots, team queues, and `output/rejects.csv` remain identical with zero duplicates.

### 2. Run automated tests
```bash
python3 -m unittest discover -s tests -v
```
*(Also compatible with `pytest` if installed.)*

### 3. Run Part C SQL analytics
```powershell
python -m src.run_analytics
```
This uses Python's built-in SQLite support, so the `sqlite3` command-line program is not required.

### 4. Generate visualizations (optional)
```bash
pip install -r requirements-viz.txt
python3 -m src.visualize --db-path output/crm_warehouse.db --charts-dir output/charts
```

## Run Summary (`as_of_date = 2026-11-16`, `rule_version = v1.0.0`)
- **Leads:** 259 raw → 250 clean → **240 canonical leads** (10 duplicate email groups merged; 9 quarantined for missing/invalid email).
- **Child records:** 942 clean activities (21 quarantined), 99 clean opportunities (0 quarantined), 66 clean orders (2 orphan quarantined), 81 clean tickets (1 orphan quarantined).
- **Quarantine total:** **33 records** logged in `output/rejects.csv` and the `rejects` table with full reason codes and raw payloads.
- **Outputs:** 10 prioritized queue CSVs in `output/queues/` covering all 240 canonical leads.

## Visual Insights (`output/charts/`)

### Lifecycle Stage Distribution
![Lifecycle Stage Distribution](output/charts/01_lifecycle_stages.png)

### Team Workload by Priority Tier
![Team Workload by Priority](output/charts/02_team_workload_priority.png)

### Lead Source Quality (SQL-or-Better Share)
![Lead Source Quality](output/charts/03_lead_source_quality.png)

### 60-Day Renewal Window CLV & At-Risk High-Severity Tickets
![Renewal Window CLV and At-Risk Customers](output/charts/04_renewal_and_risk_clv.png)
