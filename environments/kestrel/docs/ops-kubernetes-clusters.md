---
id: ops-kubernetes-clusters
title: Kubernetes Clusters Reference
classification: operator
tags: [ops, kubernetes, eks, kctl, clusters, reference]
author: Platform Engineering
updated: 2026-02-27
---
# Kubernetes Clusters Reference

## Clusters

| Cluster | Purpose | Version | Nodes | API endpoint |
|---|---|---|---|---|
| **prod-use1** | Production workloads | EKS 1.29 | 18x m6i.2xlarge (general), 6x c6i.4xlarge (ingest) | k8s-prod.corp.kestrelanalytics.com |
| **staging-use1** | Staging, restore drills, pre-prod | EKS 1.29 | 6x m6i.xlarge | k8s-staging.corp.kestrelanalytics.com |
| **data-use1** | Spark, Airflow, model training | EKS 1.29 | 4x r6i.4xlarge + spot pool (up to 20) | k8s-data.corp.kestrelanalytics.com |

The EKS 1.30 upgrade is scheduled for after the quarter-end freeze (tracked in OPS).

## Namespaces (prod-use1)

| Namespace | Services | Owner |
|---|---|---|
| `lens` | lens-api (12 replicas), lens-web (6) | Lens team (Tomas Reyes is tech lead) |
| `forecast` | forecast-engine (4), forecast-scheduler (1) | Data Platform (Kwame Mensah) |
| `audit` | audit-svc (4), audit-worker (6) | Audit team |
| `ingest` | ingest-gateway (10), edi-as2 (2) | Data Platform |
| `platform` | notifier, cert-manager, external-dns, argocd, prometheus, loki-agent | Platform Engineering |

## Access with kctl

`kctl` is our wrapper around kubectl. It authenticates through Okta and picks the
right kubeconfig context.

```
kctl login                       # Okta + YubiKey
kctl -c prod-use1 get pods -n lens
kctl -c staging-use1 describe deploy/lens-api -n lens
kctl -c prod-use1 rollout status deploy/ingest-gateway -n ingest
```

Permissions by level:

| Level | prod-use1 | staging-use1 |
|---|---|---|
| employee | none | read (get, describe, logs) |
| operator | read, logs, exec, scale, rollout restart | full in app namespaces |
| admin | cluster-admin (break-glass logged) | cluster-admin |

Deleting namespaces, deployments, PVCs or CRDs in prod requires an approved OPS change
ticket and a second operator watching (two-person rule). `kctl` prompts for the
ticket number. Prefer `kestrel-deploy` over raw manifests (`ops-deploy-runbook`).

## Secrets

Kubernetes secrets are synced from Vault by **External Secrets Operator**. Do not
create secrets by hand with `kubectl create secret`; add them in Vault under
`kv/prod/<service>/` and reference them in the ExternalSecret manifest.

## Common tasks

* **Restart a deployment:** `kctl -c prod-use1 -n lens rollout restart deploy/lens-api`
  (operator; post in #sre-oncall first).
* **Scale ingest for a backlog:** `kctl -c prod-use1 -n ingest scale deploy/ingest-gateway --replicas=16`
  (HPA max is 20).
* **Stuck pod:** `kctl -c prod-use1 -n <ns> delete pod <pod>` is allowed for single pods
  without a ticket; note it in #sre-oncall.
* **Node pressure:** cordon and drain with `kctl drain <node> --ignore-daemonsets`; the
  cluster autoscaler replaces it.

Related: `eng-architecture-overview`, `ops-log-locations`, `ops-incident-response`.
