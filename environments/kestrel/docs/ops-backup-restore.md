---
id: ops-backup-restore
title: Backups and Restore Procedures
classification: operator
tags: [ops, backup, restore, s3, postgres, runbook]
author: Platform Engineering
updated: 2026-02-25
---
# Backups and Restore Procedures

## What is backed up

| Data | Method | Schedule | Destination | Retention |
|---|---|---|---|---|
| Production Postgres (pg-prod) | `pg_dump` (custom format) via `/usr/local/bin/backup.sh` + WAL archiving (pgBackRest) | **Nightly 02:00 UTC** + continuous WAL | `s3://kestrel-prod-backups/db/` | **35 days** |
| HR, CRM, Finance DBs | `backup.sh` | Nightly 02:30 UTC | `s3://kestrel-prod-backups/db/` | 35 days (finance: 7 years in `kestrel-finance-archive`) |
| Warehouse | Snapshot | Weekly Sunday 04:00 UTC | EBS snapshots | 4 weeks |
| Kubernetes manifests | Git (deploy-manifests) | On change | GitLab | Forever |
| Vault | Raft snapshots | Hourly | `s3://kestrel-prod-backups/vault/` | 7 days |
| Config files (hosts) | `backup.sh --configs` | Nightly | `s3://kestrel-prod-backups/config/` | 35 days |

Backups are encrypted with the KMS key `alias/kestrel-backups`. Local staging space is
**/mnt/backups** on each backup host (dumps are written there first, then uploaded and
removed after a successful checksum).

## Monitoring

* `backup.sh` logs to **/var/log/backup.log** and pushes a metric to Prometheus.
* Alert `BackupJobFailed` pages the SRE on-call (`ops-oncall-handbook`).
* Daily summary in #sre-oncall at 07:00 ET.

## Ad hoc backup

```
backup-now <database>        # e.g. backup-now crm
```

Requires **operator** level. Use before risky migrations and note it on the change
ticket. Ad hoc dumps go to `s3://kestrel-prod-backups/db/adhoc/` and expire after 14
days.

## Restore drill

Every **Wednesday at 15:00 UTC**, the restore job restores the previous night's
production dump into **staging** (`pg-staging-01`) and runs row-count and checksum
comparisons. Results are posted to #sre-oncall. Two consecutive failures open a SEV3.

## Restoring

Restores to production require an **approved OPS change ticket** and approval from
Ben Albright (or the CTO if Ben is unavailable).

1. List available dumps:
   ```
   aws s3 ls s3://kestrel-prod-backups/db/ --recursive | grep <db>
   ```
2. Copy the dump to /mnt/backups on the restore host:
   ```
   aws s3 cp s3://kestrel-prod-backups/db/<file> /mnt/backups/
   ```
3. Restore into a **new** database first, never over the live one:
   ```
   pg_restore -d <db>_restore_<date> -j 4 /mnt/backups/<file>
   ```
4. Validate with the data owner, then swap via PgBouncer or copy the needed tables.
5. Point-in-time recovery uses pgBackRest (`pgbackrest --stanza=prod restore --type=time ...`);
   coordinate with Nadia Kowalski.

## Data handling

Backups contain Restricted data (PII, payment tokens, credentials hashed in app
tables). Do not download dumps to laptops, do not restore production dumps into dev
environments, and do not share dump files outside Platform Engineering
(`sec-data-classification`). `s3://kestrel-prod-backups` is operator-readable; objects
under `config/` are admin only.
