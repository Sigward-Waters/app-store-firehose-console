# Threads thread: App Store Firehose (#buildinpublic)

Seven posts; each is under Threads' 500-character limit (count shown). Post them as one thread, in order.

## 1/7  (283 characters)

Apple publishes a public sitemap of new App Store apps: about 900 files, about 176,000 app IDs, no dates, no ranking.

One Python script later: 53,005 of them looked up, scored and filterable, with an RSS feed for any filter. Standard library only. Public repo below.

#buildinpublic

## 2/7  (337 characters)

How it works, in four steps:

1. Every sitemap file is read in parallel (about 2 minutes).
2. IDs go newest first to the free iTunes Lookup API, 100 per call, about 1,200 apps a minute.
3. Each app gets a 0-100 score for "one-person maker" signals.
4. SQLite stores everything. Every filter is a URL, so every filter is also an RSS feed.

## 3/7  (325 characters)

The indie score: personal-name publisher, indie-style bundle ID, own website, paid upfront, small download. Points come off for keyword-stuffed titles and casino/loan/VPN-style slop.

Honest limit: most publishers score high, so it narrows a list only a little.

The scorer is confident. It has never met any of these people.

## 4/7  (295 characters)

The 28 Dec pull: 48,980 new apps released 7-28 Dec. 5,144 are paid upfront, about 1 in 10, so that one filter shrinks a day's list fast.

The page is a poster-style console over that data: release histogram, filters, star and hide buttons, copy-as-text. Stars and hides live in the browser only.

## 5/7  (342 characters)

What went wrong, for the record:

- The original script reads 8 of about 900 sitemap files per poll, roughly 1%. tools/scan_all.py reads them all.
- The "iPad Universal" filter matched 463 of 464 apps. The page uses iPad screenshots instead.
- Roughly 1 in 6 IDs returned nothing from the US store.

Worked around or documented in the README.

## 6/7  (351 characters)

To build the same thing:

git clone https://github.com/Sigward-Waters/app-store-firehose-console
python3 tools/scan_all.py
python3 tools/enrich_newest.py 5000
python3 appstore_firehose.py

Console opens at 127.0.0.1:8787. Pass --country for another storefront. Edit the scorer to hunt for something other than solo devs. Forks welcome.

#buildinpublic

## 7/7  (223 characters)

The page art is code too: flow-field line work drawn on a canvas, no image files. Face, sun, planet, mountains and galaxy are all generated in the browser.

Repo: https://github.com/Sigward-Waters/app-store-firehose-console
