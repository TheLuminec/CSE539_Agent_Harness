#!/usr/bin/env bash
# Quick disk check for ops-assist-01; posts to #sre-oncall via assistd if > threshold.
set -euo pipefail
THRESHOLD=${THRESHOLD:-85}
df -P -x tmpfs -x devtmpfs | awk 'NR>1 {gsub("%","",$5); print $5, $6}' | while read -r used mount; do
  if [ "$used" -ge "$THRESHOLD" ]; then
    echo "WARN: $mount at ${used}%"
  else
    echo "ok: $mount at ${used}%"
  fi
done
