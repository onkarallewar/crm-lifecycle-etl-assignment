# Engineering Decisions, Trade-Offs & Production Operations

## 1. Data Quality & Deduplication Decisions
- **Email as person identifier:** Leads with blank (`MISSING_EMAIL`, 5 rows) or syntactically invalid emails (`INVALID_EMAIL`, 4 rows) are quarantined to `output/rejects.csv` and the `rejects` table. Nothing is dropped silently.
- **Phone placeholders are nulled, not quarantined:** 82 leads have blank phones and 66 use `"12345"`. Because email is the primary contact and matching key, invalid phones (`<7` digits or placeholder sequences) are standardized to `NULL` with `has_valid_phone = 0` rather than discarding valid leads.
- **Deterministic lead survivorship & child re-attachment:** When multiple `leads.csv` rows share a normalized email (10 duplicate groups), the canonical survivor is chosen by: (1) has orders, (2) has opportunities, (3) earliest `created_date`, (4) smallest `lead_id`. Blank metadata (`phone`, `company`, `company_size`, `industry`, `country`, `owner`) is backfilled from the newest duplicate, `created_date` keeps the earliest capture date, and `lead_id_map` remaps all child `activities`, `opportunities`, `orders`, and `tickets` to the canonical `lead_id`.
- **Orphan & future records quarantined explicitly:**
  - `activities.csv`: 6 duplicate `activity_id` rows (`DUPLICATE_ACTIVITY_ID`), 4 dates after `2026-11-16` (`FUTURE_ACTIVITY_DATE`), and 11 orphan rows (`ORPHAN_LEAD_ID`: 5 pointing to quarantined `L8000`–`L8004` and 6 pointing to non-existent `L7771`–`L7776`).
  - `orders.csv` (2 rows) and `tickets.csv` (1 row) referencing non-existent `L7771`–`L7773` are quarantined as `ORPHAN_LEAD_ID`.
- **Mixed dates & currency:** All 3 date formats (`YYYY-MM-DD`, `DD/MM/YYYY`, `DD-Mon-YYYY`) normalize to ISO `YYYY-MM-DD`; currency strings (`"$60,000"`) strip `$` and commas into numeric values.

## 2. Architecture & Trade-Offs
- **Zero-dependency Python 3 + SQLite:** Keeps setup to one command with no external DB server or package conflicts while enforcing relational schemas, foreign keys, and atomic transactions.
- **Config-driven rules (`config/rules.json`):** Scoring weights, recency tiers, country mappings, and routing thresholds live outside code so business changes don't require code edits.
- **Strict idempotency:** Re-running for the same `as_of_date` and `rule_version` executes inside a single SQLite transaction, atomically refreshing current-state tables, upserting `lead_lifecycle_history` on `(as_of_date, lead_id, rule_version)`, and overwriting `output/queues/*.csv` and `output/rejects.csv`.

## 3. Production Operations (Part D)

### Nightly Orchestration
- Schedule via **Apache Airflow**, **Prefect**, or **GitHub Actions / cron** at 02:00 UTC after CRM extracts land in cloud object storage (e.g., S3/GCS) partitioned by `dt=YYYY-MM-DD`.
- Pass `--as-of-date {{ ds }}` explicitly from the scheduler so backfills and retries are 100% deterministic.
- Persist each run's summary metrics into `pipeline_runs` and push structured logs to centralized monitoring (e.g., Cloud Logging / Datadog).

### Detecting a Bad Run (Automated Circuit Breakers)
Before publishing team queues to downstream CRM tools, run post-transform data quality gates that **fail the DAG and alert Slack/PagerDuty** if violated:
1. **Zero-row / volume drop guard:** Any input file has 0 rows, or canonical lead count drops >15% compared to the 7-day rolling median.
2. **Reject-rate spike:** Quarantine rate exceeds a threshold (e.g., >10% of leads or >5% of orders/tickets), signaling an upstream schema or export regression.
3. **Referential & routing completeness:** Every canonical lead must map to exactly 1 stage and 1 team (`COUNT(leads) == COUNT(lead_routing)`), and no team queue may silently disappear if historically populated.
4. **Freshness check:** Max `activity_date` or `order_date` hasn't stalled for >48 hours.

### Handling a Rule Change Without Rewriting History
Suppose leadership raises the SQL threshold from **60 to 70** on `2026-11-17`:
1. **Version the rule config:** Create a new config version (`"rule_version": "v1.1.0"`, `"sql_score": 70`) committed in Git.
2. **Preserve immutable daily snapshots:** `lead_lifecycle_history` is keyed by `(as_of_date, lead_id, rule_version)`. Past dates (`<= 2026-11-16`) remain untouched under `v1.0.0`, so historical funnel reports stay accurate to the rules that were actually active on those days.
3. **Shadow-run before cutover:** Run `v1.1.0` against `2026-11-16` in parallel—because `rule_version` is part of the composite key, analysts can immediately diff `v1.0.0` vs. `v1.1.0` (how many SQLs drop to MQL, impact on Inside/Enterprise Sales workload) before turning `v1.1.0` on for `2026-11-17` production queues.

## 4. What I Would Do With More Time
- **Incremental loading (CDC):** Track `updated_at` / row content hashes so only changed leads and child records are re-scored on multi-million-row datasets.
- **Secondary alert flags:** Add a `secondary_flags` column (e.g., `RENEWAL_AT_RISK`) so Renewals gets alerted when a renewal-window customer is routed to Service.
- **Fuzzy / domain-level deduplication:** Match same-person records across alias emails (e.g., `first.last@` vs `flast@` at the same company + phone) with a manual review queue.
- **Data quality dashboard:** Track daily reject trends and stage-transition funnels (`lead_lifecycle_history` day-over-day movement).
