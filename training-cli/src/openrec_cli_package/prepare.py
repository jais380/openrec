"""Turn raw interaction events into a user-item ratings table.

Pipeline:  SQLite -> DataFrame -> clean -> explicit + implicit ratings -> (k-core) -> Surprise

Implicit feedback (view / click / purchase) is mapped to a pseudo-rating:

    score(type) = weight[type] * (1 + ln(n_events_of_that_type))
    rating      = clip(sum of scores over types, scale_min, scale_max)

Explicit ``rating`` events always win over implicit signals for the same
(user, item) pair, and the most recent explicit rating wins. See ADR-009.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_SCALE: tuple[float, float] = (1.0, 5.0)
DEFAULT_WEIGHTS: dict[str, float] = {"view": 1.0, "click": 2.0, "purchase": 5.0}
VALID_EVENT_TYPES = {"view", "click", "purchase", "rating"}   # the defaults; custom types come from --weights

EVENT_COLUMNS = ["user_id", "item_id", "event_type", "interaction_value", "timestamp"]
EXPLICIT_TYPE = "rating"
RATING_COLUMNS = ["user", "item", "rating", "last_ts"]


class NoDataError(RuntimeError):
    """Raised when there is nothing usable to train on."""


# --------------------------------------------------------------------------
# Loading and cleaning
# --------------------------------------------------------------------------
def load_events(conn: sqlite3.Connection, project_id: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT user_id, item_id, event_type, interaction_value, timestamp "
        "FROM interactions WHERE project_id = ?",
        conn,
        params=(project_id,),
    )
    # format="ISO8601" accepts mixed precision ("...:00Z", "...:00.123Z", "...:00.123456Z"). Without it pandas
    # infers ONE format from the first row and silently turns every non-matching row into NaT.
    df["timestamp"] = pd.to_datetime(df["timestamp"], format="ISO8601", utc=True, errors="coerce")
    return df


def clean(df: pd.DataFrame, scale: tuple[float, float] = DEFAULT_SCALE,
          valid_types: set[str] | None = None) -> tuple[pd.DataFrame, dict]:
    """Drop unusable rows and say how many were dropped and why.

    * Event types are trimmed and lower-cased, so "CLICK" and "click" are the same type.
    * ``valid_types`` are the implicit types that have a weight; ``rating`` is always accepted.
    * Repeated events are deliberately NOT de-duplicated: five clicks on the same item is a
      stronger signal than one. Only ``rating`` rows need a valid value.
    """
    lo, hi = scale
    allowed = set(DEFAULT_WEIGHTS if valid_types is None else valid_types) | {EXPLICIT_TYPE}
    report: dict = {"rows_loaded": len(df)}

    missing = df[["user_id", "item_id", "event_type"]].isna().any(axis=1)
    no_timestamp = df["timestamp"].isna()
    report["dropped_missing_fields"] = int(missing.sum())
    report["dropped_bad_timestamp"] = int((no_timestamp & ~missing).sum())
    df = df[~(missing | no_timestamp)]

    df = df.assign(event_type=df["event_type"].astype(str).str.strip().str.lower())
    known = df["event_type"].isin(allowed)
    report["dropped_unknown_event_type"] = int((~known).sum())
    report["unknown_event_types"] = sorted(df.loc[~known, "event_type"].unique())[:10]
    df = df[known]

    values = pd.to_numeric(df["interaction_value"], errors="coerce")
    is_rating = df["event_type"] == EXPLICIT_TYPE
    bad_rating = is_rating & ~(np.isfinite(values) & values.between(lo, hi))
    report["dropped_invalid_rating"] = int(bad_rating.sum())
    df = df.assign(interaction_value=values)[~bad_rating]

    report["rows_kept"] = len(df)
    report["rows_dropped"] = report["rows_loaded"] - report["rows_kept"]
    return df.reset_index(drop=True), report


def explain_empty(report: dict, accepted: set[str], scale: tuple[float, float]) -> str:
    """Human-readable reason why cleaning removed every event."""
    parts = [f"All {report['rows_loaded']} events were dropped during cleaning."]
    if report["unknown_event_types"]:
        seen = ", ".join(report["unknown_event_types"])
        accepted_text = ", ".join(sorted(accepted | {EXPLICIT_TYPE}))
        parts.append(f"Unknown event types: {seen}. Accepted: {accepted_text}. "
                     f"Give your own types a weight, e.g. --weights {report['unknown_event_types'][0]}=3")
    if report["dropped_bad_timestamp"]:
        parts.append(f"{report['dropped_bad_timestamp']} events have unreadable timestamps.")
    if report["dropped_missing_fields"]:
        parts.append(f"{report['dropped_missing_fields']} events are missing a user, item or type.")
    if report["dropped_invalid_rating"]:
        parts.append(f"{report['dropped_invalid_rating']} 'rating' events are outside the scale "
                     f"{scale[0]}-{scale[1]}.")
    return " ".join(parts)


# --------------------------------------------------------------------------
# Building ratings
# --------------------------------------------------------------------------
def _empty_ratings() -> pd.DataFrame:
    return pd.DataFrame({
        "user": pd.Series(dtype="object"),
        "item": pd.Series(dtype="object"),
        "rating": pd.Series(dtype="float32"),
        "last_ts": pd.Series(dtype="datetime64[ns, UTC]"),
    })


def _explicit_ratings(df: pd.DataFrame) -> pd.DataFrame:
    rated = df.loc[df["event_type"] == "rating"]
    if rated.empty:
        return _empty_ratings()
    latest = (
        # Sort so "last" is deterministic: newest timestamp wins, ties go to the larger value.
        rated.sort_values(["timestamp", "interaction_value"], kind="mergesort")
        .drop_duplicates(["user_id", "item_id"], keep="last")
    )
    return latest.rename(columns={"user_id": "user", "item_id": "item",
                                  "interaction_value": "rating", "timestamp": "last_ts"})[RATING_COLUMNS]


def _implicit_ratings(df: pd.DataFrame, weights: dict[str, float],
                      scale: tuple[float, float]) -> pd.DataFrame:
    implicit = df.loc[df["event_type"] != "rating"]
    if implicit.empty:
        return _empty_ratings()

    per_type = (
        implicit.groupby(["user_id", "item_id", "event_type"])
        .agg(n=("timestamp", "size"), last_ts=("timestamp", "max"))
        .reset_index()
    )
    # Diminishing returns: 3 views is more than 1 view, but not 3x as much.
    per_type["score"] = per_type["event_type"].map(weights) * (1.0 + np.log(per_type["n"]))

    per_pair = (
        per_type.groupby(["user_id", "item_id"], as_index=False)
        .agg(score=("score", "sum"), last_ts=("last_ts", "max"))
    )
    per_pair["rating"] = per_pair["score"].clip(*scale)
    return per_pair.rename(columns={"user_id": "user", "item_id": "item"})[RATING_COLUMNS]


def build_ratings(df: pd.DataFrame, scale: tuple[float, float] = DEFAULT_SCALE,
                  weights: dict[str, float] | None = None) -> pd.DataFrame:
    """Pure transformation: cleaned events in, one rating per (user, item) out."""
    weights = dict(DEFAULT_WEIGHTS if weights is None else weights)
    if df.empty:
        return _empty_ratings()
    unknown = set(df["event_type"]) - set(weights) - {EXPLICIT_TYPE}
    if unknown:
        raise ValueError(f"No weight defined for event type(s): {sorted(unknown)}")

    frames = [f for f in (_explicit_ratings(df), _implicit_ratings(df, weights, scale)) if not f.empty]
    if not frames:
        return _empty_ratings()

    # Explicit rows come first, so keep="first" gives them priority.
    combined = pd.concat(frames, ignore_index=True)
    combined = combined.drop_duplicates(["user", "item"], keep="first")
    combined = combined.sort_values(["user", "item"]).reset_index(drop=True)
    combined["rating"] = combined["rating"].astype("float32")
    return combined[RATING_COLUMNS]


def k_core(ratings: pd.DataFrame, min_user: int = 1, min_item: int = 1) -> pd.DataFrame:
    """Repeatedly drop users/items with too few interactions until stable."""
    while True:
        n = len(ratings)
        if n == 0:
            return ratings
        ratings = ratings[ratings.groupby("user")["item"].transform("size") >= min_user]
        ratings = ratings[ratings.groupby("item")["user"].transform("size") >= min_item]
        if len(ratings) == n:
            return ratings.reset_index(drop=True)


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------
def prepare(conn: sqlite3.Connection, project_id: str, *,
            scale: tuple[float, float] = DEFAULT_SCALE,
            weights: dict[str, float] | None = None,
            min_user: int = 1, min_item: int = 1) -> tuple[pd.DataFrame, dict]:
    """Load events for a project and return (ratings, report)."""
    weights = dict(DEFAULT_WEIGHTS if weights is None else weights)
    raw = load_events(conn, project_id)
    if raw.empty:
        raise NoDataError(f"No interactions found for project {project_id}. Run 'openrec sync' first.")

    df, report = clean(raw, scale, valid_types=set(weights))
    report["events_by_type"] = df["event_type"].value_counts().sort_index().to_dict()
    if df.empty:
        raise NoDataError(explain_empty(report, set(weights), scale))

    ratings = build_ratings(df, scale, weights)
    report["pairs_before_filter"] = len(ratings)
    ratings = k_core(ratings, min_user, min_item)
    report["dropped_by_k_core"] = report["pairs_before_filter"] - len(ratings)

    if ratings.empty:
        raise NoDataError("No usable ratings left after cleaning and filtering. "
                          "Check --min-user/--min-item and your event data.")

    n_users, n_items = ratings["user"].nunique(), ratings["item"].nunique()
    report.update({
        "users": n_users,
        "items": n_items,
        "pairs": len(ratings),
        "density": len(ratings) / (n_users * n_items),
        "rating_mean": float(ratings["rating"].mean()),
    })
    return ratings, report


def to_surprise_dataset(ratings: pd.DataFrame, scale: tuple[float, float] = DEFAULT_SCALE):
    """Wrap a ratings table (user, item, rating) in a Surprise Dataset."""
    from surprise import Dataset, Reader  # imported lazily: keeps prepare usable without a Surprise build

    return Dataset.load_from_df(ratings[["user", "item", "rating"]], Reader(rating_scale=scale))


def write_sample(ratings: pd.DataFrame, path: str | Path, n: int = 20, seed: int = 42) -> Path:
    """Write a small random sample to CSV for manual sanity checking."""
    path = Path(path)
    ratings.sample(min(n, len(ratings)), random_state=seed).sort_values(["user", "item"]).to_csv(path, index=False)
    return path
