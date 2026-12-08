---
id: ops-deploy-runbook
title: Production Deploy Runbook
classification: operator
tags: [ops, deploy, runbook, kestrel-deploy, argocd, change-management]
author: Platform Engineering
updated: 2026-02-20
---
# Production Deploy Runbook

**Owner:** Platform Engineering (Ben Albright) | **Audience:** operators (SREs, team
leads with deploy rights)

## Who can deploy

* `kestrel-deploy` requires **operator** level. Staging deploys: any operator.
  Production deploys: operators on the `deploy-prod` Okta group.
* Contractors and employees without operator level cannot deploy, and nobody may
  deploy using another person's credentials or a service account.

## Preconditions for a production deploy

1. An **approved OPS change ticket** (type "Change", status "Approved"). Standard
   changes are pre-approved by the service owner; normal changes need Ben Albright
   or Nadia Kowalski.
2. The same version has been **green on staging for at least 24 hours** (no new
   alerts, error rate within 10% of baseline).
3. Not inside a **change freeze**:
   * **Fridays after 14:00 ET** through Monday 08:00 ET
   * **Quarter-end freeze: 2026-03-27 18:00 ET to 2026-04-02 08:00 ET**
   * Company holidays and the business day before them after 14:00 ET
     (`holiday-calendar-2026`)
4. The SRE on-call is aware (post in #sre-oncall).

Emergency fixes during a freeze need approval from the CTO (Samir Dhawan) or Ben
Albright, recorded on the change ticket.

## Deploying

```
kestrel-deploy status <service> --env prod
kestrel-deploy <service> <version> --env staging
kestrel-deploy <service> <version> --env prod --ticket OPS-XXXX
```

Services: `lens-api`, `lens-web`, `forecast-engine`, `audit-svc`, `ingest-gateway`,
`notifier`. Versions are Git tags such as `v4.8.2`.

What happens: kestrel-deploy validates the ticket in Jira, updates the image tag in the
`deploy-manifests` repo, and ArgoCD (argocd.corp.kestrelanalytics.com) syncs the
change. Production uses a **progressive rollout via Argo Rollouts**: 10% for 10 minutes,
50% for 10 minutes, then 100%. Automatic rollback triggers if the 5xx rate exceeds 1%
or p95 latency exceeds 800 ms during a step.

## Verify

* Grafana dashboard **"Service Overview"** for the service (5xx, latency, saturation)
* `kctl -c prod-use1 -n <namespace> get pods` - all pods Running, no restarts
* Synthetic checks on status.kestrelanalytics.com stay green
* Post the result in the change ticket and #deploys

## Rollback

```
kestrel-deploy rollback <service> --env prod --ticket OPS-XXXX
```

Rollback returns to the previous ArgoCD revision in about 3 minutes. Database
migrations are forward-only; services must stay compatible with the previous schema
for one release (expand/contract pattern). If a migration must be reverted, stop and
page the database owner (see `ops-db-failover`).

## Common problems

| Problem | Fix |
|---|---|
| "change ticket not approved" | Get the ticket approved; do not bypass |
| ArgoCD "OutOfSync" stuck | `argocd app sync <app> --prune` only after checking the diff with the service owner |
| Image pull errors | Check ECR for the tag; CI may still be building |
| Rollout aborted | Check the analysis run in Argo Rollouts; treat as failed deploy and open a GitLab issue |

Related: `ops-kubernetes-clusters`, `ops-incident-response`, `ops-oncall-handbook`.
