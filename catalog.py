"""Persistent catalog of rated wines. Run separately to grow it in bounded batches."""

import argparse
import csv
import hashlib
import os
import random
import re
import sqlite3
import tempfile
import time
import unicodedata
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

from curl_cffi import requests

DEFAULT = Path(".vivino-cache/ratings.db")
BUNDLE = Path(__file__).with_name("db.parquet.enc")


def connect(path=DEFAULT):
    path.parent.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(path, timeout=10)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS catalog (
        identity TEXT PRIMARY KEY, label TEXT, year TEXT, rating REAL,
        reviews INTEGER, price REAL, link TEXT, source TEXT, fetched INTEGER);
    CREATE INDEX IF NOT EXISTS by_year ON catalog(year);
    CREATE VIRTUAL TABLE IF NOT EXISTS labels USING fts5(label, tokenize='unicode61 remove_diacritics 2');
    CREATE TABLE IF NOT EXISTS wine_details(identity TEXT PRIMARY KEY, winery TEXT, region TEXT, country TEXT);
    CREATE TABLE IF NOT EXISTS samples(country TEXT,page INTEGER,fetched INTEGER,total INTEGER, PRIMARY KEY(country,page));
    CREATE TABLE IF NOT EXISTS limits(name TEXT PRIMARY KEY, until REAL);
    """)
    return db


def save(db, entries, source):
    now = int(time.time())
    for item in entries:
        if not item.get("label") or not 0 < (item.get("rating") or 0) <= 5:
            continue
        year = item.get("year", "")
        label = item["label"]
        identity = (
            re.sub(
                r"[^a-z0-9]+",
                " ",
                unicodedata.normalize("NFKD", label.casefold())
                .encode("ascii", "ignore")
                .decode(),
            ).strip()
            + "|"
            + year
        )
        row = db.execute(
            """INSERT INTO catalog VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(identity) DO UPDATE SET rating=excluded.rating, reviews=excluded.reviews,
            price=coalesce(excluded.price,catalog.price),link=excluded.link,source=excluded.source,fetched=excluded.fetched
            WHERE excluded.source!='archive' OR catalog.source='archive'
            RETURNING rowid""",
            (
                identity,
                label,
                year,
                item["rating"],
                item.get("num_ratings"),
                item.get("vivino_price"),
                item["link"],
                source,
                now,
            ),
        ).fetchone()
        if row:
            details = tuple(
                item.get(key) or "" for key in ("winery", "region", "country")
            )
            if any(details):
                db.execute(
                    "INSERT OR REPLACE INTO wine_details VALUES (?,?,?,?)",
                    (identity, *details),
                )
            db.execute(
                "INSERT OR REPLACE INTO labels(rowid,label) VALUES (?,?)",
                (row[0], label),
            )


def find(db, tokens, year):
    terms = " OR ".join(
        f'"{word}"' for word in sorted(tokens) if len(word) > 1 and word.isalnum()
    )
    if not terms:
        return []
    rows = db.execute(
        """SELECT c.label,c.year,c.rating,c.reviews,c.price,c.link,c.source,d.winery,d.region,d.country FROM labels
        JOIN catalog c ON labels.rowid=c.rowid LEFT JOIN wine_details d ON d.identity=c.identity WHERE labels MATCH ? AND c.year IN (?, '')
        ORDER BY rank LIMIT 80""",
        (terms, year),
    )
    fields = (
        "label",
        "year",
        "rating",
        "num_ratings",
        "vivino_price",
        "link",
        "source",
        "winery",
        "region",
        "country",
    )
    return [dict(zip(fields, row, strict=True)) for row in rows]


def unpack(payload):
    for item in payload["explore_vintage"]["matches"]:
        v = item["vintage"]
        wine = v["wine"]
        region = wine.get("region") or {}
        details = {
            "winery": wine["winery"].get("name"),
            "region": region.get("name"),
            "country": (region.get("country") or {}).get("name"),
        }
        stats = v.get("statistics") or {}
        year = str(v.get("year") or "")
        if not year.isdigit():
            year = "NV" if "N.V." in v["name"] else ""
        link = f"https://www.vivino.com/en/{wine['winery']['seo_name']}-{wine['seo_name']}/w/{wine['id']}"
        price = item.get("price") or {}
        if year and v.get("has_valid_ratings") and stats.get("is_wine_rating") is False:
            usd = (price.get("currency") or {}).get("code") == "USD" and (
                price.get("bottle_type") or {}
            ).get("volume_ml") == 750
            yield {
                **details,
                "label": v["name"],
                "year": year,
                "rating": stats.get("ratings_average"),
                "num_ratings": stats.get("ratings_count"),
                "vivino_price": (price.get("unit_amount") or price.get("amount"))
                if usd and price.get("bottle_quantity", 1) == 1
                else None,
                "link": link + ("?year=" + year if year.isdigit() else ""),
            }
        if stats.get("wine_ratings_average"):
            yield {
                **details,
                "label": re.sub(r"\s+(?:\d{4}|N\.V\.)$", "", v["name"]),
                "year": "",
                "rating": stats["wine_ratings_average"],
                "num_ratings": stats.get("wine_ratings_count"),
                "link": link,
            }


def import_archive(db, path):
    """Import ratings only. Unknown currencies and serving sizes are deliberately excluded."""

    def entries():
        with open(path, encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                label = (
                    row.get("name")
                    or " ".join((row.get("winery", ""), row.get("wine", "")))
                ).strip()
                if not label or not re.fullmatch(
                    r"[0-5](?:\.\d+)?", row.get("rating", "")
                ):
                    continue
                year = (row.get("year") or "").split(".")[0]
                if year.isdigit() and not label.endswith(year):
                    label += " " + year
                match = re.search(r"\b(19\d\d|20\d\d|N\.?V\.?)$", label)
                year = match[1].replace(".", "") if match else ""
                link = row.get("url", "")
                if not link.startswith("https://www.vivino.com/"):
                    link = "https://www.vivino.com/search/wines?" + urlencode(
                        {"q": label}
                    )
                count = re.search(r"[\d,]+", row.get("ratings", ""))
                yield {
                    "label": label,
                    "year": year,
                    "rating": float(row["rating"]),
                    "link": link,
                    "num_ratings": int(count[0].replace(",", "")) if count else None,
                }

    with db:
        save(db, entries(), "archive")


def cooldown(db):
    row = db.execute("SELECT until FROM limits WHERE name='vivino'").fetchone()
    return max(0, int(row[0] - time.time()) + 1) if row else 0


def label_key(label):
    return re.sub(
        r"\s+(?:19\d\d|20\d\d|N\.?V\.?)$", "", label.strip(), flags=re.IGNORECASE
    ).casefold()


def counts():
    with closing(connect()) as db:
        names = set()
        records = 0
        for (label,) in db.execute("SELECT label FROM catalog"):
            records += 1
            names.add(label_key(label))
        return len(names), records


def count():
    with closing(connect()) as db:
        return db.execute("SELECT count(*) FROM catalog").fetchone()[0]


def sample(db, country):
    cutoff = time.time() - 30 * 86400
    used = dict(
        db.execute(
            "SELECT page,total FROM samples WHERE country=? AND fetched>?",
            (country, cutoff),
        )
    )
    if db.execute(
        "SELECT 1 FROM limits WHERE name='vivino' AND until>?", (time.time(),)
    ).fetchone():
        print("Vivino cooldown active. Try again later.")
        return False
    if used:
        # Deep pages can repeat the same final set despite a larger total.
        last = min(20, (max(used.values()) + 49) // 50)
        available = sorted(set(range(1, last + 1)) - used.keys())
        if not available:
            return True
        page = random.choice(available)
    else:
        page = 1
    params = {
        "country_codes[]": country,
        "currency_code": "USD",
        "order_by": "ratings_average",
        "order": "desc",
        "page": page,
        "per_page": 50,
        "language": "en",
    }
    response = requests.get(
        "https://www.vivino.com/api/explore/explore?" + urlencode(params),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        timeout=25,
        allow_redirects=False,
    )
    if response.status_code == 429:
        retry = response.headers.get("Retry-After", "")
        with db:
            db.execute(
                "INSERT OR REPLACE INTO limits VALUES ('vivino',?)",
                (time.time() + max(60, int(retry) if retry.isdigit() else 60),),
            )
        print("Vivino rate limit reached. Stopped.")
        return False
    response.raise_for_status()
    data = response.json()
    total = data["explore_vintage"]["records_matched"]
    if not data["explore_vintage"]["matches"]:
        print("Empty page", page)
        return False
    with db:
        save(db, unpack(data), "Vivino Explore")
        db.execute(
            "INSERT OR REPLACE INTO samples VALUES (?,?,?,?)",
            (country, page, time.time(), total),
        )
    used[page] = total
    print(
        country,
        page,
        db.execute("SELECT count(*) FROM catalog").fetchone()[0],
        flush=True,
    )
    return True


SNAPSHOT = DEFAULT.with_name("wines.parquet")


def export_snapshot(db, path=SNAPSHOT):
    """Publish one consistent read atomically, excluding private user searches."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = pa.schema(
        [
            (
                name,
                pa.int64()
                if name in {"reviews", "fetched"}
                else pa.float64()
                if name in {"rating", "price"}
                else pa.string(),
            )
            for name in (
                "identity",
                "label",
                "year",
                "rating",
                "reviews",
                "price",
                "link",
                "source",
                "fetched",
                "winery",
                "region",
                "country",
            )
        ]
    )
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        target = Path(folder) / "catalog.parquet"
        cursor = db.execute(
            "SELECT c.*,d.winery,d.region,d.country FROM catalog c LEFT JOIN wine_details d USING(identity)"
        )
        with pq.ParquetWriter(target, schema, compression="zstd") as writer:
            while rows := cursor.fetchmany(8192):
                writer.write_table(
                    pa.Table.from_arrays(
                        [
                            pa.array(col, type=field.type)
                            for col, field in zip(
                                zip(*rows, strict=True), schema, strict=True
                            )
                        ],
                        schema=schema,
                    )
                )
        target.replace(path)


def restore(db, path):
    """Merge trusted snapshots, including earlier snapshots without geography."""
    import pyarrow.parquet as pq

    fields = [
        "identity",
        "label",
        "year",
        "rating",
        "reviews",
        "price",
        "link",
        "source",
        "fetched",
    ]
    with db:
        for batch in pq.ParquetFile(path).iter_batches(batch_size=8192):
            rows = batch.to_pylist()
            db.executemany(
                """INSERT INTO catalog VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(identity) DO UPDATE SET label=excluded.label,year=excluded.year,
                rating=excluded.rating,reviews=excluded.reviews,price=excluded.price,
                link=excluded.link,source=excluded.source,fetched=excluded.fetched
                WHERE excluded.fetched>catalog.fetched""",
                (tuple(row[k] for k in fields) for row in rows),
            )
            db.executemany(
                """INSERT OR IGNORE INTO wine_details VALUES (?,?,?,?)""",
                (
                    (r["identity"], r.get("winery"), r.get("region"), r.get("country"))
                    for r in rows
                    if any(r.get(k) for k in ("winery", "region", "country"))
                ),
            )
        db.execute(
            "INSERT OR REPLACE INTO labels(rowid,label) SELECT rowid,label FROM catalog"
        )


class BundleError(ValueError):
    """The packaged catalog cannot be opened with this configuration."""


def encrypt_snapshot(snapshot, target, key):
    """Encrypt an explicitly selected Parquet export, never the SQLite cache."""
    import pyarrow.parquet as pq
    from cryptography.fernet import Fernet

    if not key or not pq.ParquetFile(snapshot).metadata.num_rows:
        raise ValueError("Set WINE_CATALOG_KEY and supply a nonempty catalog.")
    ciphertext = Fernet(key).encrypt(Path(snapshot).read_bytes())
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        output = Path(folder) / "db.enc"
        output.write_bytes(ciphertext)
        output.replace(target)


def load_bundle(db, bundle, key):
    """Authenticate before parsing. Merge each release once, even after local lookups."""
    import pyarrow as pa
    from cryptography.fernet import Fernet, InvalidToken

    ciphertext = bundle.read_bytes()
    version = hashlib.sha256(ciphertext).hexdigest()
    db.execute("CREATE TABLE IF NOT EXISTS installed_bundles(version TEXT PRIMARY KEY)")
    if db.execute(
        "SELECT 1 FROM installed_bundles WHERE version=?", (version,)
    ).fetchone():
        return
    try:
        plaintext = Fernet(key).decrypt(ciphertext)
    except (InvalidToken, ValueError, TypeError) as exc:
        raise BundleError("Check WINE_CATALOG_KEY in Streamlit secrets.") from exc
    restore(db, pa.BufferReader(plaintext))
    with db:
        db.execute("INSERT OR IGNORE INTO installed_bundles VALUES (?)", (version,))


def bootstrap(
    url="", token="", path=SNAPSHOT, database=DEFAULT, *, key="", bundle=BUNDLE
):
    """Download only from operator configuration, never a menu-provided URL."""
    import requests as http

    with closing(connect(database)) as db:
        if path.exists() and not db.execute("SELECT 1 FROM catalog LIMIT 1").fetchone():
            restore(db, path)
        if key and bundle.exists():
            load_bundle(db, bundle, key)
        if not url:
            return not (
                bundle.exists()
                and not key
                and not db.execute("SELECT 1 FROM catalog LIMIT 1").fetchone()
            )
        if not url.startswith("https://"):
            raise ValueError("Catalog storage requires HTTPS.")
        headers = {"Authorization": "Bearer " + token} if token else {}
        with tempfile.TemporaryDirectory(dir=database.parent) as folder:
            incoming = Path(folder) / "download.parquet"
            with http.get(
                url,
                headers=headers,
                timeout=(8, 45),
                stream=True,
                allow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise ValueError("Catalog download failed.")
                with incoming.open("wb") as out:
                    for block in response.iter_content(1024 * 512):
                        if out.tell() + len(block) > 128 * 1024**2:
                            raise ValueError("Catalog exceeds 128 MB.")
                        out.write(block)
            restore(db, incoming)
            export_snapshot(db, path)
            return True


def upload_snapshot(url, token="", path=SNAPSHOT):
    """Explicit operator action only. Never give the web app write credentials."""
    import pyarrow.parquet as pq
    import requests as http

    if not url.startswith("https://") or not pq.ParquetFile(path).metadata.num_rows:
        raise ValueError(
            "A nonempty catalog and private HTTPS destination are required."
        )
    headers = {"Content-Type": "application/octet-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with path.open("rb") as data:
            response = http.put(
                url, data=data, headers=headers, allow_redirects=False, timeout=(10, 90)
            )
        if not 200 <= response.status_code < 300:
            raise ValueError(f"Catalog upload returned HTTP {response.status_code}.")
    except http.RequestException:
        raise ValueError(
            "Catalog upload failed. Check the storage connection."
        ) from None


def checkpoint():
    """Refresh the portable backup after a lookup job that wrote ratings."""
    with closing(connect()) as db:
        latest = db.execute("SELECT max(fetched) FROM catalog").fetchone()[0]
        if latest and (
            not SNAPSHOT.exists() or latest >= int(SNAPSHOT.stat().st_mtime)
        ):
            export_snapshot(db)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--country", default="fr,it,us,es,pt,de,ar,au,nz,za,cl,at")
    parser.add_argument("--import-csv", type=Path, action="append")
    parser.add_argument("--pages", type=int, default=5)
    parser.add_argument("--export-parquet", type=Path)
    parser.add_argument(
        "--encrypt-snapshot",
        type=Path,
        help="Encrypt a reviewed catalog Parquet file into db.parquet.enc with WINE_CATALOG_KEY",
    )
    parser.add_argument("--import-parquet", type=Path)
    parser.add_argument(
        "--upload-snapshot",
        action="store_true",
        help="PUT a fresh snapshot to WINE_CATALOG_PUT_URL",
    )
    parser.add_argument("--database", type=Path, default=DEFAULT)
    args = parser.parse_args()
    with closing(connect(args.database)) as db:
        if args.encrypt_snapshot:
            encrypt_snapshot(
                args.encrypt_snapshot, BUNDLE, os.environ.get("WINE_CATALOG_KEY", "")
            )
        elif args.upload_snapshot:
            target = args.database.with_name("wines.parquet")
            if not db.execute("SELECT 1 FROM catalog LIMIT 1").fetchone():
                parser.error("The catalog is empty.")
            export_snapshot(db, target)
            upload_snapshot(
                os.environ["WINE_CATALOG_PUT_URL"],
                os.getenv("WINE_CATALOG_PUT_TOKEN", ""),
                target,
            )
        elif args.import_parquet:
            restore(db, args.import_parquet)
        elif args.export_parquet:
            export_snapshot(db, args.export_parquet)
        elif args.import_csv:
            for path in args.import_csv:
                import_archive(db, path)
        else:
            countries = args.country.split(",")
            random.shuffle(countries)
            for i in range(args.pages):
                if i:
                    time.sleep(3)
                country = countries[i % len(countries)]
                if not sample(db, country):
                    break
