#!/usr/bin/env python3
"""Export the SQLite database to the compact snapshot/apps.json that snapshot/index.html reads.

Usage: python3 tools/export_snapshot.py [db] [out.json] [new_since_utc_date]
Rows are arrays: id, name, developer, bundle, genre index, price, formatted price,
release day, size bytes, indie score, badge indexes, flag bits (1 solo, 2 iPad
screenshots, 4 Mac, 8 new), site, rating, rating count, description (140 chars).
"Paid (...)" and "Lean (...)" badges are dropped (price and size are shown anyway).
"""
import json
import sqlite3
import sys

db = sys.argv[1] if len(sys.argv) > 1 else "appstore_firehose.db"
out = sys.argv[2] if len(sys.argv) > 2 else "snapshot/apps.json"
new_since = sys.argv[3] if len(sys.argv) > 3 else "2026-12-28"

c = sqlite3.connect(db)
c.row_factory = sqlite3.Row
genres, badges, rows = {}, {}, []


def gi(table, key):
    if key not in table:
        table[key] = len(table)
    return table[key]


for r in c.execute("SELECT * FROM apps WHERE dismissed = 0 ORDER BY release_date DESC, track_id DESC"):
    dev = r["supported_devices_json"] or ""
    bd = [gi(badges, b) for b in json.loads(r["indie_badges_json"] or "[]") if not b.startswith(("Paid (", "Lean ("))]
    flags = (
        int(r["is_solo_dev"])
        | (int(r["ipad_screenshots_json"] != "[]") << 1)
        | (int("Mac" in dev) << 2)
        | (int(r["discovered_at"] >= new_since) << 3)
    )
    rows.append([
        r["track_id"], r["track_name"], r["artist_name"], r["bundle_id"], gi(genres, r["primary_genre_name"]),
        r["price"], r["formatted_price"], r["release_date"][:10], r["file_size_bytes"], r["indie_score"], bd, flags,
        r["seller_url"], round(r["average_user_rating"], 1), r["user_rating_count"],
        (r["description"] or "").replace("\n", " ")[:140],
    ])

with open(out, "w") as f:
    f.write(json.dumps({"g": list(genres), "b": list(badges), "r": rows}, ensure_ascii=False, separators=(",", ":")))
print(len(rows), "rows written to", out)
