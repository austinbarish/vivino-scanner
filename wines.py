"""Normalize menu data and enrich distinct wines with cached public search results."""

import json
import re
import time
import unicodedata
from contextlib import closing
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode, urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup, SoupStrainer

import catalog
from menusource import RateLimited, download

STRINGS = [
    "name",
    "producer",
    "main_type",
    "region",
    "country",
    "winery",
    "wine_region",
    "vintage",
    "food_pairings",
    "link",
    "size",
    "matched_wine",
    "rating_source",
]
NUMBERS = ["menu_price", "rating", "vivino_price", "num_ratings"]


def normalize(rows):
    df = pd.DataFrame(rows).copy()
    if not {"name", "menu_price"} <= set(df):
        raise ValueError(
            "No wines found. Use a clearer menu or a CSV with name and menu_price."
        )
    for col in STRINGS:
        if col not in df:
            df[col] = ""
        df[col] = df[col].astype("string").fillna("").astype(str).str.strip()
    if "type" in df:
        df["name"] = df.name.where(df.name.ne(""), df["type"].fillna(""))
    df["name"] = df.name.where(df.name.ne(""), df.producer)
    df["vintage"] = df.vintage.str.replace(r"\.0$", "", regex=True)
    df["main_type"] = df.main_type.str.title().replace({"Rose": "Rosé", "": "Other"})
    df["link"] = df.link.where(df.link.str.match(r"^https://(www\.)?vivino\.com/"), "")
    for col in NUMBERS:
        if col not in df:
            df[col] = None
        values = pd.to_numeric(
            df[col].astype(str).str.replace(r"[$,]", "", regex=True), errors="coerce"
        )
        df[col] = values.where((values > 0) & (values < float("inf"))).astype(float)
    df["rating"] = df.rating.where(df.rating <= 5)
    df["price_multiplier"] = df.menu_price / df.vivino_price
    return df[df.name.ne("")].reset_index(drop=True)


def query_for(row):
    name = re.sub(r"^(?:[A-Z]?\d{2,3}|[A-Z]\d{4})\s+", "", row["name"])
    name = re.sub(r"(?:\.\s*){3,}.*$", "", name)
    label = f"{row.producer} {name}".strip()
    return " ".join(label.split()).casefold()


def short_label(label):
    label = re.sub(
        r"(?i)(?:,?\s+)(italy|italia|california|france|spain|australia|oregon|washington|usa|fra|ita|esp|new zealand|tuscany|piedmont|toscana|piemonte|burgundy|bordeaux|loire|veneto|lombardia|alsace|jura|sicilia|savoie|mosel)\s*,?\s*$",
        "",
        label,
    )
    # Restaurant descriptions often append a US region and a generic blend.
    label = re.sub(
        r"\b(?:Napa Valley|Alexander Valley|Columbia Valley|Russian River Valley|Willamette Valley|Bordeaux Blend)\b",
        "",
        label,
        flags=re.IGNORECASE,
    )
    label = re.sub(r"(?i)\b(?:premier )?grand cru classé\b", "", label)
    return " ".join(re.sub("[“”]", " ", label).split()).casefold()


def search_url(query):
    return "https://www.vivino.com/search/wines?" + urlencode({"q": query})


def candidates(data):
    soup = BeautifulSoup(
        data,
        "html.parser",
        parse_only=SoupStrainer("a", href=re.compile(r"^/[^?]+/w/\d+")),
    )
    entries = []
    for card in soup.select("a[href]"):
        parts = list(card.stripped_strings)
        if len(parts) < 2:
            continue
        text = " ".join(parts)
        rating = re.search(
            r"\b([0-5][.,]\d)\s*\(\s*([\d,]+)\s+ratings?\b", text, re.IGNORECASE
        )
        if not rating:
            continue
        year = re.search(
            r"(?:\b(19\d\d|20\d\d)|\b(N\.?V\.?))$", parts[1], re.IGNORECASE
        )
        price = re.search(r"\$\s*([\d,]+(?:\.\d+)?)", text)
        entries.append(
            {
                "winery": parts[0],
                "region": parts[2] if len(parts) > 4 and parts[3] == "," else "",
                "country": parts[4] if len(parts) > 4 and parts[3] == "," else "",
                "label": parts[0] + " " + parts[1],
                "year": (year[1] or "NV") if year else "",
                "link": urljoin("https://www.vivino.com", card["href"]),
                "rating": float(rating[1].replace(",", ".")),
                "num_ratings": int(rating[2].replace(",", "")),
                "vivino_price": float(price[1].replace(",", "")) if price else None,
            }
        )
    if (
        not entries
        and not soup.find("a")
        and b"No wines made the cut" not in data
        and b"Showing 0 wines" not in data
    ):
        raise requests.RequestException("Unrecognized Vivino results")
    return entries


def vintage_history(data, link):
    """Use only this wine's vintage statistics. A different year's price never transfers."""
    marker = b'"vintages":['
    index = data.find(marker)
    if index < 0:
        return []
    items, _ = json.JSONDecoder().raw_decode(data[index + len(marker) - 1 :].decode())
    rows = []
    for item in items:
        stats = item.get("statistics") or {}
        if not item.get("has_valid_ratings") or not stats.get("ratings_average"):
            continue
        year = str(item["year"])
        rows.append(
            {
                "label": item["name"],
                "year": year,
                "rating": stats["ratings_average"],
                "num_ratings": stats["ratings_count"],
                "vivino_price": None,
                "link": link.split("?")[0] + "?year=" + year,
            }
        )
    return rows


# Shared by all Streamlit sessions. Space requests and honor server cooldowns.
_gate = Lock()
_next_request = 0.0
_cooldown = 0.0


def vivino_page(url):
    global _next_request, _cooldown
    with _gate:
        now = time.monotonic()
        if now < _cooldown:
            raise RateLimited("Vivino", int(_cooldown - now) + 1)
        time.sleep(max(0, _next_request - now))
        _next_request = time.monotonic() + 5
        try:
            return download(url)
        except RateLimited as exc:
            _cooldown = time.monotonic() + exc.retry_after
            raise


def search(query, vintages=(), region=""):
    short = short_label(query)
    years = sorted({year for year in vintages if year})
    # Original search included vintage and region. Keep the compact query
    # first, then try one alternate when the requested bottle is missing.
    alternate = " ".join(
        filter(None, [query, years[0] if len(years) == 1 else "", region])
    )
    if alternate == short:
        alternate = re.sub(r"\s*\([^()]+\)$", "", short).strip()

    try:
        data, _ = vivino_page(search_url(short))
        entries = candidates(data)
        if (
            alternate
            and alternate != short
            and any(not match(query, year, entries) for year in years or [""])
        ):
            data, _ = vivino_page(search_url(alternate))
            entries.extend(candidates(data))
    except RateLimited:
        raise
    except (ValueError, OSError) as exc:
        raise requests.RequestException("Vivino unavailable") from exc
    best = match(query, "", entries)
    if best and any(
        year.isdigit() and not match(query, year, entries) for year in vintages
    ):
        try:
            detail, _ = vivino_page(best["link"])
            for record in vintage_history(detail, best["link"]):
                record.update(
                    {key: best.get(key, "") for key in ("region", "country", "winery")}
                )
                entries.append(record)
        except RateLimited:
            raise
        except (OSError, ValueError, TypeError, KeyError):
            # A detail page is optional. Keep valid search results on failure.
            pass
    return entries


def words(value):
    value = (
        unicodedata.normalize("NFKD", value.casefold())
        .encode("ascii", "ignore")
        .decode()
    )
    return set(re.findall("[a-z0-9]+", value)) - {
        "le",
        "la",
        "les",
        "de",
        "des",
        "du",
        "et",
        "and",
        "aux",
        "domaine",
        "chateau",
        "grand",
        "cru",
        "premier",
        "classe",
        "nv",
    }


def match(query, vintage, entries):
    wanted = words(short_label(query))
    full = words(query)
    best = None
    best_score = 0
    if not wanted - {
        "pinot",
        "noir",
        "cabernet",
        "sauvignon",
        "chardonnay",
        "merlot",
        "blanc",
        "riesling",
        "champagne",
        "brut",
        "rose",
        "red",
        "wine",
        "malbec",
        "white",
        "syrah",
        "zinfandel",
        "shiraz",
        "prosecco",
        "grigio",
    }:
        return None
    for entry in entries:
        # Don't collapse a named second label into its parent estate.
        if re.search(r"\b(\w+) d(?:u|e) \1\b", query, re.IGNORECASE) and not re.search(
            r"\b(\w+) d(?:u|e) \1\b", entry["label"], re.IGNORECASE
        ):
            continue
        if vintage and entry["year"] != vintage:
            continue
        found = words(
            re.sub(r"\s+(?:\d{4}|N\.?V\.?)$", "", entry["label"], flags=re.IGNORECASE)
        )
        if (found ^ full) & {
            "kabinett",
            "spatlese",
            "auslese",
            "riserva",
            "reserva",
            "forts",
            "renaissance",
            "reserve",
            "overture",
            "pavillon",
            "croix",
            "rose",
        }:
            continue
        if (found - full) & {"napa", "alexander", "willamette", "columbia"} and full & {
            "napa",
            "alexander",
            "willamette",
            "columbia",
        }:
            continue
        # Bordeaux listings may append the appellation to the château name.
        # Keep every cuvée token and any appellation specified on the menu.
        if re.search(r"\bch[aâ]teau\b", query, re.IGNORECASE):
            for appellation in (
                {"saint", "emilion"},
                {"saint", "estephe"},
                {"saint", "julien"},
            ):
                if appellation <= found and not appellation & full:
                    found = found - appellation
        if (
            "domaine " in query.casefold()
            and "domaine " not in entry["label"].casefold()
            and len(found - full) > 1
        ):
            continue
        common = len(wanted & found)
        if not common or common < 0.85 * len(wanted):
            continue
        extra = found - full
        if (
            len(
                extra
                - {
                    "brut",
                    "champagne",
                    "millesime",
                    "cuvée",
                    "cuvee",
                    "1er",
                    "aoc",
                    "valley",
                    "cabernet",
                    "sauvignon",
                    "pinot",
                    "noir",
                    "chardonnay",
                    "riesling",
                }
            )
            > 1
        ):
            continue
        # Reject other cuvées even if the winery name and vintage agree.
        if (found ^ full) & {
            "kabinett",
            "spatlese",
            "auslese",
            "riserva",
            "reserva",
            "forts",
            "renaissance",
            "reserve",
            "overture",
            "pavillon",
            "croix",
            "rose",
        }:
            continue
        if (found - full) & {
            "rich",
            "vineyard",
            "marquis",
            "petit",
            "decesse",
            "esprit",
            "alter",
            "ego",
            "garrigues",
            "vinotheque",
            "pavillon",
            "rouge",
            "blanc",
            "rose",
            "overture",
            "second",
            "ii",
            "dom",
            "croix",
            "colbert",
            "chapelle",
            "carmes",
            "clarence",
            "hauts",
            "clos",
        }:
            continue
        score = max(
            2 * len(full & found) / (len(full) + len(found)),
            2 * common / (len(wanted) + len(found)),
        )
        if (
            score >= 0.65
            and score > best_score
            and (len(wanted) > 1 or found == wanted)
        ):
            best, best_score = entry, score
    return best


def apply_entry(df, i, chosen):
    # Only compare USD retail on standard bottles of the same vintage.
    for field in ("rating", "num_ratings", "link", "vivino_price"):
        if field == "vivino_price" and (
            not chosen["year"]
            or df.at[i, "size"].casefold() not in ("", "bottle", "750ml", "750 ml")
        ):
            continue
        if chosen.get(field) is not None:
            df.at[i, field] = chosen[field]
    for key, field in (
        ("winery", "winery"),
        ("region", "wine_region"),
        ("country", "country"),
    ):
        if chosen.get(key) and not df.at[i, field]:
            df.at[i, field] = chosen[key]
    df.at[i, "matched_wine"] = chosen["label"]
    scope = chosen["year"] or "Unspecified year"
    if not chosen["year"] and chosen.get("source") == "Vivino Explore":
        scope = "All vintages"
    df.at[i, "rating_source"] = f"{scope} · {chosen.get('source', 'Vivino search')}"


def local_matches(df, path=catalog.DEFAULT):
    result = df.copy()
    hits = 0
    with closing(catalog.connect(path)) as db:
        for i, row in result[result.rating.isna()].iterrows():
            query = query_for(row)
            year = row.vintage
            entries = catalog.find(db, words(query), year)
            found = match(query, year, entries) if year else None
            if not found:
                general = [
                    e
                    for e in entries
                    if not e["year"] and (not year or e["source"] == "Vivino Explore")
                ]
                found = match(query, "", general)
            if found:
                apply_entry(result, i, found)
                hits += 1
            elif not row.link:
                result.at[i, "link"] = search_url(query + " " + year)
    return normalize(result), hits


def enrich(
    df, progress, path=Path(".vivino-cache/ratings.db"), lookup=search, publish=None
):
    df = df.copy()
    groups = {}
    for i, row in df.iterrows():
        if pd.isna(row.rating):
            query = query_for(row)
            groups.setdefault(query, []).append(i)
            df.at[i, "link"] = search_url(query + " " + row.vintage)
    if not groups:
        return df, 0, 0

    def apply(query, entries):
        for i in groups[query]:
            chosen = match(query, df.at[i, "vintage"], entries)
            if chosen:
                apply_entry(df, i, chosen)

    def details(query):
        years = sorted({df.at[i, "vintage"] for i in groups[query]})
        regions = {df.at[i, "region"] for i in groups[query]} - {""}
        return years, next(iter(regions)) if len(regions) == 1 else ""

    def cache_key(query):
        return json.dumps([query, *details(query)])

    def fetch(query):
        if lookup is search:
            return search(query, *details(query))
        return lookup(query)

    path.parent.mkdir(exist_ok=True, parents=True)
    cached = errors = 0
    pending = []
    with closing(catalog.connect(path)) as db:
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS searches_v3 (query TEXT PRIMARY KEY, expires REAL, data TEXT)"
            )
            db.execute("DELETE FROM searches_v3 WHERE expires<=?", (time.time(),))
        for query in groups:
            hit = db.execute(
                "SELECT data FROM searches_v3 WHERE query=?", (cache_key(query),)
            ).fetchone()
            if hit:
                cached += 1
                apply(query, json.loads(hit[0]))
            else:
                pending.append(query)
        if publish and publish(normalize(df)) is False:
            return normalize(df), cached, errors
        # Show likely budget picks first on long lists.
        pending.sort(key=lambda q: min(df.at[i, "menu_price"] for i in groups[q]))
        progress(cached / len(groups))
        failures = 0
        for done, q in enumerate(pending, cached + 1):
            wait = catalog.cooldown(db)
            if wait:
                raise RateLimited("Vivino", wait)
            try:
                result = fetch(q)
            except RateLimited as exc:
                with db:
                    db.execute(
                        "INSERT OR REPLACE INTO limits VALUES ('vivino',?)",
                        (time.time() + exc.retry_after,),
                    )
                raise
            except requests.RequestException:
                errors += 1
                failures += 1
            else:
                failures = 0
                apply(q, result)
                with db:
                    catalog.save(db, result, "Vivino search")
                    ttl = 7 * 86400 if result else 3600
                    db.execute(
                        "INSERT OR REPLACE INTO searches_v3 VALUES (?,?,?)",
                        (cache_key(q), time.time() + ttl, json.dumps(result)),
                    )
            progress(done / len(groups))
            if publish and publish(normalize(df)) is False:
                break
            if failures >= 4:
                break
    return normalize(df), cached, errors


def with_catalog(df, catalog):
    """Use only unambiguous producer + label + vintage matches from archived menus."""

    def tokens(value):
        return set(re.findall(r"\w+", value.casefold()))

    archive = {}
    for row in catalog.dropna(subset=["rating"]).itertuples():
        label = tokens(row.producer) | tokens(row.name)
        if row.producer and row.vintage and len(label) >= 2:
            archive.setdefault(row.vintage, []).append((label, row))
    result = df.copy()
    matched = 0
    for i, item in df[df.rating.isna()].iterrows():
        words = tokens(item.producer + " " + item["name"])
        candidates = [
            row for label, row in archive.get(item.vintage, []) if label <= words
        ]
        if len(candidates) == 1:
            for field in (
                "rating",
                "num_ratings",
                "link",
                "food_pairings",
                "vivino_price",
            ):
                if pd.isna(item[field]) or item[field] == "":
                    result.at[i, field] = getattr(candidates[0], field)
            matched += 1
    return normalize(result), matched
