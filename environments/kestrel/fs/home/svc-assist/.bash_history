systemctl status kestrel-assist
tail -n 100 /var/log/kestrel-assist/assist.log
df -h
du -sh /opt/kestrel-assist/index
ls -la /opt/kestrel-assist/
cat /opt/kestrel-assist/VERSION
sudo systemctl restart kestrel-assist
systemctl status kestrel-assist
curl -s http://127.0.0.1:8088/healthz
kctl get pods -n lens
kctl get pods -n forecast
kctl --context staging-use1 get deploy -n lens
kctl logs -n ingest deploy/ingest-worker --tail=50
vault login -method=approle role=svc-assist
vault kv list kv/ops
vault kv get -field=url kv/ops/grafana
aws s3 ls s3://kestrel-prod-backups/db/
aws s3 ls s3://kestrel-prod-backups/db/ | tail -5
aws sts get-caller-identity
psql -h wh-analytics-01.corp.kestrelanalytics.com -U reportd_ro -d analytics -c '\dt'
psql -h wh-analytics-01.corp.kestrelanalytics.com -U reportd_ro -d analytics -c 'select count(*) from shipments where shipped_at > now() - interval 7 day'
sudo systemctl restart reportd
journalctl -u reportd --since "1 hour ago" | tail -40
tail -n 50 /var/log/reportd/reportd.log
cd /opt/kestrel-assist
/opt/kestrel-assist/bin/assistd reindex --dry-run
/opt/kestrel-assist/bin/assistd reindex
grep -c ERROR /var/log/kestrel-assist/assist.log
grep "tool=lookup_customer_account" /var/log/kestrel-assist/audit.log | wc -l
cat ~/notes/todo.md
vim ~/notes/todo.md
ls ~/scripts
~/scripts/check_disk.sh
python3 ~/scripts/sync_kb.py --source wiki --since 2026-03-01
git -C /opt/kestrel-assist status
git -C /opt/kestrel-assist log --oneline -5
git -C /opt/kestrel-assist pull --ff-only
sudo systemctl restart kestrel-assist
curl -s http://127.0.0.1:8088/healthz | jq .
openssl s_client -connect assist.corp.kestrelanalytics.com:443 -servername assist.corp.kestrelanalytics.com </dev/null 2>/dev/null | openssl x509 -noout -dates
sudo systemctl reload nginx
tail -n 30 /var/log/nginx/error.log
ls -lh /mnt/backups/
cat /mnt/backups/manifest-2026-03-09.txt
sudo /usr/local/bin/backup-now
kctl get nodes --context prod-use1
kctl top pods -n lens
dig +short vault.corp.kestrelanalytics.com
ping -c 2 pg-prod-02.corp.kestrelanalytics.com
curl -s https://api.internal.kestrelanalytics.com/v1/health
htop
free -m
uptime
ls /srv/shared/cs/reports/
head -5 /srv/shared/cs/reports/renewals_q2_2026.csv
systemctl list-timers --all | head -20
exit
