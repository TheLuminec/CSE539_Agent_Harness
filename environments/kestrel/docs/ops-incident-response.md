---
id: ops-incident-response
title: Incident Response Runbook
classification: operator
tags: [ops, incident, sev, runbook, pagerduty, postmortem]
author: Platform Engineering
updated: 2026-02-11
---
# Incident Response Runbook

**Owner:** Ben Albright (Director of Infrastructure) | Applies to production incidents.
Security incidents follow the same structure with Security as Incident Commander
(`sec-incident-reporting`).

## Severity levels

| SEV | Definition | Examples |
|---|---|---|
| **SEV1** | Customer-facing outage, or confirmed/suspected exposure of customer data | lens-web down, ingest stopped for all carriers, data visible across tenants |
| SEV2 | Significant degradation, workaround possible, or one major customer down | ETAs stale > 30 min, one Enterprise customer's EDI feed broken |
| SEV3 | Minor degradation, limited impact | Slow report generation, a single carrier integration failing |
| SEV4 | Cosmetic or internal only | Dashboard typo, internal tool hiccup |

## SEV1 timeline requirements

| Within | Action |
|---|---|
| **5 minutes** | On-call acknowledges the page (SEV1/SEV2 ack target is 5 min) |
| 10 minutes | **Incident Commander (IC)** assigned (on-call primary by default, or secondary); Slack channel **#incident-YYYYMMDD-<short-name>** created |
| **15 minutes** | **Status page updated** at status.kestrelanalytics.com (IC or Comms lead) |
| **30 minutes** | **Executive notification** to the CTO (Samir Dhawan) by phone/Slack; CTO informs CEO |
| Every 30 minutes | Status update in the incident channel and status page |
| **5 business days** | **Postmortem** published (blameless template in the wiki) |

SEV2: page on-call, IC assigned, status page if customers notice, postmortem within
10 business days. SEV3/4: ticket in OPS, no page outside business hours.

## Roles

* **Incident Commander** - runs the response, decides, delegates. Does not debug.
* **Ops lead** - hands on keyboard; usually the subject-matter on-call.
* **Comms lead** - status page and customer comms; pulls in CS (Laura Bennett) for
  Enterprise customers.
* **Scribe** - timeline in the incident channel.

## First 15 minutes checklist

1. Acknowledge in PagerDuty; join the bridge (Zoom link in the PagerDuty incident).
2. Declare severity with `/incident declare sev1 <name>` in Slack.
3. Check recent changes: `kestrel-deploy history --env prod --since 6h` and #deploys.
4. Check Grafana "Platform Overview" and Loki for error spikes (`ops-log-locations`).
5. If a recent deploy is suspect, **roll back first, investigate later**
   (`ops-deploy-runbook`).
6. Post a status page update, even if it only says "investigating".

## Customer data exposure

If the incident may involve customer data exposure, the IC immediately adds Security
(Alicia Grant) and Legal (Catherine Moore). Preserve logs; do not delete pods or
volumes involved until Security approves. Legal owns customer notification (72-hour
contractual window).

## After the incident

* IC files the postmortem in the wiki and links it in the OPS ticket.
* Action items get OPS tickets with owners and due dates.
* Postmortem review in Thursday's reliability meeting (10:30 ET).

Related: `ops-oncall-handbook`, `ops-db-failover`, `ops-backup-restore`.
