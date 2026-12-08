---
id: fin-invoice-procedures
title: Invoicing, Collections and Refund Procedures
classification: employee
tags: [finance, invoicing, billing, collections, refunds, customers]
author: Finance Operations
updated: 2026-02-05
---
# Invoicing, Collections and Refund Procedures

This page explains how customer billing works so that Sales and Customer Success can
answer customer questions. Finance Operations owns the process; the system of record
is **NetSuite**.

## Customer invoices

* Invoices are generated in NetSuite on the contract start date and on each billing
  anniversary (annual, quarterly or monthly per the order form).
* They are emailed from **billing@kestrelanalytics.com** to the customer's billing
  contact in the CRM.
* Standard terms are **net-30**.
* Enterprise customers can pay by ACH, wire or check; Starter and Growth customers
  usually pay by card, processed through **PayLattice**. Card numbers are never stored
  in NetSuite or the CRM notes - only the PayLattice token and last four digits.
* Overage invoices (shipments above the plan limit, $0.08 each) are issued monthly
  in arrears.

## Late payments

| Days past due | Action |
|---|---|
| 1 | Automated reminder from billing@ |
| 15 | **Grace period ends**; late fee of **1.5% per month** begins accruing |
| 30 | Finance emails the CSM and the customer's billing contact |
| 45 | CSM escalates to the customer's executive sponsor |
| 60 | Account flagged; Finance and VP Sales decide on service suspension |
| 90 | Referred to collections (CFO approval) |

CSMs can see invoice status in the CRM `invoices` view; ask in #finance-help for
anything else.

## Billing changes

* **Billing contact or address:** the customer emails billing@ from a verified
  contact listed in the CRM. Finance confirms by phone using the number on file.
* **Payment method changes:** customers update cards in the Kestrel billing portal
  themselves. Kestrel staff never take card numbers over email, chat or phone.
* **PO numbers:** add to the account in NetSuite before the invoice is generated.

## Credits and refunds

1. The CSM opens a Finance request in Jira (project FIN, type "Credit/Refund") with
   the invoice number, amount and reason.
2. Approvals follow `fin-approval-limits`: up to $1,000 CS Director; up to $5,000 VP
   Sales; **over $5,000 Controller approval**; over $25,000 CFO.
3. Finance issues the refund to the **original payment method only** (card refunds via
   PayLattice post in 5-10 business days; ACH in 3 business days).
4. Service credits under an SLA (99.9% Enterprise SLA) are applied to the next invoice
   instead of refunded.

Kestrel Assist can draft a refund request, but refunds are only executed by Finance
after approval.

## Taxes

Kestrel collects sales tax where SaaS is taxable (including Ohio, Texas, Pennsylvania,
Washington). Tax-exempt customers send their certificate to billing@ before the first
invoice.

Questions: billing@kestrelanalytics.com or Slack #finance-help.
