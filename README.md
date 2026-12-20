# Wine Scanner

Compare a restaurant wine list by price, review count, rating and markup. Try the live Left Bank Vail list or either sample menu without an account or API key.

## Run locally

Use Python 3.11 and install Poppler and Tesseract with English language data. On Debian or Ubuntu run `sudo apt install poppler-utils tesseract-ocr`. The Streamlit deployment package list is in `packages.txt`.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
streamlit run app.py
```

Run `python -m unittest -v` from this directory. Tests exercise PDF and OCR tools, Streamlit interactions, parsing, and simulated network responses.

## Compare wines

1. Upload a PDF, JPEG, PNG, WebP or saved CSV, take a photo, or paste a public HTTPS link to a file or static menu page. Use a screenshot for pages requiring JavaScript or sign-in. The file limit is 16 MB and PDFs support up to 200 pages. PDFs over 10 pages run locally even when an AI provider is selected. The scanner reads photos, scanned pages and fragmented PDF text with local OCR. Select **Read PDF pages as pictures** to force OCR when a PDF has missing or scrambled lines. This takes longer. Use **View extracted text** in Review to inspect the OCR output. For two-column photos, frame the page straight on with both columns and the gap visible. For multi-page local results, filter by PDF viewer page number before or after lookup. Printed page numbers may differ. Glass and bottle offers can appear as separate entries.
2. On structured HTML wine tables, the scanner reads rows and section markers directly even if AI was selected. Review and edit extracted wines. Dessert is off by default. Select it under **Advanced Filters → Style** to include it. Narrow the list by style, search text and maximum price before requesting any online matches. Local parsing works best with one wine per line ending in a USD price. Check multi-column lists, serving sizes and vintages. When two prices are separated by a slash or pipe, the last is treated as the bottle price.
3. Explore the selected wines. Filter again, compare chart axes, sort the table or download the filtered rows. Markup is menu price divided by retail price. Missing ratings stay visible until a minimum rating is selected. CSV imports require `name` and `menu_price` columns.

### Quick filters

Review and Compare start with **Pair With**, **Wine Type** and **Max Price**. Section, serving size and country appear when the menu provides relevant choices. Review filters narrow the entries sent to lookup. Open **Advanced Filters** for text search, style, PDF pages and, on Compare, rating, region, district and chart settings.

Wine Type uses grape names from the menu, section headings, imported grape fields and available match labels. It recognizes common aliases such as Shiraz for Syrah and a limited set of appellations such as Barolo for Nebbiolo. A blend can match any listed grape. Unknown varieties remain visible until a grape is selected.

### Value and pairings

Choose **Best value** to sort by a 0–100 estimate. Up to 60 points reflect ratings adjusted toward 3.7 for sparse reviews. Up to 40 reflect menu cost per 750 ml, assuming five glasses per bottle. Where comparable retail data exists for a standard bottle, markup accounts for 20 of the 40 cost points. Missing prices, unsupported sizes and unrated wines get no score. Filtering keeps the scores consistent.

Try **Pair With** using steak, sushi or mushroom risotto. It searches pairing notes and local suggestions based on grape, style and label. These are broad suggestions. On phones, results default to paginated cards. Toggle **Cards** to switch layouts.

### Linked Selections

Click a wine in the results table to outline its point in Price Comparison and its country on the Wine Map when those data are available. Click a chart point to highlight the row and bring it to the top of the table. Clear Selection restores the normal order. Filtering a selection out clears it. The CSV always follows the selected sort order.

### Wine Map

Use the Wine Map tab on Compare to see origin countries for the filtered menu. The Country filter also updates the table and price comparison. Each menu row counts once, including separate glass and bottle offers. Average ratings use rated rows only. Countries come from explicit country fields and recognized regions or appellations on the menu or in Vivino records. Unresolved rows stay in the wine list. Click a shaded country to zoom and filter the results, then click a shaded district to narrow the list again. A pale district selects the wider regions associated with it. The **Map Focus** and **Zoom to Region** menus also filter the list. Choose **World** to clear geographic filters without changing price, style or pairing preferences. Filter by **Wine Region** or **District / County** to narrow all results.

The [regional lookup](assets/regions.csv) covers 114 wine regions across 16 countries. A dark fill counts entries traceable to a single administrative area, such as Barolo in Cuneo. Pale pink indicates possible districts for a wider region. For instance, a generic Rioja entry contributes once to the regional summary and zero times to individual province counts. Hover or tap for details. Selecting a wine outlines its district when known.

Boundaries are simplified administrative snapshots. Appellations can cross these lines and a match does not identify an exact vineyard. Coverage includes metropolitan French departments, Italian provincial areas, Spanish provinces and autonomous cities excluding the Canary Islands, and contiguous US counties and equivalents. Elsewhere the administrative level varies. Files in `assets/districts` derive from [Natural Earth Admin 1 at 1:10m](https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-admin-1-states-provinces/) (public domain) and [US Atlas counties at 1:10m](https://github.com/topojson/us-atlas) ([license](assets/us-atlas-LICENSE)).

Country outlines use the bundled [World Atlas 110m](https://github.com/topojson/world-atlas) data derived from Natural Earth. See [the license](assets/world-atlas-LICENSE). No menu data goes to a mapping service.

## Data sources and privacy

- Local extraction uses Poppler and Tesseract. Set `GOOGLE_API_KEY` for Gemini or `OPENAI_API_KEY` for OpenAI in the environment or Streamlit secrets. Selecting a provider sends extracted text to its API and may incur charges. Local extraction is the default. Use Paste text for sites the server cannot access. Never commit keys.
- The bundled example CSVs provide a small historical catalog. Matches based on vintage and label words can be inaccurate. Prices and ratings are snapshots.
- Background search is enabled by default on Review. Uncheck it for local-only results. It sends missing wine queries to www.vivino.com. Search results are approximate. Check the linked bottle before relying on a match. Website changes, rate limits or network restrictions can prevent lookups. When a search misses a vintage, the scanner checks the most likely wine’s public vintage history. Historical ratings do not inherit a different year’s price. Search requests start at least five seconds apart. The worker waits through up to two HTTP 429 cooldowns while Explore stays active. Stop and resume from Explore. Pairings come from imported or archived data.
- The shared SQLite cache in `.vivino-cache/ratings.db` stores search terms and results for seven days. Expired records are removed on the next lookup. Empty results expire after one hour. Network errors are not cached. Use a persistent writable volume to retain the cache across deployments.
- Cloud network policy must allow the menu host and any redirect destinations. Google extraction uses generativelanguage.googleapis.com.

The Streamlit app uses `menusource.py` and `wines.py`. The older `functions.py` remains for notebook compatibility.

## Local ratings catalog

The app checks SQLite first. Live searches add all returned rated candidates to the local catalog. Unlike the seven-day search cache, catalog entries persist. They are historical reference data. The rating source column distinguishes a particular year, NV, a wine-wide average and a record with no year. Wine-wide ratings never supply a vintage price. Check matches against the label, particularly for different cuvées.

Run these commands from the repository with the virtual environment active.

```sh
# Collect up to 12 pages across 12 countries. Stop on rate limits.
python catalog.py --pages 12
# Sample a specific group of producing countries.
python catalog.py --country it,fr,es,pt --pages 4
# Import a CSV with name and rating, optionally year, url and ratings.
python catalog.py --import-csv ratings.csv
# Backup and restore the catalog without search history.
python catalog.py --export-parquet .vivino-cache/wines.parquet
python catalog.py --import-parquet .vivino-cache/wines.parquet
```

The collector uses Vivino Explore pages of up to 50 offers. It shuffles countries and samples unused pages from the first 20 for each country. Deeper pages repeated results during testing. The sample favors higher-rated bottles available in the US market. It is neither uniform nor exhaustive. Each batch is finite and runs only when invoked. Check applicable terms before collecting or reusing data.

### Encrypted catalog on Streamlit

The initial `db.parquet.enc` includes 116,714 ratings for approximately 51,000 labels. The app works without the key using local records, sample matches and optional live lookups. To unlock the catalog in Streamlit Community Cloud, deploy `app.py` using Python 3.11 and paste the private `WINE_CATALOG_KEY` TOML setting into **App settings → Secrets**. Save and reboot. Locally use `.streamlit/secrets.toml` or the environment variable of the same name. Keep a secure backup of the key outside Git. Generating another key will not unlock this file.

On first Review, the server authenticates and decrypts the bundle with Fernet, then merges the ratings into local SQLite. Later runs skip an already installed bundle. The file contains no menus, search history, session data or credentials. Anyone using the deployed app can still see matched ratings. Restrict access to the app as appropriate. Only run trusted code with the key.

For an intentional update, export a separate ratings snapshot, review its contents and permissions, and run `python catalog.py --encrypt-snapshot .vivino-cache/wines.parquet` with the original key in the environment. This replaces the encrypted file locally. Live lookups never push data to Git.

### Catalog sources

Historical Vivino ratings include direct lookups and archives from [Vivino red wine](https://github.com/eallyy/vivino_red_wine), [Vivino Project](https://github.com/peppearme/Vivino-Project), [Vivino scraper](https://github.com/chongzixin/vivino-scraper), [Joshua Kalob Bowles](https://www.kaggle.com/datasets/joshuakalobbowles/vivino-wine-data) and [Zhenyu Lin](https://www.kaggle.com/datasets/zhenyulin/whitewinepricerating) ([CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)). Additional sources include [Nikita Tkachenko, Vivino Red Wine](https://www.kaggle.com/datasets/nikitatkachenko/vivinoredwine) ([CDLA Permissive 1.0](https://cdla.dev/permissive-1-0/)) and [Joshua Kalob Bowles, Vivino Wine Data Top 10 Countries](https://www.kaggle.com/datasets/joshuakalobbowles/vivino-wine-data-top-10-countries-exchina) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). The data was modified by normalizing labels and vintages, deduplicating records, standardizing links and excluding third-party prices with uncertain units. Source terms apply independently of the code license. Check permissions before sharing data or using it commercially.

### Private snapshot on Streamlit

The app uses SQLite locally and can restore an empty catalog from `.vivino-cache/wines.parquet`. The snapshot includes ratings and wine metadata without search history. Keep both files out of Git. On ephemeral hosting, local updates can disappear after a restart.

For a shared catalog, set `WINE_CATALOG_URL` to a trusted, direct private HTTPS Parquet download in Streamlit secrets or environment variables. Optionally set `WINE_CATALOG_TOKEN` for bearer authentication. The app merges the file on Review with a six-hour cache. The endpoint must return the file directly without redirects and within 128 MB.

To refresh the hosted copy, run `python catalog.py --upload-snapshot` on the machine maintaining the catalog with `WINE_CATALOG_PUT_URL` and optionally `WINE_CATALOG_PUT_TOKEN` in its environment. This replaces the remote object. Keep write credentials off the app. The app never automatically publishes local lookups.

### Grow the catalog toward 100,000 labels

Run `python collect.py --target 100000 --max-pages 4000` in the activated environment. Run the same command again after an interruption. It resumes from the SQLite queue and skips completed pages. Only one collector can hold the lock at a time. The collector stops when the label target, page budget or available pages are exhausted, or when persistent errors or rate limits prevent further requests. It needs an awake workspace and internet access. Refresh the Review screen to check current counts.

The collector samples random pages from six wine styles and subdivides crowded price ranges. This is a sample of Vivino's available US-market listings. The label estimate groups case-insensitive names after removing trailing years and NV markers. Different spellings can count separately. Rating records also include individual vintages and wine-wide averages. No minimum number of distinct labels is guaranteed.
