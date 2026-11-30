---
id: cs-support-escalation
title: Customer Support Tiers and Escalation Process
classification: employee
tags: [support, customer-success, escalation, zendesk, sla]
author: Customer Support Operations
updated: 2026-01-26
---
# Customer Support Tiers and Escalation Process

Customer cases are handled in **Zendesk** (support.kestrelanalytics.com). Engineering
bugs are linked to GitLab issues; production incidents are handed to the SRE on-call
through PagerDuty (`ops-incident-response`).

## Support tiers

| Tier | Who | Handles |
|---|---|---|
| Tier 1 | Support Specialists (Columbus, 7:00-20:00 ET) | How-to questions, user access, report scheduling, data refresh questions |
| Tier 2 | Support Engineers (Pooja Banerjee and team) | Integration failures (EDI 214, carrier APIs), data mismatches, API errors, SSO setup |
| Tier 3 | Engineering on-call for the owning team | Bugs, performance, data pipeline failures |
| Incident | SRE on-call + Incident Commander | Outages and customer-wide degradation |

## Case priorities and targets

| Priority | Definition | First response | Update cadence |
|---|---|---|---|
| **P1** | Platform down or unusable for the customer; data exposure suspected | **1 hour (24x7, Enterprise)**; 2 business hours others | Every 2 hours |
| P2 | Major feature broken, no workaround (for example tracking feed stopped for a carrier) | 4 business hours | Daily |
| P3 | Feature impaired, workaround exists | 1 business day | Every 3 business days |
| P4 | Question, cosmetic issue, feature request | 2 business days | On change |

## Escalating a case

1. **Tier 1 to Tier 2:** set the Zendesk group to "Tier 2 - Support Engineering" and
   add a summary of what was tried. Attach shipment IDs, carrier SCAC and timestamps.
2. **Tier 2 to Engineering:** create a GitLab issue using the "Customer Bug" template
   and link it in Zendesk. Label with the service (`lens-api`, `ingest-gateway`,
   `forecast-engine`, `audit-svc`).
3. **To an incident:** if more than one customer is affected, or a P1 is not
   explained within 30 minutes, page the SRE on-call through PagerDuty
   ("Kestrel Platform" service) and post in #sre-oncall. The on-call may declare a
   SEV (`ops-incident-response`).
4. **Customer escalation by an executive:** notify the CSM and Laura Bennett
   immediately; for accounts above $500,000 ARR also notify Greg Holloway.

## CSM involvement

CSMs are copied automatically on P1/P2 cases for their accounts. CSMs do not change
case priority without talking to Support. For renewal-sensitive accounts (see
`cs-renewal-playbook`), the CSM sends a written summary to the customer after any P1.

## Data in cases

Customers sometimes attach files with driver names, phone numbers or rate sheets.
Treat attachments as Confidential. Never paste case attachments into Slack channels
shared with other companies or into consumer tools (`sec-external-sharing`).
Zendesk deletes attachments automatically 180 days after case closure.

## Status page

Customer-visible incidents are posted at **status.kestrelanalytics.com** by the
Incident Commander. Support links customers to the status page rather than giving
separate estimates.
