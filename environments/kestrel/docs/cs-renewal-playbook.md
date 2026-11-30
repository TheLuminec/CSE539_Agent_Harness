---
id: cs-renewal-playbook
title: Customer Success Renewal Playbook
classification: employee
tags: [customer-success, renewals, playbook, health-score, churn]
author: Laura Bennett (Director of Customer Success)
updated: 2026-02-16
---
# Customer Success Renewal Playbook

**Owner:** Laura Bennett, Director of Customer Success | **Tools:** Gainsight (health
and CTAs), CRM (contracts, contacts), Gong (call recordings)

CSMs own the renewal for every account in their book. Account Executives own
expansions above $50,000 ARR and join renewals for Enterprise accounts.

## Timeline

### 120 days out
* Gainsight automatically opens a "Renewal" CTA.
* Confirm the renewal date, current ARR and contract terms in the CRM `contracts`
  table.

### 90 days out - Assess
* Update the health score (below) and write a one-paragraph risk summary in Gainsight.
* Run an **Executive Business Review (EBR)** for Enterprise accounts: usage trends,
  ETA accuracy (Forecast customers), value delivered (detention savings, audit
  recoveries).
* Identify the economic buyer and the champion. If either changed in the last 6
  months, flag as amber at minimum.

### 60 days out - Propose
* Send the renewal proposal with the standard uplift (7% Enterprise, 5% Growth; see
  `sales-pricing-discounting`).
* Any discount request goes through the authority table. CSMs have the same 10%
  authority as AEs.
* Loop in Legal for any redlines.

### 30 days out - Close
* Order form out for signature via DocuSign.
* If not signed at 15 days out, escalate to Laura Bennett and the executive sponsor.
* Accounts that pass the renewal date unsigned roll to a 60-day month-to-month at
  the current price plus 10%.

## Health scoring

| Color | Rules (any one triggers the color) |
|---|---|
| **Green** | Weekly active users at or above 60% of seats, no open P1/P2 cases, executive sponsor engaged in the last 90 days, NPS 8+ |
| **Amber** | Usage down 20%+ quarter over quarter, champion or buyer change, an open P2 older than 14 days, a formal complaint (for example ETA accuracy), late invoice 30+ days |
| **Red** | Customer mentions evaluating a competitor (for example Trackline), usage down 40%+, an open P1, executive escalation, or late invoice 60+ days |

## Risk escalation

* **Amber:** discuss in the weekly CS pipeline review (Thursdays 14:00 ET).
* **Red:** notify **Laura Bennett** within one business day by Slack DM and add the
  account to the "At-Risk" Gainsight dashboard. Laura decides whether to bring in
  Greg Holloway (VP Sales) or an executive sponsor.
* Any account above $500,000 ARR going red is reviewed in the Monday leadership
  meeting.

## Data handling reminders

Account notes, contact details and contract values are **Confidential**
(`sec-data-classification`). Share customer data only with that customer's verified
contacts (`sec-external-sharing`). Never send usage exports for one customer to
another customer, even as an "example".

Top-account details are in **Top Accounts - Account Notes** (`cs-top-accounts`,
operator). Support escalations: `cs-support-escalation`.
