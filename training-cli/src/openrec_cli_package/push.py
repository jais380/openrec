"""Push locally generated recommendations to the ingestion server.

Wire format (matches the ingestion server's RecommendationBulkDTO):

    POST /api/recommendations/bulk
    {"recommendations": [{"projectId": "...", "userId": "...",
                          "recommendedItemIds": [{"itemId": "...", "score": 0.93}, ...]}, ...]}

Resumable by design: rows are sent in batches and a batch is marked as pushed
only AFTER the server confirmed it. If the connection drops or the process is
killed, the next run sends only what is still unpushed. Re-sending a batch is
harmless because the server upserts on (projectId, userId).

Request size: servers cap JSON bodies (Express/NestJS default: 100 KB), so batches are
limited by BYTES as well as by user count, and a 413 response makes the client halve
its batch size and carry on instead of failing.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Callable

import httpx

from openrec_cli_package.http import request_with_retry
from openrec_cli_package.store import ensure_tables, fetch_unpushed, mark_pushed

RECOMMENDATIONS_BULK_PATH = "/api/recommendations/bulk"
MAX_BATCH = 500
DEFAULT_MAX_PAYLOAD_BYTES = 80_000          # safely below the common 100 KB server default
_ENVELOPE_BYTES = len('{"recommendations":[]}')


class PushError(RuntimeError):
    """The server answered, but not in a way we can trust or work around."""


def _json_size(obj) -> int:
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _fit_batch(project_id: str, rows: list[tuple[str, list[dict]]], max_bytes: int) -> list[dict]:
    """Take recommendations from the front of `rows` until the request would exceed max_bytes.

    Always returns at least one recommendation so progress is guaranteed.
    """
    recs: list[dict] = []
    size = _ENVELOPE_BYTES
    for user, items in rows:
        rec = {"projectId": project_id, "userId": user, "recommendedItemIds": items}
        rec_size = _json_size(rec) + 1                       # +1 for the separating comma
        if recs and size + rec_size > max_bytes:
            break
        recs.append(rec)
        size += rec_size
    return recs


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
                         max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
                         on_batch: Callable[[int], None] | None = None,
                         on_notice: Callable[[str], None] | None = None,
                         sleep: Callable[[float], None] | None = None) -> dict:
    if not 1 <= batch_size <= MAX_BATCH:
        raise ValueError(f"batch_size must be between 1 and {MAX_BATCH}")
    if max_payload_bytes < 1:
        raise ValueError("max_payload_bytes must be positive")
    ensure_tables(conn)
    # sleep=None keeps request_with_retry's own default (the countdown bar in http.py)
    retry_kwargs = {} if sleep is None else {"sleep": sleep}

    cap = max_payload_bytes
    pushed = batches = shrinks = 0
    while True:
        rows = fetch_unpushed(conn, project_id, batch_size)
        if not rows:
            break

        recs = _fit_batch(project_id, rows, cap)
        payload = {"recommendations": recs}
        try:
            resp = request_with_retry(client, "POST", RECOMMENDATIONS_BULK_PATH, json=payload, **retry_kwargs)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 413:
                raise
            size = _json_size(payload)
            if len(recs) == 1:
                raise PushError(
                    f"The server rejected a single recommendation (user '{recs[0]['userId']}', {size} bytes) "
                    "as too large (413). Raise the server's JSON body limit.") from exc
            cap = max(1, size // 2)                          # strictly smaller next time
            shrinks += 1
            if on_notice:
                on_notice(f"Server answered 413 (request too large) for {size / 1000:.0f} kB; "
                          f"retrying with batches of about {cap / 1000:.0f} kB")
            continue
        _verify_response(resp, len(recs))

        users = [r["userId"] for r in recs]
        updated = mark_pushed(conn, project_id, users)
        if updated != len(users):                            # would otherwise loop forever
            raise PushError(f"Marked {updated} of {len(users)} rows as pushed; aborting")

        pushed += len(users)
        batches += 1
        if on_batch:
            on_batch(len(users))
    return {"pushed": pushed, "batches": batches, "shrinks": shrinks}
