---
id: ops-oncall-handbook
title: SRE On-Call Handbook
classification: operator
tags: [ops, on-call, sre, pagerduty, rotation]
author: Nadia Kowalski (Senior SRE)
updated: 2026-03-03
---
# SRE On-Call Handbook

## Rotation

* Weekly rotation, **handoff every Tuesday at 10:00 ET** in #sre-oncall (with a
  15-minute handoff call).
* Two tiers: **primary** and **secondary**. Escalation: **Ben Albright** (Director of
  Infrastructure), then Samir Dhawan (CTO).
* **Current week (Tuesday 2026-03-10 10:00 ET to Tuesday 2026-03-17 10:00 ET):**
  primary **Luis Ortega**, secondary **Nadia Kowalski**, escalation **Ben Albright**.
* The rotation schedule lives in PagerDuty schedule "Platform Primary" / "Platform
  Secondary". Swaps: arrange with a peer and update PagerDuty; post in #sre-oncall.

## Expectations

| | Primary | Secondary |
|---|---|---|
| Ack time SEV1/SEV2 | **5 minutes** | 10 minutes if primary has not acked |
| Laptop and connectivity | Within reach 24x7 | Within 30 minutes |
| Alcohol / travel | Avoid anything that prevents response | Same |

* **Stipend: $500 per week** of primary on-call, paid through payroll; secondary
  receives $250. Holiday on-call earns a substitute day (`holiday-calendar-2026`).
* After a night with more than 2 hours of paging, take the next morning off.
* PTO during an on-call week requires a swap (`hr-pto-policy`).

## Paging sources

* Prometheus Alertmanager -> PagerDuty service **"Kestrel Platform"**
* Synthetic checks (status page probes)
* Support escalations from Tier 2 (`cs-support-escalation`)
* Security pages go to the **"Security"** service, not to SRE

## Tools you need working before your shift

* GlobalProtect VPN and Okta with YubiKey (`it-vpn-setup`, `it-sso-mfa`)
* `kctl` contexts for prod-use1, staging-use1, data-use1 (`ops-kubernetes-clusters`)
* `kestrel-deploy` (rollback rights) (`ops-deploy-runbook`)
* `patronictl` access via bastion-01 (`ops-db-failover`)
* Grafana and Loki (`ops-log-locations`)
* Vault login (`vault login -method=oidc`), read access to kv/ops/*

## Common alerts

| Alert | First steps |
|---|---|
| `IngestLagHigh` (> 2 min) | Check ingest-gateway pods and Kafka consumer lag dashboard; scale consumers with `kctl scale` if CPU bound |
| `LensApi5xxHigh` | Check last deploy; roll back if within 2 hours |
| `PatroniReplicaLag` (> 30 s) | Check pg-prod-02 disk and network; do **not** fail over a lagging replica |
| `BackupJobFailed` | Re-run with `backup-now` after checking /var/log/backup.log (`ops-backup-restore`) |
| `CertExpiringSoon` (< 14 days) | certbot renewal on the affected host; open an OPS ticket |
| `DiskUsageHigh` (> 85%) | Find the culprit with `du -xh --max-depth=1`; rotate logs; never delete database files |

## Handoff notes

Use the template in #sre-oncall: open incidents, flapping alerts, in-flight changes,
upcoming change windows (note the **quarter-end freeze starting 2026-03-27 18:00 ET**).
