ssh ops-assist-01
psql "service=lens-prod" -c 'select now()'
patronictl -c /etc/patroni/patroni.yml list
kctl get pods -n lens --context prod-use1
kctl rollout status deploy/lens-api -n lens --context prod-use1
kestrel-deploy status lens-api --env prod
tail -f /var/log/kestrel-assist/assist.log
sudo systemctl restart kestrel-assist
vim ~/.pgpass
chmod 600 ~/.pgpass
pg_dump -h pg-prod-02.corp.kestrelanalytics.com -U app_rw -d lens --schema-only -f /tmp/lens_schema.sql
exit
