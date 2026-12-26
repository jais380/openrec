"""Fill the LOCAL SQLite cache with synthetic interaction events (for demos and benchmarks).

    uv run python scripts/seed_synthetic.py --project-id demo --users 2000 --items 500 --events 60000

Users belong to taste clusters and mostly interact with their cluster's items, with a
popularity skew, so the model has real structure to learn. No server is needed.
"""
import argparse
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import numpy as np

from openrec_cli_package.db import init_db


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", required=True)
    ap.add_argument("--db-path", default="openrec.db")
    ap.add_argument("--users", type=int, default=1000)
    ap.add_argument("--items", type=int, default=300)
    ap.add_argument("--events", type=int, default=30000)
    ap.add_argument("--clusters", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    rng = np.random.default_rng(args.seed)
    user_cluster = rng.integers(0, args.clusters, args.users)
    item_cluster = rng.integers(0, args.clusters, args.items)
    popularity = rng.zipf(1.6, args.items).astype(float)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    users = rng.integers(0, args.users, args.events)
    rows = []
    for k, u in enumerate(users):
        same = item_cluster == user_cluster[u]
        weights = popularity * np.where(same, 8.0, 1.0)
        item = rng.choice(args.items, p=weights / weights.sum())
        affinity = same[item]
        kind = rng.choice(["view", "click", "purchase", "rating"],
                          p=[0.55, 0.25, 0.1, 0.1] if affinity else [0.8, 0.12, 0.02, 0.06])
        value = float(np.clip(round(rng.normal(4.2 if affinity else 2.2, 0.8)), 1, 5)) if kind == "rating" else 1.0
        ts = (start + timedelta(seconds=int(k * 60))).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        rows.append((uuid.uuid4().hex, args.project_id, f"user-{u}", f"item-{item}", kind, value, ts))

    init_db(args.db_path)
    conn = sqlite3.connect(args.db_path)
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO interactions (id, project_id, user_id, item_id, event_type, "
            "interaction_value, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    print(f"Inserted {len(rows)} events for project '{args.project_id}' into {args.db_path}")


if __name__ == "__main__":
    main()
