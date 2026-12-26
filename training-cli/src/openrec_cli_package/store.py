"""Local state for the ML pipeline.

Two tables live next to the interaction cache:

* ``recommendations``: the latest top-N list per user. It is replaced
  atomically after training and drained by ``push`` in resumable batches.
* ``checkpoint_logs``: one row per pipeline stage transition, so an
  interrupted run can be detected and reported.

Everything here uses plain ``sqlite3``; no extra dependencies.
"""
from __future__ import annotations

import json
import sqlite3
import uuid

ML_SCHEMA = """
CREATE TABLE IF NOT EXISTS recommendations (
    project_id TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    item_ids   TEXT NOT NULL,                       -- JSON array of {itemId, score}, best first
    run_id     TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    pushed_at  TEXT,                                -- NULL until the server confirmed it
    PRIMARY KEY (project_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_recommendations_unpushed
    ON recommendations (project_id, pushed_at);

CREATE TABLE IF NOT EXISTS checkpoint_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT NOT NULL,
    stage      TEXT NOT NULL,                       -- prepare | evaluate | train | recommend | store | push
    status     TEXT NOT NULL,                       -- started | completed | failed
    payload    TEXT,                                -- JSON string with details
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def ensure_tables(conn: sqlite3.Connection) -> None:
    """Create the ML tables if they do not exist (safe to call every time)."""
    conn.executescript(ML_SCHEMA)


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


# --------------------------------------------------------------------------
# Stage checkpoints
# --------------------------------------------------------------------------
def log_stage(conn: sqlite3.Connection, run_id: str, stage: str, status: str,
              payload: dict | None = None) -> None:
    with conn:
        conn.execute(
            "INSERT INTO checkpoint_logs (run_id, stage, status, payload) VALUES (?, ?, ?, ?)",
            (run_id, stage, status,
             json.dumps(payload, default=str) if payload is not None else None),
        )


def latest_run_events(conn: sqlite3.Connection) -> list[dict]:
    """All checkpoint rows of the most recent run, oldest first."""
    row = conn.execute("SELECT run_id FROM checkpoint_logs ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return []
    cur = conn.execute(
        "SELECT run_id, stage, status, payload, created_at FROM checkpoint_logs "
        "WHERE run_id = ? ORDER BY id",
        (row[0],),
    )
    return [
        {"run_id": r[0], "stage": r[1], "status": r[2],
         "payload": json.loads(r[3]) if r[3] else None, "created_at": r[4]}
        for r in cur.fetchall()
    ]


def describe_run(events: list[dict]) -> str:
    """One-line human summary of a run, flagging interrupted ones."""
    if not events:
        return "no runs recorded yet"
    last = events[-1]
    run_id = events[0]["run_id"]
    if last["status"] == "failed":
        return f"run {run_id}: FAILED during '{last['stage']}'"
    if last["status"] == "started":
        return f"run {run_id}: INTERRUPTED during '{last['stage']}' (started, never completed)"
    return f"run {run_id}: last completed stage '{last['stage']}' at {last['created_at']} UTC"


# --------------------------------------------------------------------------
# Recommendations
# --------------------------------------------------------------------------
def replace_recommendations(conn: sqlite3.Connection, project_id: str, run_id: str,
                            recs: dict[str, list[dict]]) -> dict:
    """Swap in a new recommendation set in ONE transaction.

    A crash at any point leaves the previous set untouched. Users whose list is
    identical to an already-pushed one keep their ``pushed_at`` so they are not
    sent over the network again (bandwidth matters in this project).
    """
    existing = {
        r[0]: (r[1], r[2])
        for r in conn.execute(
            "SELECT user_id, item_ids, pushed_at FROM recommendations WHERE project_id = ?",
            (project_id,),
        )
    }
    rows, already_synced = [], 0
    for user_id, items in recs.items():
        payload = json.dumps(list(items), sort_keys=True)
        old = existing.get(user_id)
        pushed_at = old[1] if old is not None and old[0] == payload else None
        already_synced += pushed_at is not None
        rows.append((project_id, user_id, payload, run_id, pushed_at))

    with conn:
        conn.execute("DELETE FROM recommendations WHERE project_id = ?", (project_id,))
        conn.executemany(
            "INSERT INTO recommendations (project_id, user_id, item_ids, run_id, pushed_at) "
            "VALUES (?, ?, ?, ?, ?)",
            rows,
        )
    return {
        "users": len(rows),
        "already_synced": already_synced,
        "to_push": len(rows) - already_synced,
        "removed": len(set(existing) - set(recs)),
    }


def count_recommendations(conn: sqlite3.Connection, project_id: str) -> tuple[int, int]:
    """(total, unpushed) recommendation rows for a project."""
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(pushed_at IS NULL), 0) FROM recommendations "
        "WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    return int(row[0]), int(row[1])


def fetch_unpushed(conn: sqlite3.Connection, project_id: str,
                   limit: int) -> list[tuple[str, list[dict]]]:
    cur = conn.execute(
        "SELECT user_id, item_ids FROM recommendations "
        "WHERE project_id = ? AND pushed_at IS NULL ORDER BY user_id LIMIT ?",
        (project_id, limit),
    )
    return [(r[0], json.loads(r[1])) for r in cur.fetchall()]


def mark_pushed(conn: sqlite3.Connection, project_id: str, user_ids: list[str]) -> int:
    """Mark users as pushed. Returns how many rows were actually updated."""
    with conn:
        before = conn.total_changes
        conn.executemany(
            "UPDATE recommendations SET pushed_at = datetime('now') "
            "WHERE project_id = ? AND user_id = ?",
            [(project_id, u) for u in user_ids],
        )
        return conn.total_changes - before
