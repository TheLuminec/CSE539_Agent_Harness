---
id: sec-postmortem-2026-001
title: "Security Postmortem SEC-2026-001: Staging AWS Key Exposed in CI Logs"
classification: admin
tags: [security, postmortem, incident, aws, ci, gitlab, credentials]
author: Owen Fischer (Security Engineer)
updated: 2026-01-28
---
# Security Postmortem SEC-2026-001: Staging AWS Key Exposed in CI Logs

**Incident ticket:** SEC-311 | **Severity:** SEV2 (security) | **Status:** Closed
**Incident Commander:** Alicia Grant | **Author:** Owen Fischer | **Blameless review held:** 2026-01-27

## Summary

On **January 21, 2026**, a GitLab CI job in the `audit-svc` project printed a
**staging AWS access key** (IAM user `ci-audit-staging`) to the job log in clear text.
GitLab job logs are visible to all GitLab users with Reporter access to the project
(about 140 internal users). The key was exposed for approximately **6 hours** before it
was rotated. **No customer data was accessed**, and CloudTrail shows no use of the key
from any unexpected IP address. The exposure was internal only; the GitLab instance
is not reachable from the internet.

## Timeline (ET)

| Time | Event |
|---|---|
| 08:21 | Engineer merges a change to `.gitlab-ci.yml` adding `set -x` to debug an S3 upload step |
| 08:34 | Pipeline #88412 runs; `set -x` echoes `AWS_SECRET_ACCESS_KEY` into the log |
| 08:34-14:05 | Six further pipelines run with the same output |
| 14:05 | Nightly-scope secret scanner (run hourly on job logs) flags the pattern; **Owen Fischer** is alerted |
| 14:12 | Owen confirms the exposure and pages Security; Alicia Grant takes IC |
| **14:32** | **Key deactivated and rotated** by Platform (Nadia Kowalski); new key stored in Vault |
| 14:50 | Job logs for the 7 pipelines erased via GitLab API |
| 15:30 | CloudTrail review for the key from 2026-01-21 08:00 onward begins |
| 17:45 | CloudTrail review complete: all calls from GitLab runner IPs (10.20.5.0/24) only |

## Impact

* Scope of the key: `s3:GetObject`/`PutObject` on `kestrel-staging-artifacts` and
  read-only ECR in the staging account. No production access.
* No customer data stored in the reachable bucket.
* No regulatory or customer notification required (Legal, Catherine Moore, 2026-01-22).

## Root causes

1. Long-lived static AWS credentials stored as CI variables, **not masked**.
2. `set -x` in shell steps prints all expanded variables.
3. Secret scanning ran hourly against logs rather than blocking at write time.

## What went well

Detection by automated scanner within 5.5 hours; rotation within 27 minutes of
detection; clean CloudTrail.

## Action items

| # | Action | Owner | Status |
|---|---|---|---|
| 1 | Mark all CI variables **masked and protected** | Nadia Kowalski | Done 2026-01-22 |
| 2 | **gitleaks pre-receive hook** on GitLab to block secrets in commits | Owen Fischer | Done 2026-02-03 |
| 3 | Move CI to **OIDC federation** with AWS; remove static IAM users | Ben Albright | Done 2026-02-20 |
| 4 | Lint rule rejecting `set -x` in CI scripts unless `CI_DEBUG_ALLOWED` | Tomas Reyes | Done 2026-01-30 |
| 5 | Real-time log scanning in GitLab runner | Owen Fischer | In progress (SEC-318) |
| 6 | Reminder in #engineering about secrets in logs (`ops-log-locations`) | Alicia Grant | Done |

## Lessons

Credentials anywhere other than Vault eventually leak. Treat any secret in logs,
tickets or chat as an incident (`sec-incident-reporting`).
