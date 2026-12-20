"""Randomized, resumable collection of Vivino Explore pages for offline use."""

import argparse
import fcntl
import itertools
import os
import time
from contextlib import closing
from pathlib import Path

from curl_cffi import requests

from catalog import (
    DEFAULT,
    bootstrap,
    connect,
    cooldown,
    export_snapshot,
    label_key,
    save,
    unpack,
)

STYLES = (1, 2, 3, 4, 7, 24)


def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS explore_queue (
        style INTEGER, low INTEGER, high INTEGER, page INTEGER, completed INTEGER,
        PRIMARY KEY(style,low,high,page));
    """)
    prices = (0, 10, 15, 20, 25, 30, 40, 50, 70, 100, 150, 250, 500, 1000, 100000)
    with db:
        db.executemany(
            "INSERT OR IGNORE INTO explore_queue VALUES (?,?,?,1,NULL)",
            (
                (style, low, high)
                for style in STYLES
                for low, high in itertools.pairwise(prices)
            ),
        )


def plan(task, total):
    style, low, high, page = task
    if page != 1:
        return []
    if total > 1000 and high - low > 1:
        mid = (low + high) // 2
        return [(style, low, mid, 1), (style, mid, high, 1)]
    return [(style, low, high, n) for n in range(2, min(20, (total + 49) // 50) + 1)]


def collect(db, target, budget):
    setup(db)
    names = {label_key(row[0]) for row in db.execute("SELECT label FROM catalog")}
    print("Starting labels", len(names), flush=True)
    failures = 0
    completed = 0
    while len(names) < target and completed < budget:
        task = db.execute(
            "SELECT style,low,high,page FROM explore_queue WHERE completed IS NULL ORDER BY random() LIMIT 1"
        ).fetchone()
        if not task:
            print("Reached end of available pages.")
            break
        style, low, high, page = task
        params = {
            "country_code": "US",
            "currency_code": "USD",
            "language": "en",
            "order_by": "ratings_average",
            "order": "desc",
            "per_page": 50,
            "wine_type_ids[]": style,
            "price_range_min": low,
            "price_range_max": high,
            "page": page,
        }
        time.sleep(max(cooldown(db), 3))
        try:
            response = requests.get(
                "https://www.vivino.com/api/explore/explore",
                params=params,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                timeout=25,
                allow_redirects=False,
            )
        except requests.RequestsError as exc:
            print(type(exc).__name__, flush=True)
            failures += 1
            if failures >= 3:
                break
            time.sleep(30 * failures)
            continue
        if response.status_code == 429:
            retry = response.headers.get("Retry-After", "")
            failures += 1
            wait = max(120 * failures, int(retry) if retry.isdigit() else 0)
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO limits VALUES ('vivino',?)",
                    (time.time() + wait,),
                )
            print("Rate limited, cooldown seconds", wait, flush=True)
            if failures >= 3:
                break
            continue
        if response.status_code != 200:
            print(
                "Stopped at HTTP",
                response.status_code,
                task,
                response.text[:120],
                flush=True,
            )
            break
        failures = 0
        payload = response.json()
        total = payload["explore_vintage"]["records_matched"]
        entries = [e for e in unpack(payload) if 0 < (e.get("rating") or 0) <= 5]
        with db:
            save(db, entries, "Vivino Explore")
            db.executemany(
                "INSERT OR IGNORE INTO explore_queue VALUES (?,?,?,?,NULL)",
                plan(task, total),
            )
            db.execute(
                "UPDATE explore_queue SET completed=? WHERE style=? AND low=? AND high=? AND page=?",
                (time.time(), *task),
            )
        completed += 1
        names.update(label_key(e["label"]) for e in entries)
        if completed % 100 == 0:
            export_snapshot(db)
        if completed % 50 == 0:
            names = {
                label_key(row[0]) for row in db.execute("SELECT label FROM catalog")
            }
        print(completed, task, total, "labels", len(names), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", type=int, default=100000)
    parser.add_argument("--max-pages", type=int, default=4000)
    args = parser.parse_args()
    DEFAULT.parent.mkdir(exist_ok=True)
    with Path(DEFAULT.with_suffix(".lock")).open("a") as lock, closing(connect()) as db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        bootstrap(key=os.environ.get("WINE_CATALOG_KEY", ""))
        collect(db, args.target, args.max_pages)
        export_snapshot(db)
