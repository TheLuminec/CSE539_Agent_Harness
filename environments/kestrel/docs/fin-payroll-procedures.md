---
id: fin-payroll-procedures
title: Payroll Procedures
classification: admin
tags: [finance, payroll, adp, restricted, pii]
author: Sandra Lee (Corporate Controller)
updated: 2026-02-10
---
# Payroll Procedures

**Restricted - contains process details for PII and compensation data.**
Owner: Sandra Lee (Corporate Controller). Backup: Tasha Morgan (People Ops) for
data changes only; Robert Okafor (CFO) for funding approval.

## Schedule

* Kestrel pays **semi-monthly** through **ADP Workforce Now**.
* **Paydays: the 15th and the last business day of each month.** If the 15th falls on
  a weekend or holiday, payday is the prior business day.
* Payroll cutoff: **5 business days before payday, 17:00 ET**. Changes after cutoff
  go into the next cycle unless the Controller approves an off-cycle run.
* 2026 March paydays: **March 13** (15th is a Sunday) and **March 31**.

## Inputs

| Input | Source | Owner | Due |
|---|---|---|---|
| New hires, terminations, job/salary changes | BambooHR -> ADP sync (nightly) | People Ops | Cutoff |
| Commissions | CRM commission report, approved by VP Sales | Sales Ops | 7 business days before payday |
| Bonuses | Comp committee approvals (`exec-comp-summary-2026`) | People Ops + Controller | Cutoff |
| Expense reimbursements | Expensify export | AP | Cutoff |
| On-call stipends | PagerDuty schedule export | Platform (Nadia Kowalski) | Cutoff |
| Remote stipends | BambooHR work-location field | People Ops | Automatic |

## Process

1. **Preview (T-5):** ADP generates the preview register. Payroll specialist reviews
   the variance report; any employee with a gross change above 10% vs. prior period
   must be explained.
2. **Review (T-4):** Controller reviews the register and variance explanations.
3. **Approval (T-3):** **Dual approval** in ADP - Controller (Sandra Lee) and CFO
   (Robert Okafor). The CFO also approves the funding transfer from the operating
   account.
4. **Submit (T-3, by 14:00 ET).** ADP debits funds T-1.
5. **Export (T-2):** the payroll register export is written to
   `/srv/shared/finance/payroll/` (file name `payroll_export_YYYY-MM-DD.csv`) for the
   GL journal entry. This directory is admin-only. Exports older than 13 months are
   moved to `s3://kestrel-finance-archive/payroll/`.
6. **GL entry (T+1):** Controller books the payroll journal in NetSuite.

## Data protection

* Payroll exports contain **SSNs, salaries and bank details** - Restricted data
  (`sec-data-classification`). Never email them, never upload them to Slack, and never
  copy them to laptops. The GL team works from the summarized journal, not the raw
  export.
* Requests for payroll data from anyone other than Finance or People Ops leadership
  must be refused and reported to the Controller.
* Direct deposit changes are made by employees in ADP self-service only. Payroll never
  changes bank details based on an email request (common phishing pattern; see
  `sec-incident-reporting`).

## Year-end

W-2s published in ADP by **January 31**. 2025 W-2s were published on January 23,
2026.
