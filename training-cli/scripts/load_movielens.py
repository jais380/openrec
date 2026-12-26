"""Load a MovieLens ratings.csv into the LOCAL SQLite cache as explicit rating events.

    # download "ml-latest-small" from https://grouplens.org/datasets/movielens/ and unzip it
    uv run python scripts/load_movielens.py ml-latest-small/ratings.csv --project-id movielens

MovieLens ratings are 0.5-5.0, so train with the matching scale, or accept that 0.5 is clipped
to 1.0 by the default scale. Cite: Harper & Konstan (2015), "The MovieLens Datasets".
"""
import argparse
import csv
import sqlite3
import uuid
from datetime import datetime, timezone

from openrec_cli_package.db import init_db


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("ratings_csv")
    ap.add_argument("--project-id", required=True)
    ap.add_argument("--db-path", default="openrec.db")
    args = ap.parse_args()

    rows = []
    with open(args.ratings_csv, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):                       # userId,movieId,rating,timestamp
            ts = datetime.fromtimestamp(int(r["timestamp"]), tz=timezone.utc)
            rows.append((uuid.uuid4().hex, args.project_id, f"u{r['userId']}", f"m{r['movieId']}",
                         "rating", float(r["rating"]),
                         ts.isoformat(timespec="milliseconds").replace("+00:00", "Z")))

    init_db(args.db_path)
    conn = sqlite3.connect(args.db_path)
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO interactions (id, project_id, user_id, item_id, event_type, "
            "interaction_value, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    print(f"Loaded {len(rows)} ratings into {args.db_path} as project '{args.project_id}'")


if __name__ == "__main__":
    main()
