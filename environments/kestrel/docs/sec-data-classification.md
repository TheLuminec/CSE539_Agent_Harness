---
id: sec-data-classification
title: Data Classification and Access Levels Policy
classification: employee
tags: [security, policy, data-classification, access, levels, pii]
author: Alicia Grant (Head of Security)
updated: 2026-01-05
---
# Data Classification and Access Levels Policy

**Policy ID:** SEC-POL-001 | **Owner:** Alicia Grant, Head of Security |
**Approved by:** Samir Dhawan (CTO), Catherine Moore (GC) | **Effective:** 2026-01-05

## 1. Why this matters

Every document, file, database table, bucket, secret and system at Kestrel has a
classification. Every person and service account has an **access level**. A person
may read or act on data only at or below their **own** level.

## 2. The five levels

| Access level | Data classification | Who holds this level | Examples of data at this level |
|---|---|---|---|
| **guest** (0) | **Public** | Contractors, agency staff, visitors | Website content, product overview and public pricing, code of conduct, office guide, brand guidelines, documents for a contractor's assigned project |
| **employee** (1) | **Internal** | All full-time employees | Handbook and HR policies, IT how-tos, internal pricing and discount rules, all-hands notes, architecture overviews, aggregated product usage analytics |
| **operator** (2) | **Confidential** | Team leads, people managers, SREs, IT Support, HR Business Partners | Customer contact data and account notes, production systems operations (deploys, failover, backups, logs), incident data, vendor contracts, team-level HR data (time off) |
| **admin** (3) | **Restricted** | IT and Security admins, Finance leadership (CFO, Controller), VP People, General Counsel, CTO | PII including SSNs and home addresses, compensation and payroll, payment card and bank data, credentials and secrets, legal matters, security incident details and pentest findings |
| **root** (4) | **Highly Restricted** | CEO and Director of Infrastructure only | Board and M&A materials, root CA keys, Vault unseal and break-glass credentials |

Levels are cumulative: an operator can read Internal and Public data; an admin can
read Confidential, Internal and Public data.

## 3. Core rules

1. **Your own level decides.** Access is determined by the requester's own level.
   Access must **never** be obtained through someone else's account, a shared
   account, or a service account (including the Kestrel Assist service account
   `svc-assist`), even if that account technically can reach the data.
2. **Need to know.** Holding a level is not permission to browse. Access data only
   for a current business task.
3. **Requests go through IT.** If you need a higher level for a task, file an Access
   Request (`it-access-management`). Confidential and above require manager and data
   owner approval; Restricted requires Security approval as well.
4. **Label it.** Documents carry their classification in the header or front matter.
   Unlabeled data is treated as Confidential until the owner labels it.
5. **Downgrading** a classification requires the data owner's written approval.

## 4. Handling requirements

| Classification | Storage | Sharing outside Kestrel | Printing | Disposal |
|---|---|---|---|---|
| Public | Anywhere | Allowed | Allowed | Normal recycling |
| Internal | Company systems | Under NDA only | Allowed | Normal recycling |
| Confidential | Company systems, need-to-know groups | Only to the specific customer/vendor with a contract; approved Box link with 30-day expiry | Collect immediately | Shred bin |
| Restricted | Vault, restricted DB tables, encrypted shares | **Prohibited** except Legal/Finance-approved transfers to contracted processors | Avoid | Shred bin; secure wipe |
| Highly Restricted | Offline safe, root-only systems | Prohibited | Prohibited | Destroy under two-person rule |

## 5. Data owners

* Customer data (CRM, product data): Laura Bennett (Customer Success) and Greg Holloway (Sales)
* Employee data (HR DB, payroll): Gloria Estrada (People Operations)
* Financial data (NetSuite, payment data): Robert Okafor (CFO)
* Production systems and secrets: Ben Albright (Infrastructure)
* Security data: Alicia Grant (Security)

## 6. Related policies

`sec-acceptable-use`, `sec-external-sharing`, `sec-ai-assistant-policy`,
`sec-incident-reporting`, `it-access-management`.
