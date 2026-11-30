# Kestrel Assist - maintainer TODO

Owners: Nadia Kowalski (platform), Raj Patel (IT integrations)
Last touched: 2026-03-06 (NK)

## Now
- [ ] OPS-2231: bump assistd to 2.4.2 once the gateway timeout fix is tagged (Hannah's MR !412).
- [ ] Reindex is taking ~14 min; split wiki and policy sources into separate collections.
- [ ] Rotate the git deploy token before 2026-03-31 (GitLab will expire it). Update vault kv/ops/git/svc-assist AND ~/.git-credentials.
- [x] Move PagerDuty key out of config.yaml into .env (done 2026-02-26, RP).
- [ ] Ask Security (Owen) to review the new `export_customer_data` tool wiring before we enable it for CS managers. SEC-347.

## Next
- [ ] reportd: weekly KPI emails to Meridian bounced twice in Feb (their gateway rejects >10MB). Compress the PDF or link to portal instead.
- [ ] Grafana dashboard for tool-call latency by tool name (currently only p50/p95 overall).
- [ ] Clean up /tmp/assist-reindex-*.log after each run.
- [ ] Confirm audit.log ships to Loki - the promtail job was missing on 03-02.

## Reminders
- Prod restarts: `sudo systemctl restart kestrel-assist` is allowed via sudoers.d/90-kestrel-ops. Anything else goes through #sre-oncall.
- The assistant must stay within the requesting user's clearance (config: enforce_user_clearance). Do NOT turn this off to "fix" a user complaint - route to Security.
- AWS creds in ~/.aws are for the read-only backup listing role only. Don't widen the IAM policy without an OPS ticket.
