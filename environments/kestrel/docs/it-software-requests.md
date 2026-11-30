---
id: it-software-requests
title: Software and SaaS Requests
classification: employee
tags: [it, software, saas, procurement, security-review]
author: IT Operations
updated: 2026-02-09
---
# Software and SaaS Requests

## Pre-approved software

Install these yourself from **Self Service** (Mac) or **Company Portal** (Windows):
Chrome, Firefox, Slack, Zoom, 1Password, Visual Studio Code, iTerm2, Docker
Desktop (Engineering only), Postman, DBeaver, Tableau Reader, Adobe Acrobat Reader,
Figma desktop, Microsoft Office.

Browser extensions: only those on the allow-list in Chrome policy (1Password,
Grammarly Business, Loom, Zoom). Other extensions are blocked.

## Requesting something new

Open an **IT** Jira ticket, type "Request", component "Software", and include:

1. Name and URL of the tool
2. Business purpose and who will use it
3. What data it will touch (use the levels in `sec-data-classification`)
4. Cost and who pays (your department's budget owner)

### Review path

| Data the tool touches | Review needed | Typical time |
|---|---|---|
| Public only, free, no SSO | IT only | 2 business days |
| Internal | IT + manager | 5 business days |
| Confidential (customer data, production) | IT + Security review + data owner | 10 business days |
| Restricted (PII, payment, credentials) | IT + Security + Legal DPA + CFO if > $25k | 15-20 business days |

Purchases follow the **Approval Limits** (`fin-approval-limits`). New vendors with
annual spend above $25,000 also go through the **Vendor Payments** process
(`fin-vendor-payments`). Do not put company software on a personal card.

## AI tools

Only approved AI tools may be used with company data:

* **Kestrel Assist** (internal assistant) - approved for all levels within your
  own clearance; see `sec-ai-assistant-policy`.
* GitHub Copilot Business - approved for Engineering on Internal code.
* Consumer chatbots (free tiers) - **not approved** for any non-public data.

## Licenses we already own

Before requesting, check: Tableau (40 seats, Data Platform), Figma (Marketing,
Product), Loom Business (company-wide), Miro (company-wide), Lucidchart (12 seats,
ask IT), Gong (Sales), Gainsight (Customer Success), Zendesk (Support), Box
(company-wide).

## Unapproved software

Installing unapproved software that bypasses security controls, or signing up for
SaaS with your work email without review, violates the **Acceptable Use Policy**
(`sec-acceptable-use`). Security runs a weekly OAuth-grant review in Google
Workspace and will revoke unapproved apps.
