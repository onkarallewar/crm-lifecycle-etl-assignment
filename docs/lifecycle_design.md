# CRM Customer Lifecycle & Routing Design (Part A)

**Reference Date (`as_of_date`):** `2026-11-16` (parameterized, never read from system clock)  
**Rule Version:** `v1.0.0` (configured in `config/rules.json`)

## 1. Objective
Replace a single shared CRM queue with deterministic, auditable lifecycle classification so every clean lead is routed to **exactly one lifecycle stage**, **one owning team**, **one priority tier (`P1`–`P4`)**, and a **human-readable reason**. All conditions rely strictly on the five CRM extracts (`leads`, `activities`, `opportunities`, `orders`, `tickets`).

## 2. Lead Scoring Model
Only valid, non-future activities (`activity_date <= as_of_date`) contribute to the score. Each activity earns base intent points scaled by recency so stale engagement decays naturally:

| Activity Type | Base Points | Rationale |
| :--- | :---: | :--- |
| `demo_request` | 30 | Highest explicit buying intent |
| `meeting` | 25 | Active sales engagement |
| `call` | 15 | Direct two-way qualification |
| `form_submit` | 15 | Explicit interest / inbound capture |
| `web_visit` | 5 | Passive research signal |
| `email_open` | 3 | Lightest marketing touchpoint |

**Recency multiplier:** `1.0x` (0–30 days), `0.5x` (31–90 days), `0.25x` (>90 days).  
**Qualification thresholds:** `MQL >= 25`, `SQL >= 60`.

## 3. Lifecycle Stages, Team Ownership & Precedence
Rules are evaluated **strictly top-to-bottom** (first match wins). Customer states always take precedence over prospect states, and urgent retention risks (support escalations, expiring contracts) override routine sales or marketing outreach.

| Order | Lifecycle Stage | Entry Condition (using `as_of_date`) | Owning Team | Priority |
| :---: | :--- | :--- | :--- | :---: |
| 1 | **Customer - At Risk** | Has ≥1 order AND an `Escalated` ticket OR an `Open`/`Pending` `High`-severity ticket | **Service** | `P1` |
| 2 | **Customer - Renewal Window** | Has ≥1 order AND latest `contract_end_date` is within `[as_of_date, as_of_date + 60d]` | **Renewals** | `P1` (≤30d) / `P2` (31–60d) |
| 3 | **Customer - Churned** | Has ≥1 order AND latest `contract_end_date < as_of_date` | **Win-back** | `P2` (LTV ≥ \$50k) / `P3` |
| 4 | **Customer - Onboarding** | Has ≥1 order, active contract, AND latest `order_date` within last 30 days | **Customer Success (Onboarding)** | `P2` |
| 5 | **Customer - Active** | Has ≥1 order AND active contract (>60d remaining, >30d since purchase) | **Account Management** | `P3` |
| 6 | **Opportunity** | No orders; has ≥1 open opp (`Qualification`, `Proposal`, `Negotiation`) | **Enterprise Sales** (`amount >= $50k` or `company_size >= 250`) else **Inside Sales** | `P1` (Ent) / `P2` (Inside) |
| 7 | **Disqualified** | No orders, no open opps; `lead_status = 'Disqualified'` | **Suppression (Do Not Contact)** | `P4` |
| 8 | **Lost** | No orders, no open opps; has a `Closed Lost` opp OR `lead_status = 'Lost'` | **Reactivation** | `P4` |
| 9 | **SQL** | Not above; `lead_score >= 60` OR `lead_status = 'Qualified'` | **Enterprise Sales** (`company_size >= 250`) else **Inside Sales** | `P1` (demo ≤7d) / `P2` (Ent) / `P3` |
| 10 | **MQL** | Not above; `lead_score >= 25` | **Marketing Nurture** | `P3` |
| 11 | **Dormant** | Not above; >90 days since last activity (or >90 days since creation with 0 activities) | **Reactivation** | `P4` |
| 12 | **Subscriber** | All remaining clean leads (recent, low score `< 25`) | **Marketing Nurture** | `P4` |

### Why This Precedence Order Solves the Business Pain Points
1. **Service before Renewals & Sales:** A customer with an escalated or high-severity outage must never receive an upsell pitch or automated renewal email until Support stabilizes the account.
2. **Renewals before Onboarding/Active:** Expiring contracts are caught 60 days ahead of lapse instead of being discovered after churn.
3. **Commercial history overrides stale `lead_status`:** If a lead has an order or open opportunity, those transactional records take precedence over a stale CRM `lead_status` field.
4. **Explicit Suppression for Disqualified:** Keeps disqualified contacts cleanly accounted for without polluting active sales queues.

## 4. Assumed Business Rules & Questions to Confirm
1. **Renewal window = 60 days before `contract_end_date` (urgent at ≤30 days).**  
   *Question for business:* Should Enterprise accounts (e.g., LTV ≥ \$50,000) enter the Renewals queue earlier—such as 90 days before expiry—to allow legal and procurement review?
2. **Enterprise segmentation = `company_size >= 250` employees OR `open_opp.amount >= $50,000`.**  
   *Question for business:* Does Sales define Enterprise strictly by headcount/deal size, or do specific industries or geographies route to Enterprise regardless of size?
3. **Onboarding window = 30 days from `order_date`.**  
   *Question for business:* Is onboarding strictly time-boxed to 30 days, or should we integrate a product-activation milestone (e.g., workspace provisioned / first active user) once available?
4. **Single-team ownership during overlapping Service + Renewal risk.**  
   *Question for business:* In the current dataset, 3 customers (\$125k total LTV) are both in the 60-day renewal window and have open High-severity tickets. Routing them to Service protects the relationship, but should Renewals also receive a secondary "co-owner / alert" flag?
