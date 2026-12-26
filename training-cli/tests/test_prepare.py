import numpy as np
import pandas as pd
import pytest

from conftest import PROJECT, ev, insert_events
from openrec_cli_package.prepare import (
    EVENT_COLUMNS,
    NoDataError,
    build_ratings,
    clean,
    k_core,
    prepare,
    to_surprise_dataset,
)


def frame(events):
    df = pd.DataFrame(events, columns=EVENT_COLUMNS)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    return df


def rating_of(out, user, item):
    row = out[(out["user"] == user) & (out["item"] == item)]
    assert len(row) == 1, f"expected exactly one row for {user}/{item}"
    return float(row["rating"].iloc[0])


def test_repeat_views_and_click_match_hand_calculation():
    # 3 views: 1.0*(1+ln 3) = 2.0986 ; 1 click: 2.0*(1+ln 1) = 2.0 ; total 4.0986
    df = frame([ev("u1", "i1", "view")] * 3 + [ev("u1", "i1", "click")])
    out = build_ratings(df)
    assert rating_of(out, "u1", "i1") == pytest.approx(4.098612, rel=1e-5)


def test_single_view_maps_to_scale_minimum():
    assert rating_of(build_ratings(frame([ev("u1", "i1", "view")])), "u1", "i1") == pytest.approx(1.0)


def test_purchase_plus_activity_is_capped_at_scale_max():
    df = frame([ev("u1", "i1", "purchase")] + [ev("u1", "i1", "view")] * 20)
    assert rating_of(build_ratings(df), "u1", "i1") == 5.0


def test_explicit_rating_beats_implicit_signals():
    df = frame([ev("u1", "i1", "rating", 2.0, "2026-01-01T00:00:00Z"),
                ev("u1", "i1", "purchase", 1.0, "2026-02-01T00:00:00Z")])
    assert rating_of(build_ratings(df), "u1", "i1") == 2.0


def test_latest_explicit_rating_wins_regardless_of_input_order():
    rows = [ev("u1", "i1", "rating", 4.0, "2026-03-01T00:00:00Z"),
            ev("u1", "i1", "rating", 2.0, "2026-01-01T00:00:00Z")]
    assert rating_of(build_ratings(frame(rows)), "u1", "i1") == 4.0
    assert rating_of(build_ratings(frame(rows[::-1])), "u1", "i1") == 4.0


def test_timestamp_tie_between_explicit_ratings_is_deterministic():
    rows = [ev("u1", "i1", "rating", 2.0), ev("u1", "i1", "rating", 4.0)]
    assert rating_of(build_ratings(frame(rows)), "u1", "i1") == 4.0
    assert rating_of(build_ratings(frame(rows[::-1])), "u1", "i1") == 4.0


def test_one_row_per_user_item_pair_and_expected_columns():
    df = frame([ev("u1", "i1", "view"), ev("u1", "i1", "click"), ev("u1", "i2", "view"),
                ev("u2", "i1", "rating", 3.0)])
    out = build_ratings(df)
    assert not out.duplicated(["user", "item"]).any()
    assert list(out.columns) == ["user", "item", "rating", "last_ts"]
    assert out["rating"].dtype == np.float32
    assert out["rating"].between(1.0, 5.0).all()


def test_output_is_identical_for_shuffled_input():
    rng_rows = [ev(f"u{u}", f"i{i}", t) for u in range(6) for i in range(4)
                for t in ("view", "click")] + [ev("u0", "i0", "rating", 3.0)]
    df = frame(rng_rows)
    a = build_ratings(df)
    b = build_ratings(df.sample(frac=1.0, random_state=7))
    pd.testing.assert_frame_equal(a, b)


def test_empty_input_returns_empty_frame_with_columns():
    out = build_ratings(frame([]))
    assert out.empty and list(out.columns) == ["user", "item", "rating", "last_ts"]


def test_custom_weights_change_the_result_and_must_cover_all_types():
    df = frame([ev("u1", "i1", "click")])
    assert rating_of(build_ratings(df, weights={"view": 1, "click": 3, "purchase": 5}), "u1", "i1") == 3.0
    with pytest.raises(ValueError):
        build_ratings(df, weights={"view": 1})


def test_clean_drops_and_counts_bad_rows():
    rows = [ev("u1", "i1", "view"),
            ev(None, "i1", "view"),                       # missing user
            ev("u1", "i2", "hover"),                      # unknown event type
            ev("u1", "i3", "rating", 9.0),                # rating outside scale
            ev("u1", "i4", "rating", float("nan")),       # rating without a value
            ev("u1", "i5", "click", float("nan"))]        # implicit rows do not need a value
    df, report = clean(frame(rows))
    assert report["rows_loaded"] == 6
    assert report["dropped_missing_fields"] == 1
    assert report["dropped_unknown_event_type"] == 1
    assert report["dropped_invalid_rating"] == 2
    assert report["rows_kept"] == 2 and report["rows_dropped"] == 4
    assert set(df["item_id"]) == {"i1", "i5"}


def test_k_core_removes_sparse_users_and_items_until_stable():
    ratings = pd.DataFrame({
        "user": ["u1", "u1", "u2", "u2", "u3"],
        "item": ["i1", "i2", "i1", "i2", "i3"],
        "rating": [5.0, 4.0, 3.0, 2.0, 5.0],
    })
    out = k_core(ratings, min_user=2, min_item=2)
    assert set(out["user"]) == {"u1", "u2"} and set(out["item"]) == {"i1", "i2"}


def test_prepare_end_to_end_from_sqlite(conn):
    insert_events(conn, [ev("u1", "i1", "view")] * 2 + [ev("u1", "i2", "purchase"),
                                                       ev("u2", "i1", "rating", 4.0),
                                                       ev("u2", "i3", "hover")])
    ratings, report = prepare(conn, PROJECT)
    assert report["rows_loaded"] == 5 and report["dropped_unknown_event_type"] == 1
    assert report["pairs"] == 3 and report["users"] == 2 and report["items"] == 2
    assert report["density"] == pytest.approx(3 / (2 * 2))
    assert len(to_surprise_dataset(ratings).raw_ratings) == 3


def test_prepare_only_reads_the_requested_project(conn):
    insert_events(conn, [ev("u1", "i1", "view")], project="other")
    with pytest.raises(NoDataError):
        prepare(conn, PROJECT)


def test_prepare_raises_when_filters_remove_everything(conn):
    insert_events(conn, [ev("u1", "i1", "view")])
    with pytest.raises(NoDataError):
        prepare(conn, PROJECT, min_user=5)
