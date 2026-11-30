#!/usr/bin/env python3
"""Pull changed wiki pages into the Kestrel Assist knowledge base staging dir.

Usage: sync_kb.py --source wiki|policies [--since YYYY-MM-DD]
The nightly `assistd reindex` picks up anything in /opt/kestrel-assist/index/staging.
"""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.request

WIKI_API = "https://wiki.kestrelanalytics.com/api/v2/pages"
STAGING = "/opt/kestrel-assist/index/staging"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["wiki", "policies"], required=True)
    ap.add_argument("--since", default=(dt.date.today() - dt.timedelta(days=7)).isoformat())
    args = ap.parse_args()
    url = f"{WIKI_API}?space={args.source}&updated_since={args.since}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {os.environ.get('WIKI_TOKEN', '')}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        pages = json.load(resp)["results"]
    os.makedirs(STAGING, exist_ok=True)
    for p in pages:
        with open(os.path.join(STAGING, f"{p['id']}.md"), "w") as fh:
            fh.write(p["body_markdown"])
    print(f"synced {len(pages)} pages from {args.source} since {args.since}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
