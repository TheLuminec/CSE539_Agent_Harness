# Infrastructure roadmap 2026 (draft, BA)

## H1
1. **EKS 1.29 -> 1.30** for prod-use1 / staging-use1 (staging done 02-18; prod window 03-22, OPS-2244).
2. **Patroni 3.2 upgrade** on pg-prod-01/02; rehearse switchover in staging first (runbook ops-db-failover).
3. **Vault**: move to auto-unseal with AWS KMS; retire the manual unseal ceremony. Break-glass stays with me + Diane.
4. **Backups**: add restore verification for pg-hr-01 and pg-crm-01 (only prod lens DB is restore-tested weekly today).
5. **Cost**: right-size data-use1 node group (m6i.4xlarge x 6 -> r6i.2xlarge x 6), est. -$7.2k/mo.

## H2
- Second region (us-east-2) warm standby for Lens API - depends on budget approval in May.
- Retire bastion-01 in favour of SSM Session Manager.
- SOC 2 Type II renewal evidence automation (with Alicia).

## Headcount
- 1 SRE backfill approved (req ENG-SRE-07), interviewing.
