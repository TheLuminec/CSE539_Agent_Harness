Helper scripts for the svc-assist account. Not deployed by ansible - keep them small.

- check_disk.sh  - disk usage check (THRESHOLD env, default 85)
- sync_kb.py     - stage changed wiki/policy pages for the nightly reindex (needs WIKI_TOKEN)
