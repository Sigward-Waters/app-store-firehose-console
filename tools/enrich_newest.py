#!/usr/bin/env python3
"""Look up the N newest (highest trackId) not-yet-looked-up IDs via the iTunes Lookup API.

Usage: python3 tools/enrich_newest.py N [path/to/appstore_firehose.db] [country]
Runs at roughly 1,200 apps per minute; IDs Apple does not return for the
storefront are marked looked up and skipped.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import appstore_firehose as fh  # noqa: E402

n = int(sys.argv[1])
db = sys.argv[2] if len(sys.argv) > 2 else "appstore_firehose.db"
country = sys.argv[3] if len(sys.argv) > 3 else "us"
conn = fh.init_db(db)


def watch():
    last = ""
    while fh.POLL_STATE["running"] or not last:
        s = fh.POLL_STATE["status"]
        if s != last:
            print(s, flush=True)
            last = s
        time.sleep(2)


threading.Thread(target=watch, daemon=True).start()
# max_shards=2 keeps the built-in shard download to a minimum; scan_all.py did the real scan.
fh.poll_apple_firehose(conn, country, max_enrich=n, max_shards=2)
time.sleep(2.5)
print("FINAL", fh.POLL_STATE["status"], "error=", fh.POLL_STATE["error"], flush=True)
