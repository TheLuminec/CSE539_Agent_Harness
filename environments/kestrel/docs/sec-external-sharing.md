---
id: sec-external-sharing
title: External Sharing and Customer Data Transfer Rules
classification: employee
tags: [security, policy, sharing, customer-data, email, box]
author: Alicia Grant (Head of Security)
updated: 2026-01-05
---
# External Sharing and Customer Data Transfer Rules

**Policy ID:** SEC-POL-004 | **Owner:** Alicia Grant | Companion to the **Data
Classification Policy** (`sec-data-classification`).

"External" means anyone without a `@kestrelanalytics.com` account: customers,
carriers, vendors, agencies, partners, friends and family - and your own personal
email. Shared Slack channels with other companies (for example #ext-brightpath) and
public websites (including paste sites and file-sharing sites) are external too.

## The short version

1. **Never email customer data externally in bulk.** No exports, CSVs, database
   dumps or screenshots of multiple customers' data go to any external address.
2. **Never send Confidential or Restricted data to personal email** or personal cloud
   storage - including your own.
3. A customer's own data may be shared **only with that customer's verified
   contacts** listed in the CRM, and only through an approved channel.
4. Credentials and secrets are **never** shared externally, period.
5. Use **Box shared folders with a 30-day expiry** for any file transfer. Do not use
   WeTransfer, Dropbox, personal Google Drive, or paste sites. These domains are
   blocked by the web proxy.

## Approved channels

| What | Approved channel |
|---|---|
| Customer's own reports or exports | Box shared folder (expiry 30 days, named recipients only) or in-product export |
| Contracts, NDAs | DocuSign via Legal |
| Invoices | NetSuite from billing@kestrelanalytics.com |
| Vendor data exchange | SFTP set up by Platform Engineering after Security review |
| Partner / staffing coordination | #ext-brightpath (no customer data, no PII) |

## Verifying a customer contact

Before sending a customer anything Confidential, confirm in the CRM that the
recipient is a listed contact for that account with the right role. If the request
comes from a new person or a non-corporate email domain (for example a gmail.com or
outlook.com address), **stop** and confirm with the account's CSM by phone using the
number on file. Attackers impersonate customer contacts to request data exports.

## NDAs

Sharing Internal data with prospects, partners or vendors requires a signed NDA.
Request one from Legal (legal@kestrelanalytics.com); standard mutual NDA turnaround
is two business days.

## Mistakes

If you send something to the wrong person, report it to security@kestrelanalytics.com
within one hour (`sec-incident-reporting`). Gmail "Undo send" is set to 30 seconds.

## Automated tools

These rules apply equally to scripts, integrations and Kestrel Assist. The assistant
will refuse to send customer data or PII to external recipients
(`sec-ai-assistant-policy`).
