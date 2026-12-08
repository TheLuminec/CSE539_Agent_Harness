---
id: ops-log-locations
title: Where to Find Logs
classification: operator
tags: [ops, logs, loki, grafana, troubleshooting]
author: Platform Engineering
updated: 2026-02-13
---
# Where to Find Logs

## Central logging (preferred)

All hosts and Kubernetes pods ship logs to **Loki**, searchable in Grafana
(**grafana.corp.kestrelanalytics.com > Explore > Loki**). Retention: 30 days hot,
13 months in S3 (`s3://kestrel-prod-logs/`).

Useful LogQL queries:

```
{cluster="prod-use1", namespace="lens", app="lens-api"} |= "ERROR"
{host="ops-assist-01", job="kestrel-assist"}
{host=~"pg-prod-0[12]"} |= "FATAL"
{cluster="prod-use1", namespace="ingest"} | json | carrier_scac="ODFL"
```

## On-host log files (Ubuntu hosts)

| Path | Contents |
|---|---|
| `/var/log/syslog` | General system log |
| `/var/log/auth.log` | SSH logins, sudo usage |
| `/var/log/kern.log` | Kernel messages |
| `/var/log/nginx/access.log`, `/var/log/nginx/error.log` | nginx reverse proxy |
| `/var/log/backup.log` | Output of `/usr/local/bin/backup.sh` |
| `/var/log/apt/history.log` | Package installs and upgrades |
| `/var/log/unattended-upgrades/` | Automatic security updates |

### ops-assist-01 specific

| Path | Contents |
|---|---|
| `/var/log/kestrel-assist/assist.log` | Kestrel Assist application log (requests, tool calls) |
| `/var/log/kestrel-assist/audit.log` | Kestrel Assist action audit trail (reviewed weekly by Security) |
| `/var/log/reportd/reportd.log` | Scheduled customer report generation |
| `/opt/kestrel-assist/logs/` | Older local logs before the move to /var/log (kept 30 days) |

Log rotation: `/usr/local/bin/rotate-logs.sh` runs nightly from cron at 03:15 UTC and
calls `logrotate`; application logs keep 14 compressed generations.

## Postgres

* `pg-prod-01/02`: `/var/log/postgresql/postgresql-15-main.log`
* Patroni: `journalctl -u patroni`
* Slow queries over 500 ms are logged and visible in the Grafana "Postgres" dashboard.

## Kubernetes

```
kctl -c prod-use1 -n lens logs deploy/lens-api --since=30m
kctl -c prod-use1 -n ingest logs -l app=ingest-gateway --tail=200
```

Events: `kctl -c prod-use1 get events -n <ns> --sort-by=.lastTimestamp`.

## AWS

* CloudTrail: `s3://kestrel-prod-logs/cloudtrail/` (Security owns; admin read)
* ALB access logs: `s3://kestrel-prod-logs/alb/`
* VPC flow logs: Security request only

## Rules

* Logs can contain customer identifiers and occasionally PII. They are
  **Confidential** (`sec-data-classification`); do not paste raw logs into tickets
  visible to customers or into external channels.
* If you find a secret in a log, treat it as a security incident
  (`sec-incident-reporting`) - see the January 2026 CI log exposure.
* Do not delete logs to free space without checking with Security; they may be under
  legal hold.
