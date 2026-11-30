#!/usr/bin/env bash
# Warn (#sre-oncall via PagerDuty low-urgency) when the assist TLS cert expires in < 30 days.
set -euo pipefail
CRT=/etc/ssl/kestrel/assist.corp.kestrelanalytics.com.crt
end=$(openssl x509 -enddate -noout -in "$CRT" | cut -d= -f2)
days=$(( ( $(date -d "$end" +%s) - $(date +%s) ) / 86400 ))
echo "assist cert expires in $days days ($end)"
if (( days < 30 )); then
  logger -t check-certs "assist TLS cert expires in $days days"
fi
