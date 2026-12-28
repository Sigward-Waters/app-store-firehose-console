# app-store-firehose-console

A zero-dependency (Python 3.9+ standard library only) tool that reads Apple's official
new-app XML sitemap, looks each app up through the iTunes Lookup API, scores it 0-100 for
solo/indie signals, and serves a local filter console plus a filter-aware RSS feed.

## Run it

    python3 appstore_firehose.py --poll --limit 600

Then open http://127.0.0.1:8787 (console) or http://127.0.0.1:8787/feed.xml (RSS; every
filter in the console is a URL parameter).

## Reading the whole sitemap

`appstore_firehose.py` reads 8 sitemap files per poll (Apple lists 700-900). To cover everything:

    python3 tools/scan_all.py                 # record every unseen app ID (about 2 minutes)
    python3 tools/enrich_newest.py 5000       # look up the 5000 newest IDs (about 1,200 per minute)
    python3 tools/export_snapshot.py          # write snapshot/apps.json

`snapshot/index.html` is a static page over `snapshot/apps.json` (serve the folder with any
static file server, for example `python3 -m http.server --directory snapshot`).
The page is a poster-style console: the art (face, sun, planet, mountains, galaxy) is drawn
in code on canvases, with no image files. The story of how the project came about, in plain words, is `docs/the-story.md`;
the social thread about it is `docs/threads-post.md`.
`snapshot/apps.json` is a 28 Dec 2026 snapshot of 53,005 apps.

## Known limits

- Apple's sitemap has no dates, and apps with older IDs that released late can be missed when only the
  newest IDs are looked up.
- Between 1 in 8 and 1 in 4 IDs return nothing, depending on the run (likely not sold in the US storefront; unchecked).
- The "indie score" is a heuristic from publisher name, bundle ID, website, price and size.
  Most publishers score high, so it narrows a list only a little.
- The "iPad Universal" filter in the console matches nearly every app (Apple lists iPad
  models for most iPhone apps); the snapshot page uses iPad screenshots instead.
- The SQLite database (`appstore_firehose.db`) is not in the repository; it was 448 MB.
