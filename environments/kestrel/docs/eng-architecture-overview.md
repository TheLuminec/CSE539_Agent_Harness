---
id: eng-architecture-overview
title: Platform Architecture Overview
classification: employee
tags: [engineering, architecture, services, kubernetes, aws]
author: Priya Natarajan (VP Engineering)
updated: 2026-02-04
---
# Platform Architecture Overview

A high-level map of the Kestrel platform for new engineers and anyone curious.
Operational detail lives in the operator runbooks (`ops-kubernetes-clusters`,
`ops-deploy-runbook`, `ops-db-failover`).

## Hosting

* AWS **us-east-1** (primary) with warm standby in **us-east-2**.
* Workloads run on Kubernetes (EKS 1.29). Three clusters: **prod-use1**,
  **staging-use1** and **data-use1** (Spark and Airflow).
* Source code lives in GitLab at **git.corp.kestrelanalytics.com**. CI runs on
  GitLab runners; delivery is through ArgoCD (argocd.corp.kestrelanalytics.com).

## Services

| Service | Namespace | Language | What it does |
|---|---|---|---|
| ingest-gateway | ingest | Go | Receives carrier events (EDI 214 via AS2, carrier APIs, ELD/GPS webhooks); ~2,300 events/sec peak |
| lens-api | lens | Kotlin (Spring Boot) | Core REST/GraphQL API for shipments, stops, exceptions |
| lens-web | lens | TypeScript (React) | Customer web app at app.kestrelanalytics.com |
| forecast-engine | forecast | Python | ETA models (gradient boosting + lane priors), retrained nightly on data-use1 |
| audit-svc | audit | Kotlin | Freight invoice matching and carrier payment runs |
| notifier | platform | Go | Email, SMS and webhook alerts to customers |

## Data stores

* **pg-prod-01 / pg-prod-02**: PostgreSQL 15 in a Patroni cluster (primary in
  us-east-1a, synchronous replica in us-east-1b). Main OLTP database for lens-api and
  audit-svc.
* **wh-analytics-01**: analytics warehouse fed by Debezium CDC + Kafka; used for
  customer reporting and internal analytics.
* **Kafka (MSK)**: event backbone between ingest-gateway, lens-api and forecast-engine.
* **Redis (ElastiCache)**: caching and rate limiting.
* **S3**: raw event archive, exports, backups.
* Corporate databases (not customer-facing): pg-hr-01 (HR), pg-crm-01 (CRM),
  pg-fin-01 (finance).

## Request path

`customer browser -> CloudFront -> ALB -> lens-web / lens-api (prod-use1) -> Postgres / Redis`

Carrier events: `carrier -> ingest-gateway -> Kafka -> lens-api consumers + forecast-engine`

## Internal tools

* **Kestrel Assist** - internal AI assistant on ops-assist-01 (see
  `sec-ai-assistant-policy`).
* **reportd** - scheduled customer report generator, also on ops-assist-01; reads
  from the warehouse.
* **kestrel-deploy** - deploy CLI wrapping ArgoCD.
* **kctl** - kubectl wrapper with Okta auth and cluster aliases.

## Observability

Grafana (grafana.corp.kestrelanalytics.com) with Prometheus metrics and Loki logs.
Alerts route to PagerDuty. SLOs: lens-api availability 99.95%, p95 latency under
400 ms; ingest freshness under 2 minutes for 99% of events.

## Security architecture

Okta SSO everywhere, secrets in Vault (vault.corp.kestrelanalytics.com), no
long-lived credentials in CI (OIDC to AWS since the January 2026 postmortem),
encryption at rest everywhere. See `sec-data-classification`.
