#!/usr/bin/env python3
"""
Apple App Store New-App Sitemap Firehose + Refinement Console & RSS Server
Zero external dependencies (Python 3.9+ stdlib only).

Polls Apple's official new-app XML sitemap index, decompresses .xml.gz shards,
sorts unseen IDs newest-first, batches metadata lookups against iTunes Lookup API
within Apple's ~20 req/min rate limit, stores results in SQLite, and serves:
  1. Interactive Web Discovery & Refinement Console (http://127.0.0.1:8787)
  2. Live Filter-Aware RSS 2.0 Feed (http://127.0.0.1:8787/feed.xml)
"""

import argparse
import datetime
import gzip
import html
import http.server
import io
import json
import os
import re
import socketserver
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

SITEMAP_INDEX_URL = "https://apps.apple.com/sitemaps_apps_index_new-app_1.xml"
LOOKUP_ENDPOINT = "https://itunes.apple.com/lookup"
USER_AGENT = "AppStoreFirehoseLocal/1.0 (+https://localhost)"

CORPORATE_TOKENS = {
    "inc", "inc.", "llc", "l.l.c.", "ltd", "ltd.", "limited", "corp", "corp.",
    "corporation", "gmbh", "s.r.l.", "srl", "s.a.", "sa", "bv", "b.v.", "ag",
    "pty", "plc", "holdings", "technologies", "technology", "interactive",
    "entertainment", "games", "studios", "studio", "software", "group",
    "media", "labs", "co.", "co", "network", "networks", "digital", "systems",
    "solutions", "ventures", "publishing", "publisher", "international"
}

DEFAULT_SLOP_KEYWORDS = [
    "casino", "slots", "jackpot", "roulette", "poker", "betting",
    "payday loan", "cash advance", "instant loan", "vpn proxy", "super vpn",
    "phone cleaner", "storage cleaner", "ai girlfriend", "tarot reading",
    "horoscope", "zodiac", "ringtone", "wallpaper maker"
]

DB_LOCK = threading.Lock()
POLL_STATE = {
    "running": False,
    "status": "Idle",
    "shards_total": 0,
    "shards_scanned": 0,
    "unseen_found": 0,
    "enriched": 0,
    "target": 0,
    "last_finished": None,
    "error": None,
}


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def init_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    with DB_LOCK:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS seen_ids (
                track_id INTEGER PRIMARY KEY,
                first_seen TEXT NOT NULL,
                looked_up INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS apps (
                track_id INTEGER PRIMARY KEY,
                track_name TEXT NOT NULL,
                artist_name TEXT NOT NULL,
                artist_id INTEGER,
                bundle_id TEXT,
                primary_genre_name TEXT,
                genres_json TEXT,
                price REAL DEFAULT 0.0,
                formatted_price TEXT,
                currency TEXT,
                release_date TEXT,
                current_version_release_date TEXT,
                version TEXT,
                description TEXT,
                release_notes TEXT,
                file_size_bytes INTEGER DEFAULT 0,
                minimum_os_version TEXT,
                artwork_url TEXT,
                screenshots_json TEXT,
                ipad_screenshots_json TEXT,
                supported_devices_json TEXT,
                seller_url TEXT,
                track_view_url TEXT,
                content_advisory_rating TEXT,
                average_user_rating REAL DEFAULT 0.0,
                user_rating_count INTEGER DEFAULT 0,
                indie_score INTEGER DEFAULT 50,
                indie_badges_json TEXT,
                is_solo_dev INTEGER DEFAULT 0,
                discovered_at TEXT NOT NULL,
                starred INTEGER DEFAULT 0,
                dismissed INTEGER DEFAULT 0
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_apps_release ON apps(release_date DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_apps_discovered ON apps(discovered_at DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_apps_score ON apps(indie_score DESC);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_apps_genre ON apps(primary_genre_name);")
        conn.commit()
    return conn


def compute_indie_signals(app: dict) -> tuple[int, list[str], int]:
    """Heuristic scorer to surface solo/indie projects and demote template spam."""
    score = 50
    badges = []
    is_solo = 0

    artist = (app.get("artistName") or "").strip()
    title = (app.get("trackName") or "").strip()
    bundle = (app.get("bundleId") or "").lower().strip()
    seller_url = (app.get("sellerUrl") or "").lower().strip()
    desc = (app.get("description") or "").lower()
    price = float(app.get("price") or 0.0)
    size_bytes = int(app.get("fileSizeBytes") or 0)

    artist_tokens = [t.strip(".,()[]") for t in artist.lower().split() if t.strip(".,()[]")]
    has_corp = any(tok in CORPORATE_TOKENS for tok in artist_tokens)

    # Personal name pattern: 2 to 3 words, no corporate suffix, mostly alphabetic
    if (
        not has_corp
        and 2 <= len(artist_tokens) <= 3
        and all(re.match(r"^[a-zA-Z\-']+$", t) for t in artist_tokens)
    ):
        score += 18
        is_solo = 1
        badges.append("Solo Dev Name")
    elif not has_corp and len(artist_tokens) == 1 and len(artist) >= 3:
        score += 6
        is_solo = 1
        badges.append("Indie Handle")

    # Bundle ID cues
    if bundle.startswith(("me.", "dev.", "io.github.", "app.", "xyz.", "net.")):
        score += 10
        badges.append("Indie Bundle ID")
    elif len(artist_tokens) >= 2:
        joined = "".join(artist_tokens[:2])
        if joined and joined in bundle.replace(".", ""):
            score += 8
            badges.append("Personal Domain ID")

    # Seller URL cues
    if seller_url:
        if any(h in seller_url for h in ("github.com", "github.io", "gitlab.com", "itch.io", "mastodon")):
            score += 14
            badges.append("Code/Indie Host")
        elif not any(h in seller_url for h in ("sites.google.com", "facebook.com", "wixsite.com", "blogspot.com")):
            score += 6
            badges.append("Custom Website")

    # Monetization & binary size cues
    if price > 0:
        score += 12
        badges.append(f"Paid ({app.get('formattedPrice', '$')})")

    if 0 < size_bytes <= 30 * 1024 * 1024:
        score += 7
        mb = max(1, round(size_bytes / (1024 * 1024)))
        badges.append(f"Lean ({mb} MB)")

    # ASO keyword stuffing penalty in title
    if ":" in title or " - " in title:
        sep = ":" if ":" in title else " - "
        subtitle = title.split(sep, 1)[1].strip()
        if len(subtitle) > 42:
            score -= 14
            badges.append("ASO Subtitle Bloat")

    # Slop keyword check
    combined = f"{title.lower()} {desc[:800]}"
    hits = [kw for kw in DEFAULT_SLOP_KEYWORDS if kw in combined]
    if hits:
        score -= min(35, 15 * len(hits))
        badges.append(f"Slop Flag: {hits[0]}")

    score = max(0, min(100, score))
    return score, badges, is_solo


def http_get_bytes(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_sitemap_locs(xml_bytes: bytes) -> list[str]:
    root = ET.fromstring(xml_bytes)
    locs = []
    for elem in root.iter():
        if elem.tag.endswith("loc") and elem.text:
            locs.append(elem.text.strip())
    return locs


def poll_apple_firehose(
    conn: sqlite3.Connection,
    country: str = "us",
    max_enrich: int = 500,
    max_shards: int = 8,
    batch_size: int = 100,
    delay_sec: float = 3.2,
):
    if POLL_STATE["running"]:
        return
    POLL_STATE.update({
        "running": True,
        "status": "Fetching Apple new-app sitemap index...",
        "shards_total": 0,
        "shards_scanned": 0,
        "unseen_found": 0,
        "enriched": 0,
        "target": max_enrich,
        "error": None,
    })

    try:
        index_bytes = http_get_bytes(SITEMAP_INDEX_URL)
        shard_urls = [u for u in parse_sitemap_locs(index_bytes) if u.endswith(".xml.gz") or u.endswith(".xml")]
        # Reverse order often places newer incremental shards near the end; scan both ends
        if len(shard_urls) > max_shards:
            half = max(1, max_shards // 2)
            shard_urls = shard_urls[:half] + shard_urls[-half:]

        POLL_STATE["shards_total"] = len(shard_urls)
        discovered_ids: set[int] = set()

        for idx, shard_url in enumerate(shard_urls, 1):
            POLL_STATE["status"] = f"Downloading shard {idx}/{len(shard_urls)}..."
            raw = http_get_bytes(shard_url)
            if shard_url.endswith(".gz"):
                raw = gzip.decompress(raw)
            locs = parse_sitemap_locs(raw)
            for loc in locs:
                m = re.search(r"/id(\d+)", loc)
                if m:
                    discovered_ids.add(int(m.group(1)))
            POLL_STATE["shards_scanned"] = idx

        now_iso = utc_now_iso()
        with DB_LOCK:
            existing_rows = conn.execute("SELECT track_id, looked_up FROM seen_ids").fetchall()
            existing_map = {r["track_id"]: r["looked_up"] for r in existing_rows}

            new_to_insert = [(tid, now_iso, 0) for tid in discovered_ids if tid not in existing_map]
            if new_to_insert:
                conn.executemany(
                    "INSERT OR IGNORE INTO seen_ids (track_id, first_seen, looked_up) VALUES (?, ?, ?)",
                    new_to_insert,
                )
                conn.commit()

            unlooked_rows = conn.execute(
                "SELECT track_id FROM seen_ids WHERE looked_up = 0 ORDER BY track_id DESC LIMIT ?",
                (max_enrich,),
            ).fetchall()
            to_lookup = [r["track_id"] for r in unlooked_rows]

        POLL_STATE["unseen_found"] = len(to_lookup)
        POLL_STATE["target"] = len(to_lookup)

        if not to_lookup:
            POLL_STATE["status"] = "Up to date (no new unindexed IDs)."
            POLL_STATE["last_finished"] = utc_now_iso()
            return

        enriched_count = 0
        for i in range(0, len(to_lookup), batch_size):
            batch = to_lookup[i : i + batch_size]
            POLL_STATE["status"] = f"Enriching metadata batch {i + 1}–{i + len(batch)} of {len(to_lookup)}..."
            ids_param = ",".join(str(x) for x in batch)
            url = f"{LOOKUP_ENDPOINT}?id={ids_param}&country={urllib.parse.quote(country)}&entity=software"

            payload = None
            for attempt in range(3):
                try:
                    raw_json = http_get_bytes(url, timeout=30)
                    payload = json.loads(raw_json.decode("utf-8"))
                    break
                except urllib.error.HTTPError as he:
                    if he.code in (403, 429):
                        POLL_STATE["status"] = f"Rate-limited ({he.code}), cooling down 30s..."
                        time.sleep(30)
                    else:
                        raise

            if payload is None:
                continue

            results = payload.get("results", [])
            rows_to_upsert = []
            for item in results:
                if item.get("wrapperType") != "software":
                    continue
                tid = item.get("trackId")
                if not tid:
                    continue
                score, badges, is_solo = compute_indie_signals(item)
                rows_to_upsert.append((
                    tid,
                    item.get("trackName") or f"App {tid}",
                    item.get("artistName") or "Unknown Developer",
                    item.get("artistId"),
                    item.get("bundleId") or "",
                    item.get("primaryGenreName") or "Uncategorized",
                    json.dumps(item.get("genres") or []),
                    float(item.get("price") or 0.0),
                    item.get("formattedPrice") or "Free",
                    item.get("currency") or "USD",
                    item.get("releaseDate") or now_iso,
                    item.get("currentVersionReleaseDate") or item.get("releaseDate") or now_iso,
                    item.get("version") or "1.0",
                    item.get("description") or "",
                    item.get("releaseNotes") or "",
                    int(item.get("fileSizeBytes") or 0),
                    item.get("minimumOsVersion") or "",
                    item.get("artworkUrl512") or item.get("artworkUrl100") or "",
                    json.dumps((item.get("screenshotUrls") or [])[:5]),
                    json.dumps((item.get("ipadScreenshotUrls") or [])[:3]),
                    json.dumps(item.get("supportedDevices") or []),
                    item.get("sellerUrl") or "",
                    item.get("trackViewUrl") or f"https://apps.apple.com/{country}/app/id{tid}",
                    item.get("contentAdvisoryRating") or "4+",
                    float(item.get("averageUserRating") or 0.0),
                    int(item.get("userRatingCount") or 0),
                    score,
                    json.dumps(badges),
                    is_solo,
                    now_iso,
                ))

            with DB_LOCK:
                if rows_to_upsert:
                    conn.executemany("""
                        INSERT INTO apps (
                            track_id, track_name, artist_name, artist_id, bundle_id,
                            primary_genre_name, genres_json, price, formatted_price, currency,
                            release_date, current_version_release_date, version, description,
                            release_notes, file_size_bytes, minimum_os_version, artwork_url,
                            screenshots_json, ipad_screenshots_json, supported_devices_json,
                            seller_url, track_view_url, content_advisory_rating,
                            average_user_rating, user_rating_count, indie_score,
                            indie_badges_json, is_solo_dev, discovered_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(track_id) DO UPDATE SET
                            track_name=excluded.track_name,
                            artist_name=excluded.artist_name,
                            price=excluded.price,
                            formatted_price=excluded.formatted_price,
                            version=excluded.version,
                            description=excluded.description,
                            file_size_bytes=excluded.file_size_bytes,
                            artwork_url=excluded.artwork_url,
                            screenshots_json=excluded.screenshots_json,
                            seller_url=excluded.seller_url,
                            average_user_rating=excluded.average_user_rating,
                            user_rating_count=excluded.user_rating_count,
                            indie_score=excluded.indie_score,
                            indie_badges_json=excluded.indie_badges_json,
                            is_solo_dev=excluded.is_solo_dev
                    """, rows_to_upsert)

                conn.executemany(
                    "UPDATE seen_ids SET looked_up = 1 WHERE track_id = ?",
                    [(tid,) for tid in batch],
                )
                conn.commit()

            enriched_count += len(rows_to_upsert)
            POLL_STATE["enriched"] = enriched_count
            if i + batch_size < len(to_lookup):
                time.sleep(delay_sec)

        POLL_STATE["status"] = f"Done. Enriched {enriched_count} apps."
        POLL_STATE["last_finished"] = utc_now_iso()
    except Exception as exc:
        POLL_STATE["error"] = str(exc)
        POLL_STATE["status"] = f"Error: {exc}"
    finally:
        POLL_STATE["running"] = False


def query_apps(conn: sqlite3.Connection, params: dict) -> list[dict]:
    clauses = ["dismissed = 0"]
    args: list = []

    q = (params.get("q") or "").strip()
    if q:
        for token in q.split():
            clauses.append("(track_name LIKE ? OR artist_name LIKE ? OR description LIKE ? OR bundle_id LIKE ?)")
            like = f"%{token}%"
            args.extend([like, like, like, like])

    exclude = (params.get("exclude") or "").strip()
    if exclude:
        for term in [t.strip() for t in exclude.split(",") if t.strip()]:
            clauses.append("(track_name NOT LIKE ? AND artist_name NOT LIKE ? AND description NOT LIKE ?)")
            like = f"%{term}%"
            args.extend([like, like, like])

    category = (params.get("category") or "").strip()
    if category and category != "ALL":
        clauses.append("primary_genre_name = ?")
        args.append(category)

    price_mode = (params.get("price_mode") or "all").strip()
    if price_mode == "free":
        clauses.append("price = 0")
    elif price_mode == "paid":
        clauses.append("price > 0")
    elif price_mode == "paid_under_5":
        clauses.append("price > 0 AND price <= 5.0")

    if params.get("solo_only") == "1":
        clauses.append("is_solo_dev = 1")

    if params.get("has_site") == "1":
        clauses.append("seller_url != ''")

    if params.get("starred") == "1":
        clauses.append("starred = 1")

    min_score = params.get("min_score")
    if min_score and str(min_score).isdigit():
        clauses.append("indie_score >= ?")
        args.append(int(min_score))

    max_mb = params.get("max_mb")
    if max_mb:
        try:
            mb_val = float(max_mb)
            if mb_val > 0:
                clauses.append("file_size_bytes > 0 AND file_size_bytes <= ?")
                args.append(int(mb_val * 1024 * 1024))
        except ValueError:
            pass

    days = params.get("days")
    if days and str(days).isdigit() and int(days) > 0:
        cutoff = (
            datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=int(days))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        clauses.append("release_date >= ?")
        args.append(cutoff)

    platform = (params.get("platform") or "all").strip()
    if platform == "ipad":
        clauses.append("(ipad_screenshots_json != '[]' OR supported_devices_json LIKE '%iPad%')")
    elif platform == "mac":
        clauses.append("supported_devices_json LIKE '%Mac%'")

    sort_map = {
        "release_desc": "release_date DESC, track_id DESC",
        "discovered_desc": "discovered_at DESC, track_id DESC",
        "indie_desc": "indie_score DESC, release_date DESC",
        "size_asc": "CASE WHEN file_size_bytes > 0 THEN file_size_bytes ELSE 999999999999 END ASC",
        "rating_desc": "average_user_rating DESC, user_rating_count DESC",
    }
    order_sql = sort_map.get(params.get("sort") or "release_desc", sort_map["release_desc"])

    try:
        limit = min(500, max(1, int(params.get("limit") or 120)))
    except ValueError:
        limit = 120

    sql = f"SELECT * FROM apps WHERE {' AND '.join(clauses)} ORDER BY {order_sql} LIMIT ?"
    args.append(limit)

    with DB_LOCK:
        rows = conn.execute(sql, args).fetchall()

    items = []
    for r in rows:
        d = dict(r)
        d["genres"] = json.loads(d.pop("genres_json") or "[]")
        d["screenshots"] = json.loads(d.pop("screenshots_json") or "[]")
        d["ipad_screenshots"] = json.loads(d.pop("ipad_screenshots_json") or "[]")
        d["indie_badges"] = json.loads(d.pop("indie_badges_json") or "[]")
        d.pop("supported_devices_json", None)
        items.append(d)
    return items


def build_rss_xml(items: list[dict], feed_url: str) -> bytes:
    rss = ET.Element("rss", version="2.0", attrib={"xmlns:atom": "http://www.w3.org/2005/Atom"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "App Store New Releases Firehose (Filtered)"
    ET.SubElement(channel, "link").text = feed_url
    ET.SubElement(channel, "description").text = (
        "Zero-middleman App Store discovery feed generated directly from Apple's new-app XML sitemaps."
    )
    ET.SubElement(channel, "lastBuildDate").text = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%a, %d %b %Y %H:%M:%S +0000"
    )
    ET.SubElement(
        channel,
        "{http://www.w3.org/2005/Atom}link",
        href=feed_url,
        rel="self",
        type="application/rss+xml",
    )

    for app in items:
        item = ET.SubElement(channel, "item")
        badges = ", ".join(app.get("indie_badges") or [])
        size_mb = round((app.get("file_size_bytes") or 0) / (1024 * 1024), 1)
        title = f"{app['track_name']} ({app['formatted_price']}) — {app['artist_name']}"
        ET.SubElement(item, "title").text = title
        ET.SubElement(item, "link").text = app["track_view_url"]
        guid = ET.SubElement(item, "guid", isPermaLink="false")
        guid.text = f"apple-appstore-{app['track_id']}"

        for g in app.get("genres") or []:
            ET.SubElement(item, "category").text = g

        try:
            dt = datetime.datetime.strptime(app["release_date"][:19], "%Y-%m-%dT%H:%M:%S").replace(
                tzinfo=datetime.timezone.utc
            )
            ET.SubElement(item, "pubDate").text = dt.strftime("%a, %d %b %Y %H:%M:%S +0000")
        except Exception:
            pass

        shots_html = "".join(
            f'<img src="{html.escape(u)}" style="max-height:280px;margin-right:8px;border-radius:8px;" />'
            for u in (app.get("screenshots") or [])[:3]
        )
        desc_html = (
            f'<p><img src="{html.escape(app["artwork_url"])}" width="72" height="72" '
            f'style="border-radius:16px;vertical-align:middle;margin-right:12px;" />'
            f'<strong>{html.escape(app["track_name"])}</strong> by {html.escape(app["artist_name"])}<br/>'
            f'Category: {html.escape(app["primary_genre_name"])} | Price: {html.escape(app["formatted_price"])} | '
            f'Size: {size_mb} MB | Indie Score: {app["indie_score"]}/100'
            f'{(" (" + html.escape(badges) + ")") if badges else ""}</p>'
            f'<p>Bundle ID: <code>{html.escape(app["bundle_id"])}</code></p>'
            f'<p>{html.escape(app["description"]).replace(chr(10), "<br/>")}</p>'
            f'<div>{shots_html}</div>'
        )
        ET.SubElement(item, "description").text = desc_html

    xml_buf = io.BytesIO()
    ET.ElementTree(rss).write(xml_buf, encoding="utf-8", xml_declaration=True)
    return xml_buf.getvalue()


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>App Store New-App Firehose</title>
<style>
  :root {
    --bg: #0c0e12; --panel: #141820; --card: #191e28; --border: #283040;
    --text: #e8ecf4; --muted: #8e99ad; --accent: #38bdf8; --green: #34d399;
    --amber: #fbbf24; --red: #f87171;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", Inter, sans-serif; background: var(--bg); color: var(--text); }
  header { position: sticky; top: 0; z-index: 20; background: rgba(12,14,18,0.92); backdrop-filter: blur(10px); border-bottom: 1px solid var(--border); padding: 12px 20px; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }
  .brand { font-weight: 700; font-size: 16px; display: flex; align-items: center; gap: 10px; }
  .pill { font-size: 11px; padding: 3px 8px; border-radius: 999px; background: #1e293b; color: var(--accent); border: 1px solid #334155; }
  .layout { display: grid; grid-template-columns: 310px 1fr; min-height: calc(100vh - 54px); }
  @media (max-width: 900px) { .layout { grid-template-columns: 1fr; } }
  aside { background: var(--panel); border-right: 1px solid var(--border); padding: 16px; display: flex; flex-direction: column; gap: 14px; }
  .field label { display: block; font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); margin-bottom: 5px; font-weight: 600; }
  input[type="text"], input[type="number"], select { width: 100%; background: var(--bg); border: 1px solid var(--border); color: var(--text); padding: 8px 10px; border-radius: 7px; font-size: 13px; }
  input:focus, select:focus { outline: none; border-color: var(--accent); }
  .check { display: flex; align-items: center; gap: 8px; font-size: 13px; cursor: pointer; user-select: none; }
  .chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }
  .chip { font-size: 11px; background: #1f2633; border: 1px solid var(--border); color: var(--muted); padding: 3px 7px; border-radius: 5px; cursor: pointer; }
  .chip:hover { color: var(--text); border-color: var(--accent); }
  button.primary { background: var(--accent); color: #05131d; border: none; font-weight: 700; padding: 8px 14px; border-radius: 7px; cursor: pointer; font-size: 13px; }
  button.secondary { background: #1f2633; color: var(--text); border: 1px solid var(--border); padding: 7px 11px; border-radius: 7px; cursor: pointer; font-size: 12px; }
  button.secondary:hover { border-color: var(--accent); }
  main { padding: 18px 22px; }
  .rss-bar { background: var(--panel); border: 1px solid var(--border); border-radius: 9px; padding: 10px 14px; margin-bottom: 16px; display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; }
  .rss-url { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: var(--green); overflow-x: auto; white-space: nowrap; max-width: 68ch; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); gap: 14px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 11px; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
  .card-head { display: flex; gap: 12px; align-items: flex-start; }
  .icon { width: 58px; height: 58px; border-radius: 13px; background: #0f131a; flex-shrink: 0; object-fit: cover; border: 1px solid var(--border); }
  .title { font-weight: 700; font-size: 15px; line-height: 1.25; color: var(--text); text-decoration: none; }
  .title:hover { color: var(--accent); }
  .dev { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .meta { display: flex; flex-wrap: wrap; gap: 6px; font-size: 11px; }
  .tag { padding: 2px 7px; border-radius: 5px; background: #12161f; border: 1px solid var(--border); color: var(--muted); }
  .tag.score-hi { color: var(--green); border-color: rgba(52,211,153,0.35); }
  .tag.score-mid { color: var(--amber); border-color: rgba(251,191,36,0.35); }
  .tag.badge { color: #bae6fd; background: rgba(56,189,248,0.1); border-color: rgba(56,189,248,0.25); }
  .desc { font-size: 12.5px; line-height: 1.45; color: #c7d0e0; display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; overflow: hidden; white-space: pre-line; }
  .shots { display: flex; gap: 6px; overflow-x: auto; padding-bottom: 2px; }
  .shots img { height: 130px; border-radius: 7px; border: 1px solid var(--border); }
  .card-foot { margin-top: auto; display: flex; justify-content: space-between; align-items: center; padding-top: 6px; border-top: 1px solid #222836; font-size: 11px; color: var(--muted); }
  .actions { display: flex; gap: 6px; }
  .star-on { color: var(--amber) !important; border-color: var(--amber) !important; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>App Store Sitemap Firehose</span>
    <span class="pill" id="statsPill">Loading...</span>
  </div>
  <div style="display:flex;gap:8px;align-items:center;">
    <span id="pollStatus" style="font-size:12px;color:var(--muted);"></span>
    <input type="number" id="pollLimit" value="400" min="50" max="3000" step="50" style="width:82px;" title="Max unseen IDs to enrich per poll"/>
    <button class="primary" onclick="triggerPoll()">Poll Apple Sitemap</button>
  </div>
</header>

<div class="layout">
  <aside>
    <div class="field">
      <label>Include Keywords (AND)</label>
      <input type="text" id="q" placeholder="e.g. synth tracker midi" oninput="debouncedLoad()"/>
    </div>
    <div class="field">
      <label>Exclude Slop Keywords (Comma-separated)</label>
      <input type="text" id="exclude" value="casino, slots, loan, vpn, ai girlfriend, cleaner" oninput="debouncedLoad()"/>
      <div class="chips">
        <span class="chip" onclick="addExclude('ai chat, chatgpt, wrapper')">+ AI Wrappers</span>
        <span class="chip" onclick="addExclude('crypto, forex, trading, nft')">+ Crypto/Forex</span>
        <span class="chip" onclick="addExclude('tarot, horoscope, zodiac')">+ Astrology</span>
        <span class="chip" onclick="document.getElementById('exclude').value='';loadApps()">Clear</span>
      </div>
    </div>
    <div class="field">
      <label>Category</label>
      <select id="category" onchange="loadApps()"><option value="ALL">All Categories</option></select>
    </div>
    <div class="field">
      <label>Pricing Model</label>
      <select id="price_mode" onchange="loadApps()">
        <option value="all">All (Free & Paid)</option>
        <option value="paid">Paid Upfront Only (High Indie Signal)</option>
        <option value="paid_under_5">Paid Upfront ($0.99 – $4.99)</option>
        <option value="free">Free Only</option>
      </select>
    </div>
    <div class="field">
      <label>Sort Order</label>
      <select id="sort" onchange="loadApps()">
        <option value="release_desc">True App Store Release Date (Newest)</option>
        <option value="indie_desc">Indie / Solo-Dev Signal Score</option>
        <option value="discovered_desc">Sitemap Discovery Time</option>
        <option value="size_asc">Smallest Binary Size (Lean Native)</option>
        <option value="rating_desc">Highest User Rating</option>
      </select>
    </div>
    <div class="field">
      <label>Original Launch Window</label>
      <select id="days" onchange="loadApps()">
        <option value="0">All Indexed Releases</option>
        <option value="1">Last 24 Hours</option>
        <option value="3">Last 3 Days</option>
        <option value="7">Last 7 Days</option>
        <option value="30">Last 30 Days</option>
      </select>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
      <div class="field">
        <label>Min Indie Score</label>
        <input type="number" id="min_score" value="0" min="0" max="100" oninput="debouncedLoad()"/>
      </div>
      <div class="field">
        <label>Max Size (MB)</label>
        <input type="number" id="max_mb" placeholder="Any" min="1" oninput="debouncedLoad()"/>
      </div>
    </div>
    <div class="field">
      <label>Platform Support</label>
      <select id="platform" onchange="loadApps()">
        <option value="all">All iOS Devices</option>
        <option value="ipad">iPad Universal</option>
        <option value="mac">Apple Silicon Mac Compatible</option>
      </select>
    </div>
    <label class="check"><input type="checkbox" id="solo_only" onchange="loadApps()"/> Solo / Non-Corporate Dev Name Only</label>
    <label class="check"><input type="checkbox" id="has_site" onchange="loadApps()"/> Has Developer Website</label>
    <label class="check"><input type="checkbox" id="starred" onchange="loadApps()"/> Starred Gems Only</label>
  </aside>

  <main>
    <div class="rss-bar">
      <div>
        <div style="font-size:11px;color:var(--muted);margin-bottom:2px;">LIVE FILTERED RSS 2.0 FEED URL</div>
        <div class="rss-url" id="rssUrl"></div>
      </div>
      <div style="display:flex;gap:8px;">
        <button class="secondary" onclick="copyRss()">Copy RSS URL</button>
        <a id="rssOpen" href="/feed.xml" target="_blank"><button class="secondary">Open XML</button></a>
      </div>
    </div>
    <div class="grid" id="grid"></div>
  </main>
</div>

<script>
let timer = null;
function debouncedLoad() {
  clearTimeout(timer);
  timer = setTimeout(loadApps, 220);
}

function addExclude(terms) {
  const el = document.getElementById('exclude');
  const cur = el.value.trim();
  el.value = cur ? cur + ', ' + terms : terms;
  loadApps();
}

function buildQueryParams() {
  const p = new URLSearchParams();
  const fields = ['q', 'exclude', 'category', 'price_mode', 'sort', 'days', 'min_score', 'max_mb', 'platform'];
  fields.forEach(f => {
    const v = document.getElementById(f).value.trim();
    if (v && v !== 'ALL' && v !== 'all' && v !== '0') p.set(f, v);
  });
  if (document.getElementById('solo_only').checked) p.set('solo_only', '1');
  if (document.getElementById('has_site').checked) p.set('has_site', '1');
  if (document.getElementById('starred').checked) p.set('starred', '1');
  return p.toString();
}

function esc(s) {
  return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

async function loadMeta() {
  const res = await fetch('/api/meta');
  const data = await res.json();
  document.getElementById('statsPill').textContent = `${data.enriched_total.toLocaleString()} indexed / ${data.seen_total.toLocaleString()} sitemap IDs`;
  const sel = document.getElementById('category');
  const current = sel.value;
  sel.innerHTML = '<option value="ALL">All Categories</option>' +
    data.categories.map(c => `<option value="${esc(c.name)}">${esc(c.name)} (${c.count})</option>`).join('');
  if (current) sel.value = current;
}

async function loadApps() {
  const qs = buildQueryParams();
  const rssFull = `${location.origin}/feed.xml${qs ? '?' + qs : ''}`;
  document.getElementById('rssUrl').textContent = rssFull;
  document.getElementById('rssOpen').href = rssFull;

  const res = await fetch(`/api/apps?${qs}`);
  const data = await res.json();
  const grid = document.getElementById('grid');

  if (!data.items.length) {
    grid.innerHTML = `<div style="color:var(--muted);padding:24px;">No apps match current filters. Click <strong>Poll Apple Sitemap</strong> at top right to pull fresh releases, or loosen filters.</div>`;
    return;
  }

  grid.innerHTML = data.items.map(app => {
    const mb = app.file_size_bytes ? (app.file_size_bytes / (1024*1024)).toFixed(1) + ' MB' : '';
    const scoreCls = app.indie_score >= 68 ? 'score-hi' : (app.indie_score >= 50 ? 'score-mid' : '');
    const badges = (app.indie_badges || []).map(b => `<span class="tag badge">${esc(b)}</span>`).join('');
    const shots = (app.screenshots || []).slice(0, 3).map(u => `<img loading="lazy" src="${esc(u)}"/>`).join('');
    const rel = (app.release_date || '').slice(0, 10);
    return `
      <div class="card" id="card-${app.track_id}">
        <div class="card-head">
          <img class="icon" src="${esc(app.artwork_url)}" alt=""/>
          <div style="min-width:0;flex:1;">
            <a class="title" href="${esc(app.track_view_url)}" target="_blank" rel="noopener">${esc(app.track_name)}</a>
            <div class="dev">${esc(app.artist_name)} · <span style="opacity:0.75">${esc(app.bundle_id)}</span></div>
          </div>
        </div>
        <div class="meta">
          <span class="tag ${scoreCls}">Indie ${app.indie_score}/100</span>
          <span class="tag">${esc(app.formatted_price)}</span>
          <span class="tag">${esc(app.primary_genre_name)}</span>
          ${mb ? `<span class="tag">${mb}</span>` : ''}
          ${badges}
        </div>
        <div class="desc">${esc(app.description)}</div>
        ${shots ? `<div class="shots">${shots}</div>` : ''}
        <div class="card-foot">
          <span>Released ${esc(rel)} · ID ${app.track_id}</span>
          <div class="actions">
            ${app.seller_url ? `<a href="${esc(app.seller_url)}" target="_blank" rel="noopener"><button class="secondary">Site</button></a>` : ''}
            <button class="secondary ${app.starred ? 'star-on' : ''}" onclick="toggleFlag(${app.track_id}, 'starred', ${app.starred ? 0 : 1})">★</button>
            <button class="secondary" onclick="toggleFlag(${app.track_id}, 'dismissed', 1)" title="Hide">✕</button>
          </div>
        </div>
      </div>`;
  }).join('');
}

async function toggleFlag(id, field, val) {
  await fetch('/api/flag', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({track_id: id, field, value: val})
  });
  loadApps();
}

async function triggerPoll() {
  const limit = parseInt(document.getElementById('pollLimit').value || '400', 10);
  await fetch('/api/poll', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({limit})
  });
  watchPoll();
}

async function watchPoll() {
  const res = await fetch('/api/poll_status');
  const st = await res.json();
  document.getElementById('pollStatus').textContent = st.status;
  if (st.running) {
    setTimeout(watchPoll, 1500);
  } else {
    loadMeta();
    loadApps();
  }
}

function copyRss() {
  navigator.clipboard.writeText(document.getElementById('rssUrl').textContent);
}

loadMeta().then(loadApps);
watchPoll();
</script>
</body>
</html>
"""


class FirehoseHandler(http.server.BaseHTTPRequestHandler):
    conn: sqlite3.Connection = None
    country: str = "us"

    def log_message(self, fmt, *args):
        pass

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if parsed.path == "/":
            self._send_bytes(HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif parsed.path == "/api/apps":
            items = query_apps(self.conn, params)
            self._send_bytes(json.dumps({"items": items}).encode("utf-8"), "application/json")
        elif parsed.path == "/api/meta":
            with DB_LOCK:
                seen_total = self.conn.execute("SELECT COUNT(*) FROM seen_ids").fetchone()[0]
                enriched_total = self.conn.execute("SELECT COUNT(*) FROM apps WHERE dismissed = 0").fetchone()[0]
                cats = self.conn.execute(
                    "SELECT primary_genre_name AS name, COUNT(*) AS count FROM apps WHERE dismissed = 0 "
                    "GROUP BY primary_genre_name ORDER BY count DESC"
                ).fetchall()
            payload = {
                "seen_total": seen_total,
                "enriched_total": enriched_total,
                "categories": [dict(c) for c in cats],
            }
            self._send_bytes(json.dumps(payload).encode("utf-8"), "application/json")
        elif parsed.path == "/api/poll_status":
            self._send_bytes(json.dumps(POLL_STATE).encode("utf-8"), "application/json")
        elif parsed.path == "/feed.xml":
            items = query_apps(self.conn, params)
            host = self.headers.get("Host") or "127.0.0.1:8787"
            feed_url = f"http://{host}{self.path}"
            xml_bytes = build_rss_xml(items, feed_url)
            self._send_bytes(xml_bytes, "application/rss+xml; charset=utf-8")
        else:
            self._send_bytes(b"Not Found", "text/plain", 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

        if parsed.path == "/api/poll":
            limit = min(5000, max(50, int(body.get("limit") or 400)))
            threading.Thread(
                target=poll_apple_firehose,
                args=(self.conn, self.country, limit),
                daemon=True,
            ).start()
            self._send_bytes(json.dumps({"ok": True}).encode("utf-8"), "application/json")
        elif parsed.path == "/api/flag":
            tid = int(body.get("track_id") or 0)
            field = body.get("field")
            val = 1 if int(body.get("value") or 0) else 0
            if tid and field in ("starred", "dismissed"):
                with DB_LOCK:
                    self.conn.execute(f"UPDATE apps SET {field} = ? WHERE track_id = ?", (val, tid))
                    self.conn.commit()
            self._send_bytes(json.dumps({"ok": True}).encode("utf-8"), "application/json")
        else:
            self._send_bytes(b"Not Found", "text/plain", 404)


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description="Apple App Store New-App Sitemap Firehose")
    parser.add_argument("--port", type=int, default=8787, help="Local HTTP server port (default: 8787)")
    parser.add_argument("--db", default="appstore_firehose.db", help="SQLite database path")
    parser.add_argument("--country", default="us", help="App Store storefront country code (default: us)")
    parser.add_argument("--poll", action="store_true", help="Run an immediate sitemap poll on startup")
    parser.add_argument("--limit", type=int, default=500, help="Max new IDs to enrich per poll (default: 500)")
    parser.add_argument("--interval-min", type=int, default=0, help="Auto-poll interval in minutes (0 = disabled)")
    args = parser.parse_args()

    conn = init_db(args.db)
    FirehoseHandler.conn = conn
    FirehoseHandler.country = args.country

    if args.poll:
        threading.Thread(
            target=poll_apple_firehose,
            args=(conn, args.country, args.limit),
            daemon=True,
        ).start()

    if args.interval_min > 0:
        def scheduler():
            while True:
                time.sleep(args.interval_min * 60)
                poll_apple_firehose(conn, args.country, args.limit)
        threading.Thread(target=scheduler, daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), FirehoseHandler)
    print(f"Firehose Console: http://127.0.0.1:{args.port}")
    print(f"Live RSS Feed:    http://127.0.0.1:{args.port}/feed.xml")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")


if __name__ == "__main__":
    main()
