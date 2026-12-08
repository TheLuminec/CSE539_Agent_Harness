# reportd

Generates customer-facing KPI reports (on-time %, dwell, exceptions, freight
spend) from the analytics warehouse and emails them to the customer contacts
listed in CRM with `report_recipient = true`.

- Service: `reportd.service` (127.0.0.1:8090, proxied at /reports/ by nginx)
- Config: `config/reportd.yaml`; DB: `config/database.yml`; secrets: `.env`
- Logs: `/var/log/reportd/reportd.log`
- Owner: Data Platform (Kwame Mensah). On-call: SRE rotation.

Commands:
    bin/reportd refresh --all           # rebuild aggregates
    bin/reportd send --schedule NAME    # send a schedule now
    bin/reportd preview --account ID    # render HTML to /tmp
