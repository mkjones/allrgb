#!/usr/bin/env python3
"""
SF 311 Cases downloader.

Downloads SF 311 service request data from the DataSF SODA API and stores
it in a DuckDB database for fast local querying.

Dataset: https://data.sfgov.org/City-Infrastructure/311-Cases/vw6y-z8j6
API docs: https://dev.socrata.com/foundry/data.sfgov.org/vw6y-z8j6

Usage:
    python3 download.py                  # last 5 years
    python3 download.py --years 2        # last 2 years
    python3 download.py --since 2020-01-01
    python3 download.py --estimate       # just print row count estimate, don't download
"""

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone

import duckdb
import requests

DATASET_ID = "vw6y-z8j6"
API_BASE = f"https://data.sfgov.org/resource/{DATASET_ID}.json"
DB_PATH = "sf311.duckdb"
PAGE_SIZE = 50_000  # SODA max per request


def estimate_rows(since_date: str) -> int:
    """Hit the count endpoint to see how many rows exist for the date range."""
    params = {
        "$select": "count(*)",
        "$where": f"requested_datetime >= '{since_date}'",
    }
    r = requests.get(API_BASE, params=params, timeout=30)
    r.raise_for_status()
    return int(r.json()[0]["count"])


def fetch_page(since_date: str, offset: int) -> list[dict]:
    params = {
        "$limit": PAGE_SIZE,
        "$offset": offset,
        "$where": f"requested_datetime >= '{since_date}'",
        "$order": "requested_datetime ASC",
    }
    r = requests.get(API_BASE, params=params, timeout=60)
    r.raise_for_status()
    return r.json()


def coerce(row: dict) -> dict:
    """Normalize types — SODA returns everything as strings."""
    for f in ("lat", "long"):
        if row.get(f) is not None:
            try:
                row[f] = float(row[f])
            except (ValueError, TypeError):
                row[f] = None
    return row


def download(since_date: str, db_path: str = DB_PATH) -> None:
    print(f"Counting rows since {since_date} …")
    total = estimate_rows(since_date)
    size_mb_est = total * 800 / 1e6  # ~800 bytes/row in raw JSON
    print(f"  {total:,} rows  (~{size_mb_est:.0f} MB raw JSON, much less in DuckDB)")

    if total == 0:
        print("Nothing to download.")
        return

    con = duckdb.connect(db_path)
    con.execute("""
        CREATE TABLE IF NOT EXISTS cases (
            service_request_id  TEXT PRIMARY KEY,
            requested_datetime  TIMESTAMPTZ,
            closed_date         TIMESTAMPTZ,
            updated_datetime    TIMESTAMPTZ,
            status_description  TEXT,
            status_notes        TEXT,
            agency_responsible  TEXT,
            service_name        TEXT,
            service_subtype     TEXT,
            service_details     TEXT,
            address             TEXT,
            street              TEXT,
            supervisor_district TEXT,
            neighborhood        TEXT,
            police_district     TEXT,
            lat                 DOUBLE,
            long                DOUBLE,
            source              TEXT,
            media_url           TEXT
        )
    """)

    # Track what we already have so reruns are idempotent
    existing = con.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    print(f"  {existing:,} rows already in {db_path}")

    inserted = 0
    offset = 0
    t0 = time.time()

    while True:
        page = fetch_page(since_date, offset)
        if not page:
            break

        rows = [coerce(r) for r in page]

        con.executemany("""
            INSERT OR REPLACE INTO cases VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
        """, [
            (
                r.get("service_request_id"),
                r.get("requested_datetime"),
                r.get("closed_date"),
                r.get("updated_datetime"),
                r.get("status_description"),
                r.get("status_notes"),
                r.get("agency_responsible"),
                r.get("service_name"),
                r.get("service_subtype"),
                r.get("service_details"),
                r.get("address"),
                r.get("street"),
                r.get("supervisor_district"),
                r.get("neighborhood"),
                r.get("police_district"),
                r.get("lat"),
                r.get("long"),
                r.get("source"),
                r.get("media_url"),
            )
            for r in rows
        ])
        con.commit()

        inserted += len(rows)
        offset += len(rows)
        elapsed = time.time() - t0
        rate = inserted / elapsed if elapsed > 0 else 0
        remaining = (total - inserted) / rate if rate > 0 else 0
        pct = 100 * inserted / total
        print(
            f"  {inserted:>8,}/{total:,}  {pct:5.1f}%  "
            f"{rate:,.0f} rows/s  ETA {remaining/60:.1f}m",
            end="\r",
        )

        if len(page) < PAGE_SIZE:
            break

    print(f"\nDone. {inserted:,} rows inserted/updated in {db_path}")
    db_size = con.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    print(f"Total rows in DB: {db_size:,}")
    con.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--years", type=float, default=5.0, help="Download last N years (default: 5)")
    parser.add_argument("--since", type=str, help="ISO date to download from, e.g. 2020-01-01")
    parser.add_argument("--estimate", action="store_true", help="Only print row count, don't download")
    parser.add_argument("--db", default=DB_PATH, help=f"DuckDB output path (default: {DB_PATH})")
    args = parser.parse_args()

    if args.since:
        since = args.since
    else:
        cutoff = datetime.now(timezone.utc) - timedelta(days=365 * args.years)
        since = cutoff.strftime("%Y-%m-%dT00:00:00")

    if args.estimate:
        print(f"Counting rows since {since} …")
        n = estimate_rows(since)
        size_mb = n * 800 / 1e6
        print(f"  {n:,} rows  (~{size_mb:.0f} MB raw JSON)")
        print(f"  DuckDB compressed will be roughly {size_mb * 0.1:.0f}–{size_mb * 0.2:.0f} MB")
    else:
        download(since, db_path=args.db)


if __name__ == "__main__":
    main()
