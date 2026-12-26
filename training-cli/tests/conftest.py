import sqlite3
import uuid

import pytest

from openrec_cli_package.db import init_db
from openrec_cli_package.store import ensure_tables

PROJECT = "proj-1"
TS = "2026-01-01T00:00:00.000Z"


def ev(user, item, etype, value=1.0, ts=TS):
    """One raw event tuple: (user, item, event_type, interaction_value, timestamp)."""
    return (user, item, etype, value, ts)


def insert_events(conn, events, project=PROJECT):
    conn.executemany(
        "INSERT INTO interactions (id, project_id, user_id, item_id, event_type, interaction_value, timestamp) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(uuid.uuid4().hex, project, u, i, t, v, ts) for u, i, t, v, ts in events],
    )
    conn.commit()


def taste_group_events(hold_out=True):
    """20 users in two taste groups.

    Group A (u0-u9) loves items a0-a4 and dislikes b0-b4; group B is the opposite.
    With hold_out=True every user is missing ONE liked and ONE disliked item, so a
    good model must rank the held-out liked item above the held-out disliked one.
    Returns (events, expected) where expected[user] = the held-out liked item.
    """
    events, expected = [], {}
    for u in range(20):
        group_a = u < 10
        liked = [f"{'a' if group_a else 'b'}{k}" for k in range(5)]
        disliked = [f"{'b' if group_a else 'a'}{k}" for k in range(5)]
        held_liked, held_disliked = liked[u % 5], disliked[(u + 2) % 5]
        expected[f"u{u}"] = held_liked
        for item in liked:
            if not (hold_out and item == held_liked):
                events.append(ev(f"u{u}", item, "rating", 5.0))
        for item in disliked:
            if not (hold_out and item == held_disliked):
                events.append(ev(f"u{u}", item, "rating", 1.0))
    return events, expected


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    init_db(path)
    return path


@pytest.fixture
def conn(db_path):
    c = sqlite3.connect(db_path)
    ensure_tables(c)
    yield c
    c.close()
