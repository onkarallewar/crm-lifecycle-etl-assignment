-- ============================================================================
-- Part C: CRM Lifecycle Warehouse Analytics (as_of_date = 2026-11-16)
-- Database: output/crm_warehouse.db (SQLite)
-- Run with: sqlite3 -header -column output/crm_warehouse.db < sql/analytics.sql
-- ============================================================================

-- ----------------------------------------------------------------------------
-- Q1: How many leads sit in each lifecycle stage?
-- ----------------------------------------------------------------------------
SELECT
    lifecycle_stage,
    COUNT(*) AS lead_count
FROM lead_routing
GROUP BY lifecycle_stage
ORDER BY lead_count DESC, lifecycle_stage ASC;

/*
Results (as_of_date = 2026-11-16, 240 canonical leads):
lifecycle_stage            | lead_count
---------------------------|-----------
Subscriber                 | 70
SQL                        | 33
MQL                        | 24
Opportunity                | 23
Customer - Active          | 16
Customer - Churned         | 15
Customer - Onboarding      | 15
Disqualified               | 11
Dormant                    | 10
Customer - Renewal Window  | 9
Customer - At Risk         | 7
Lost                       | 7
Total                      | 240
*/

-- ----------------------------------------------------------------------------
-- Q2: What is the workload (lead count) per team and priority?
-- ----------------------------------------------------------------------------
SELECT
    assigned_team,
    priority,
    COUNT(*) AS lead_count
FROM lead_routing
GROUP BY assigned_team, priority
ORDER BY assigned_team ASC, priority ASC;

/*
Results:
assigned_team                  | priority | lead_count
-------------------------------|----------|-----------
Account Management             | P3       | 16
Customer Success (Onboarding)  | P2       | 15
Enterprise Sales               | P1       | 14
Enterprise Sales               | P2       | 9
Inside Sales                   | P1       | 3
Inside Sales                   | P2       | 11
Inside Sales                   | P3       | 19
Marketing Nurture              | P3       | 24
Marketing Nurture              | P4       | 70
Reactivation                   | P4       | 17
Renewals                       | P1       | 5
Renewals                       | P2       | 4
Service                        | P1       | 7
Suppression (Do Not Contact)   | P4       | 11
Win-back                       | P2       | 4
Win-back                       | P3       | 11
Total                          |          | 240
*/

-- ----------------------------------------------------------------------------
-- Q3: How much customer lifetime value is in the renewal window?
-- Window: contract_end_date between 2026-11-16 and 2027-01-15 (60 days).
-- Broken down by routing status so leadership sees both Renewals-queued CLV
-- and renewal-window CLV currently overridden by Service (At Risk).
-- ----------------------------------------------------------------------------
SELECT
    CASE
        WHEN lifecycle_stage = 'Customer - Renewal Window' THEN 'Renewals Queue (Active)'
        ELSE 'Service Override (At Risk in Renewal Window)'
    END AS renewal_bucket,
    COUNT(*) AS customer_count,
    ROUND(SUM(customer_ltv), 2) AS total_clv
FROM lead_routing
WHERE latest_contract_end_date BETWEEN '2026-11-16' AND '2027-01-15'
GROUP BY renewal_bucket
UNION ALL
SELECT
    'TOTAL IN RENEWAL WINDOW' AS renewal_bucket,
    COUNT(*) AS customer_count,
    ROUND(SUM(customer_ltv), 2) AS total_clv
FROM lead_routing
WHERE latest_contract_end_date BETWEEN '2026-11-16' AND '2027-01-15';

/*
Results:
renewal_bucket                               | customer_count | total_clv
---------------------------------------------|----------------|----------
Renewals Queue (Active)                      | 9              | 298000.0
Service Override (At Risk in Renewal Window) | 3              | 125000.0
TOTAL IN RENEWAL WINDOW                      | 12             | 423000.0
*/

-- ----------------------------------------------------------------------------
-- Q4: Which lead source produces the best share of SQL-or-better leads?
-- "SQL-or-better" = SQL, Opportunity, and all Customer stages.
-- ----------------------------------------------------------------------------
SELECT
    l.source,
    COUNT(*) AS total_leads,
    SUM(CASE WHEN r.lifecycle_stage IN (
        'SQL', 'Opportunity',
        'Customer - Onboarding', 'Customer - Active',
        'Customer - Renewal Window', 'Customer - At Risk', 'Customer - Churned'
    ) THEN 1 ELSE 0 END) AS sql_or_better_leads,
    ROUND(
        100.0 * SUM(CASE WHEN r.lifecycle_stage IN (
            'SQL', 'Opportunity',
            'Customer - Onboarding', 'Customer - Active',
            'Customer - Renewal Window', 'Customer - At Risk', 'Customer - Churned'
        ) THEN 1 ELSE 0 END) / COUNT(*),
        2
    ) AS sql_or_better_pct
FROM leads l
JOIN lead_routing r ON l.lead_id = r.lead_id
GROUP BY l.source
ORDER BY sql_or_better_pct DESC, sql_or_better_leads DESC;

/*
Results (Winner: Paid Search at 58.82%, followed by Trade Show at 56.67%):
source      | total_leads | sql_or_better_leads | sql_or_better_pct
------------|-------------|---------------------|------------------
Paid Search | 34          | 20                  | 58.82
Trade Show  | 30          | 17                  | 56.67
Website     | 40          | 21                  | 52.50
Referral    | 34          | 17                  | 50.00
Webinar     | 34          | 17                  | 50.00
Partner     | 36          | 14                  | 38.89
Outbound    | 32          | 12                  | 37.50
*/

-- ----------------------------------------------------------------------------
-- Q5: Which customers have a high-severity open ticket, ranked by value?
-- "Open" includes non-closed statuses: Open, Pending, Escalated.
-- ----------------------------------------------------------------------------
SELECT
    l.lead_id,
    l.first_name || ' ' || l.last_name AS customer_name,
    l.company,
    r.customer_ltv,
    t.ticket_id,
    t.status AS ticket_status,
    t.severity,
    t.opened_date,
    r.assigned_team
FROM leads l
JOIN lead_routing r ON l.lead_id = r.lead_id
JOIN tickets t ON l.lead_id = t.lead_id
WHERE r.customer_ltv > 0
  AND t.severity = 'High'
  AND t.status IN ('Open', 'Pending', 'Escalated')
ORDER BY r.customer_ltv DESC, t.opened_date ASC;

/*
Results (7 customers):
lead_id | customer_name | company              | customer_ltv | ticket_id | ticket_status | severity | opened_date | assigned_team
--------|---------------|----------------------|--------------|-----------|---------------|----------|-------------|--------------
L0118   | Isha Kapoor   | Pioneer Finance 91   | 120000.0     | T00042    | Open          | High     | 2026-11-11  | Service
L0175   | Nina Mehta    | Summit Labs 79       | 60000.0      | T00065    | Open          | High     | 2026-11-06  | Service
L0139   | Emma Singh    | Apex Foods 36        | 60000.0      | T00053    | Escalated     | High     | 2026-11-11  | Service
L0228   | Hana Khan     | Apex Health 48       | 24000.0      | T00079    | Escalated     | High     | 2026-11-11  | Service
L0133   | Rohan Brown   | Cedar Studio 72      | 12000.0      | T00049    | Escalated     | High     | 2026-11-09  | Service
L0037   | Kabir Roy     | Pioneer Logistics 58 | 5000.0       | T00017    | Open          | High     | 2026-11-09  | Service
L0123   | Dev Patel     | North Finance 65     | 5000.0       | T00044    | Open          | High     | 2026-11-14  | Service
*/
