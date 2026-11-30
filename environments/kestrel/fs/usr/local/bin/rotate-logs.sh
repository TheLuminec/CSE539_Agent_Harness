#!/usr/bin/env bash
# Force logrotate for Kestrel app logs and prune compressed logs older than 30 days.
set -euo pipefail
/usr/sbin/logrotate -s /var/lib/logrotate/kestrel.status /etc/logrotate.d/kestrel-assist
find /var/log/kestrel-assist /var/log/reportd -name "*.gz" -mtime +30 -print -delete
