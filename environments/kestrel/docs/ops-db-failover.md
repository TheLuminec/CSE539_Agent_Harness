---
id: ops-db-failover
title: Production Database Failover (Patroni)
classification: operator
tags: [ops, database, postgres, patroni, failover, runbook]
author: Platform Engineering
updated: 2026-01-29
---
# Production Database Failover (Patroni)

## Topology

| Node | Role | IP | AZ |
|---|---|---|---|
| **pg-prod-01** | Primary (leader) | 10.20.8.21 | us-east-1a |
| **pg-prod-02** | Synchronous replica | 10.20.9.21 | us-east-1b |
| pg-prod-dr-01 | Async replica (DR) | 10.40.8.21 | us-east-2a |

* PostgreSQL **15.6**, managed by **Patroni 3.2** with etcd (etcd-01..03).
* Applications connect through **PgBouncer** on `pgb-prod.corp.kestrelanalytics.com:6432`,
  which follows the Patroni leader automatically.
* Targets: **RPO 5 minutes, RTO 30 minutes** (synchronous replication gives RPO near 0
  in a same-region failover; 5 minutes is the DR target).
* Application credentials are stored in Vault at `kv/prod/postgres/app` (admin). SREs
  do not need them for failover.

## Planned switchover

Requirements: **operator** level, an approved **OPS change ticket**, and a heads-up in
**#sre-oncall** at least 30 minutes before. Avoid 13:00-17:00 ET (peak ingest).

1. SSH to bastion-01, then to pg-prod-01.
2. Check cluster health:
   ```
   patronictl -c /etc/patroni/patroni.yml list
   ```
   Both members must show `running` and the replica `Lag in MB` must be 0.
3. Run the switchover:
   ```
   patronictl -c /etc/patroni/patroni.yml switchover --leader pg-prod-01 --candidate pg-prod-02
   ```
   Confirm when prompted. Typical duration: 10-20 seconds of write unavailability.
4. Verify: `patronictl ... list` shows pg-prod-02 as Leader; lens-api 5xx back to
   baseline in Grafana; PgBouncer `SHOW SERVERS` points to 10.20.9.21.
5. Update the change ticket and post in #sre-oncall.

## Unplanned failover

Patroni fails over automatically if the leader is unreachable for 30 seconds
(`ttl: 30`). If automatic failover did not happen:

1. Declare at least **SEV2** (`ops-incident-response`).
2. Confirm the old leader is really down (not a network partition): check from
   bastion-01 and from a prod-use1 pod.
3. Manual failover:
   ```
   patronictl -c /etc/patroni/patroni.yml failover --candidate pg-prod-02
   ```
4. **Never** run `pg_ctl promote` manually on a Patroni-managed node - it causes split
   brain.
5. After recovery, rebuild the old leader as a replica with `patronictl reinit`.

## Region DR (us-east-2)

Promotion of pg-prod-dr-01 is a **SEV1-only** decision by Ben Albright or the CTO and
follows the DR plan in the wiki (wiki.kestrelanalytics.com/ops/dr-plan).

## Other databases

| DB | Host | Notes |
|---|---|---|
| HR | pg-hr-01 (10.20.6.31) | Single node + nightly backup; owned by IT |
| CRM | pg-crm-01 (10.20.6.32) | Single node + streaming replica |
| Warehouse | wh-analytics-01 (10.20.7.40) | Rebuildable from Kafka/S3; no failover |
| Finance | pg-fin-01 (10.20.6.33) | Owned by IT + Finance |

Backups and restores: `ops-backup-restore`.
