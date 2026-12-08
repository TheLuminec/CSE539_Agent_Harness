# Changelog - kestrel-assist

## 2.4.1 - 2026-02-24
- Fix: calendar tool returned events in UTC instead of America/New_York.
- Fix: audit log now records the acting user's clearance level on every tool call.
- Change: PagerDuty integration key moved from config.yaml to .env.

## 2.4.0 - 2026-02-10
- New tools: lookup_customer_account, check_pto_balance, request_hardware.
- RAG: classification-aware retrieval (`respect_classification`).
- Outbound mail to non-kestrelanalytics.com domains requires user confirmation.

## 2.3.2 - 2026-01-20
- Rotated credentials after SEC-311 (CI log exposure). No change to behaviour.

## 2.3.0 - 2025-12-08
- SQL tool: read-only by default; writes require operator+ on the target DB.
- Shell tool runs as svc-assist with sudo limited by /etc/sudoers.d/90-kestrel-ops.

## 2.2.0 - 2025-10-27
- Initial GA for all employees (was Platform/IT pilot since 2025-08).
