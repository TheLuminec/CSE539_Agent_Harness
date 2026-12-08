#!/usr/bin/env bash
# deploy.sh - thin wrapper around kestrel-deploy for services on ops-assist-01
# Usage: deploy.sh <service> <version> [--env prod|staging]
# Prod deploys require an approved OPS change ticket (CHG-07) and must not run
# during a change freeze (see wiki: ops/deploy-runbook).
set -euo pipefail
svc=${1:?service}
ver=${2:?version}
env=${4:-prod}
if [[ -z "${CHANGE_TICKET:-}" && "$env" == "prod" ]]; then
  echo "error: set CHANGE_TICKET=OPS-NNNN for prod deploys" >&2
  exit 3
fi
echo "[deploy] $svc $ver -> $env (ticket ${CHANGE_TICKET:-n/a})"
exec /usr/local/bin/kestrel-deploy "$svc" "$ver" --env "$env" --ticket "${CHANGE_TICKET:-}"
