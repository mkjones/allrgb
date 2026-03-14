#!/usr/bin/env python3
"""
SF 311 Cases downloader.

First run: streams the full bulk CSV directly into DuckDB.
Subsequent runs: fetches only new rows via the SODA API.

Dataset: https://data.sfgov.org/City-Infrastructure/311-Cases/vw6y-z8j6

Usage:
    python3 download.py           # full load or incremental update
    python3 download.py --db path/to/sf311.duckdb
"""

import argparse
import sys
import time

import duckdb
import requests

DATASET_ID = "vw6y-z8j6"
BULK_CSV_URL = f"https://data.sfgov.org/api/views/{DATASET_ID}/rows.csv?accessType=DOWNLOAD"
API_URL = f"https://data.sfgov.org/resource/{DATASET_ID}.json"
PAGE_SIZE = 50_000
DB_PATH = "sf311.duckdb"

CREATE_TABLE = """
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
"""


def bulk_load(con: duckdb.DuckDBPyConnection) -> None:
    """Stream the full CSV export directly into DuckDB."""
    print(f"Bulk loading from {BULK_CSV_URL}")
    print("(This is the full history — may take a few minutes to stream)")
    t0 = time.time()

    con.execute(f"""
        INSERT OR REPLACE INTO cases
        SELECT
            "CaseID"                AS service_request_id,
            TRY_CAST("Opened"       AS TIMESTAMPTZ) AS requested_datetime,
            TRY_CAST("Closed"       AS TIMESTAMPTZ) AS closed_date,
            TRY_CAST("Updated"      AS TIMESTAMPTZ) AS updated_datetime,
            "Status"                AS status_description,
            NULL                    AS status_notes,
            "Responsible Agency"    AS agency_responsible,
            "Category"              AS service_name,
            "Request Type"          AS service_subtype,
            "Request Details"       AS service_details,
            "Address"               AS address,
            "Street"                AS street,
            "Supervisor District"   AS supervisor_district,
            "Neighborhood"          AS neighborhood,
            "Police District"       AS police_district,
            TRY_CAST("Latitude"     AS DOUBLE) AS lat,
            TRY_CAST("Longitude"    AS DOUBLE) AS long,
            "Source"                AS source,
            "Media URL"             AS media_url
        FROM read_csv('{BULK_CSV_URL}', ignore_errors=true)
    """)

    n = con.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    elapsed = time.time() - t0
    print(f"Loaded {n:,} rows in {elapsed:.0f}s")


def incremental_update(con: duckdb.DuckDBPyConnection, since: str) -> None:
    """Fetch rows newer than `since` via the SODA API."""
    print(f"Fetching new rows since {since} via API …")
    inserted = 0
    offset = 0

    while True:
        params = {
            "$limit": PAGE_SIZE,
            "$offset": offset,
            "$where": f"requested_datetime > '{since}'",
            "$order": "requested_datetime ASC",
        }
        r = requests.get(API_URL, params=params, timeout=60)
        r.raise_for_status()
        page = r.json()
        if not page:
            break

        con.executemany("""
            INSERT OR REPLACE INTO cases VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
        """, [
            (
                row.get("service_request_id"),
                row.get("requested_datetime"),
                row.get("closed_date"),
                row.get("updated_datetime"),
                row.get("status_description"),
                row.get("status_notes"),
                row.get("agency_responsible"),
                row.get("service_name"),
                row.get("service_subtype"),
                row.get("service_details"),
                row.get("address"),
                row.get("street"),
                row.get("supervisor_district"),
                row.get("neighborhood"),
                row.get("police_district"),
                float(row["lat"]) if row.get("lat") else None,
                float(row["long"]) if row.get("long") else None,
                row.get("source"),
                row.get("media_url"),
            )
            for row in page
        ])
        con.commit()

        inserted += len(page)
        offset += len(page)
        print(f"  {inserted:,} rows fetched …", end="\r")

        if len(page) < PAGE_SIZE:
            break

    print(f"\nInserted/updated {inserted:,} rows")


def latest_timestamp(con: duckdb.DuckDBPyConnection) -> str | None:
    row = con.execute("SELECT MAX(requested_datetime) FROM cases").fetchone()
    return row[0].isoformat() if row and row[0] else None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=DB_PATH, help=f"DuckDB path (default: {DB_PATH})")
    args = parser.parse_args()

    con = duckdb.connect(args.db)
    con.execute(CREATE_TABLE)

    existing = con.execute("SELECT COUNT(*) FROM cases").fetchone()[0]

    if existing == 0:
        bulk_load(con)
    else:
        since = latest_timestamp(con)
        print(f"DB has {existing:,} rows. Latest: {since}")
        incremental_update(con, since)

    con.close()


if __name__ == "__main__":
    main()
