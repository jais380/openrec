"""Push locally generated recommendations to the ingestion server.

Wire format (matches the ingestion server's RecommendationBulkDTO):

    POST /api/recommendations/bulk
    {"recommendations": [{"projectId": "...", "userId": "...",
                          "recommendedItemIds": [{"itemId": "...", "score": 0.93}, ...]}, ...]}

Resumable by design: rows are sent in batches and a batch is marked as pushed
only AFTER the server confirmed it. If the connection drops or the process is
killed, the next run sends only what is still unpushed. Re-sending a batch is
harmless because the server upserts on (projectId, userId).
"""
from __future__ import annotations

import sqlite3
from typing import Callable

import httpx

from openrec_cli_package.http import request_with_retry
from openrec_cli_package.store import ensure_tables, fetch_unpushed, mark_pushed

RECOMMENDATIONS_BULK_PATH = "/api/recommendations/bulk"
MAX_BATCH = 500


class PushError(RuntimeError):
    """The server answered, but not in a way we can trust."""


def _verify_response(resp: httpx.Response, expected: int) -> None:
    """If the server reports how many rows it upserted, it must match what we sent."""
    try:
        body = resp.json()
    except ValueError:
        return
    data = body.get("data", body) if isinstance(body, dict) else None
    if isinstance(data, dict) and "upserted" in data and data["upserted"] != expected:
        raise PushError(f"Server upserted {data['upserted']} of {expected} recommendations in this batch")


def push_recommendations(conn: sqlite3.Connection, client: httpx.Client, project_id: str, *,
                         batch_size: int = MAX_BATCH,
                         on_batch: Callable[[int], None] | None = None,
                         sleep: Callable[[float], None] | None = None) -> dict:
    # sleep=None keeps request_with_retry's own default (the countdown bar in http.py)
    retry_kwargs = {} if sleep is None else {"sleep": sleep}
    if not 1 <= batch_size <= MAX_BATCH:
        raise ValueError(f"batch_size must be between 1 and {MAX_BATCH}")
    ensure_tables(conn)

    pushed = batches = 0
    while True:
        rows = fetch_unpushed(conn, project_id, batch_size)
        if not rows:
            break

        payload = {
            "recommendations": [
                {"projectId": project_id, "userId": user, "recommendedItemIds": items}
                for user, items in rows
            ]
        }
        resp = request_with_retry(client, "POST", RECOMMENDATIONS_BULK_PATH, json=payload, **retry_kwargs)
        _verify_response(resp, len(rows))

        updated = mark_pushed(conn, project_id, [user for user, _ in rows])
        if updated != len(rows):                       # would otherwise loop forever
            raise PushError(f"Marked {updated} of {len(rows)} rows as pushed; aborting")

        pushed += len(rows)
        batches += 1
        if on_batch:
            on_batch(len(rows))
    return {"pushed": pushed, "batches": batches}
