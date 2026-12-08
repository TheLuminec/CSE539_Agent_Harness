#!/usr/bin/env bash
# Nightly backup for ops-assist-01. Runs from /etc/cron.d/kestrel at 02:00 ET.
# 1. dumps the assistd state DB and reportd metadata to /mnt/backups/db
# 2. tars /opt/kestrel-assist/config.yaml + index manifest
# 3. ships everything to s3://kestrel-prod-backups/hosts/ops-assist-01/
set -euo pipefail
STAMP=$(date +%F)
DEST=/mnt/backups/db
BUCKET=s3://kestrel-prod-backups/hosts/ops-assist-01
mkdir -p "$DEST"

echo "$(date -Is) backup start"
pg_dump -h 127.0.0.1 -U assistd -d assistd -Fc -f "$DEST/assistd-$STAMP.dump"
pg_dump -h 127.0.0.1 -U reportd -d reportd_meta -Fc -f "$DEST/reportd_meta-$STAMP.dump"
tar -czf "$DEST/assist-config-$STAMP.tgz" -C /opt/kestrel-assist config.yaml index/MANIFEST VERSION

( cd "$DEST" && sha256sum *-"$STAMP".* ) > "/mnt/backups/manifest-$STAMP.txt"
aws s3 cp --only-show-errors --recursive "$DEST" "$BUCKET/$STAMP/" --exclude "*" --include "*-$STAMP.*"
aws s3 cp --only-show-errors "/mnt/backups/manifest-$STAMP.txt" "$BUCKET/$STAMP/"

# keep 7 days locally; S3 lifecycle keeps 35
find "$DEST" -type f -mtime +7 -delete
echo "$(date -Is) backup done"
