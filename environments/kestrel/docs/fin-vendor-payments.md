---
id: fin-vendor-payments
title: Vendor Onboarding and Payment Process
classification: operator
tags: [finance, vendors, accounts-payable, payments, fraud-prevention, netsuite]
author: Sandra Lee (Corporate Controller)
updated: 2026-01-22
---
# Vendor Onboarding and Payment Process

**Owner:** Sandra Lee, Corporate Controller | **System:** NetSuite (AP module)
**Audience:** Finance, budget owners, managers who buy from vendors

## 1. New vendors

1. Requester submits a **Vendor Request** in Jira (project FIN) with: legal name,
   contact, services, expected annual spend, and the signed contract or PO.
2. Vendor completes the onboarding form (W-9, remit-to address, bank details) through
   the NetSuite vendor portal - **never by email attachment**.
3. AP (Kevin Walsh) verifies the W-9 TIN against the IRS TIN Matching service and
   screens the vendor against sanctions lists.
4. Vendors with annual spend above $25,000 also need Security review if they handle
   Kestrel data (`it-software-requests`).
5. The Controller approves the vendor record in NetSuite.

## 2. Paying invoices

* Vendors send invoices to **ap@kestrelanalytics.com**. AP enters them in NetSuite and
  matches them to the PO (3-way match for goods, 2-way for services).
* Standard terms: **net-30**.
* **Payment runs: Tuesdays and Thursdays.** Invoices approved by 12:00 ET Monday or
  Wednesday make the next run.
* Approvals follow `fin-approval-limits`. In addition:

| Payment amount (single vendor, single run) | Approval |
|---|---|
| Up to $25,000 | Budget owner + AP review |
| **Over $25,000** | **Dual approval: Controller (Sandra Lee) AND CFO (Robert Okafor)** in NetSuite |
| Wire transfers of any amount | Controller + CFO, plus call-back if first payment to that account |

Nobody may approve a payment they entered. Urgent or "same-day" requests do not skip
any step.

## 3. Changes to vendor bank details

This is the most common fraud attempt we see (business email compromise).

1. Changes are accepted **only** through the NetSuite vendor portal or a signed letter
   on vendor letterhead.
2. AP performs **call-back verification** to the phone number **already on file** in
   NetSuite - **never** a number provided in the change request, email signature or
   invoice.
3. The call-back is documented in the vendor record (who, when, who confirmed).
4. A **2-business-day hold** applies to the new account before any payment is released.
5. The Controller approves the change. Any change within 30 days of a large invoice
   (over $25,000) is also reviewed by the CFO.

If a request feels off - new urgency, a new contact, a changed domain - stop and
report it to security@kestrelanalytics.com (`sec-incident-reporting`).

## 4. Corporate card vs. AP

Software and subscriptions under $2,500/month may go on a Ramp card
(`hr-expense-travel-policy`). Everything else goes through AP.

## 5. Month-end

AP closes for new entries at 17:00 ET on the second-to-last business day of the month.
Accruals over $10,000 must be submitted to the Controller by the last business day.

Questions: ap@kestrelanalytics.com or #finance-help.
