#!/usr/bin/env python3
"""Scan every shard of Apple's new-app sitemap and record unseen app IDs.

The main script reads only 8 shards per poll. This reads them all (in parallel,
no parsing library, regex only) and inserts unseen IDs into seen_ids so that
enrich_newest.py can look them up.

Usage: python3 tools/scan_all.py [path/to/appstore_firehose.db]
"""
import concurrent.futures as cf
import gzip
import os
import re
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import appstore_firehose as fh  # noqa: E402

DB = sys.argv[1] if len(sys.argv) > 1 else "appstore_firehose.db"
idx = fh.http_get_bytes(fh.SITEMAP_INDEX_URL)
shards = [u for u in fh.parse_sitemap_locs(idx) if u.endswith(".xml.gz")]
print("shards", len(shards), flush=True)
pat = re.compile(rb"/id(\d+)")


def grab(u):
    err = None
    for a in range(4):
        try:
            raw = fh.http_get_bytes(u, timeout=60)
            return set(int(x) for x in pat.findall(gzip.decompress(raw)))
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(2 * (a + 1))
    print("FAILED", u, err, flush=True)
    return set()


ids, done, t0 = set(), 0, time.time()
with cf.ThreadPoolExecutor(6) as ex:
    for s in ex.map(grab, shards):
        ids |= s
        done += 1
        if done % 50 == 0:
            print(f"{done}/{len(shards)} shards, {len(ids)} ids, {int(time.time() - t0)}s", flush=True)

conn = fh.init_db(DB)
old = {r[0] for r in conn.execute("SELECT track_id FROM seen_ids")}
new = ids - old
now = fh.utc_now_iso()
conn.executemany(
    "INSERT OR IGNORE INTO seen_ids(track_id, first_seen, looked_up) VALUES (?, ?, 0)",
    [(i, now) for i in new],
)
conn.commit()
print("TOTAL ids", len(ids), "already seen", len(ids & old), "NEW", len(new), flush=True)
if new:
    print("new id range", min(new), max(new), flush=True)
print("SCAN DONE", flush=True)
