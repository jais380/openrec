import json

import numpy as np
import pandas as pd
import pytest

from conftest import PROJECT, ev, insert_events, taste_group_events
from openrec_cli_package.prepare import NoDataError, build_ratings, EVENT_COLUMNS, clean
from openrec_cli_package.store import (
    count_recommendations,
    describe_run,
    latest_run_events,
    mark_pushed,
    replace_recommendations,
)
from openrec_cli_package.train import (
    TrainConfig,
    _score_rows,
    evaluate,
    fit_full,
    recommend_all,
    train_project,
)

def it(item_id, score=0.9):
    return {"itemId": item_id, "score": score}


FAST = dict(n_factors=3, n_epochs=60, seed=1)


def ids(items):
    return [i["itemId"] for i in items]


def taste_ratings(hold_out=True):
    events, expected = taste_group_events(hold_out)
    df = pd.DataFrame(events, columns=EVENT_COLUMNS)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df, _ = clean(df)
    return build_ratings(df), expected


def test_svd_ranks_the_held_out_liked_item_first():
    ratings, expected = taste_ratings()
    algo, trainset = fit_full(ratings, TrainConfig(**FAST))
    recs = recommend_all(algo, trainset, top_n=2)
    hits = sum(recs[u][0]["itemId"] == item for u, item in expected.items())
    assert hits >= 18, f"only {hits}/20 users got the held-out liked item as #1"


def test_recommendations_never_include_items_the_user_already_has():
    ratings, _ = taste_ratings()
    algo, trainset = fit_full(ratings, TrainConfig(**FAST))
    recs = recommend_all(algo, trainset, top_n=10)
    seen = ratings.groupby("user")["item"].apply(set).to_dict()
    assert all(not (set(ids(items)) & seen[user]) for user, items in recs.items())
    assert all(len(items) <= 10 for items in recs.values())


def test_vectorised_scores_match_surprise_predict():
    ratings, _ = taste_ratings()
    algo, trainset = fit_full(ratings, TrainConfig(**FAST))
    scores = _score_rows(algo, trainset, 0, trainset.n_users)
    checked = 0
    for u in range(trainset.n_users):
        for i in range(trainset.n_items):
            if np.isfinite(scores[u, i]):
                est = algo.predict(trainset.to_raw_uid(u), trainset.to_raw_iid(i), clip=False).est
                assert scores[u, i] == pytest.approx(est, abs=1e-6)
                checked += 1
    assert checked > 0


def test_scores_are_normalised_rounded_and_sorted_best_first():
    ratings, _ = taste_ratings()
    algo, trainset = fit_full(ratings, TrainConfig(**FAST))
    for items in recommend_all(algo, trainset, top_n=5).values():
        scores = [i["score"] for i in items]
        assert set(items[0]) == {"itemId", "score"}
        assert all(0.0 <= sc <= 1.0 for sc in scores)
        assert scores == sorted(scores, reverse=True)
        assert all(sc == round(sc, 3) for sc in scores)


def test_normalise_score_maps_the_rating_scale_to_unit_interval():
    from openrec_cli_package.train import normalise_score
    assert normalise_score(1.0, (1.0, 5.0)) == 0.0
    assert normalise_score(5.0, (1.0, 5.0)) == 1.0
    assert normalise_score(3.0, (1.0, 5.0)) == 0.5
    assert normalise_score(7.5, (1.0, 5.0)) == 1.0 and normalise_score(-2, (1.0, 5.0)) == 0.0


def test_same_seed_gives_identical_recommendations():
    ratings, _ = taste_ratings()
    runs = []
    for _ in range(2):
        algo, trainset = fit_full(ratings, TrainConfig(**FAST))
        runs.append(recommend_all(algo, trainset, top_n=5))
    assert runs[0] == runs[1]


def test_chunking_does_not_change_results():
    ratings, _ = taste_ratings()
    algo, trainset = fit_full(ratings, TrainConfig(**FAST))
    assert recommend_all(algo, trainset, 5, chunk_users=3) == recommend_all(algo, trainset, 5, chunk_users=1024)


def test_progress_callback_reports_every_user():
    ratings, _ = taste_ratings()
    algo, trainset = fit_full(ratings, TrainConfig(**FAST))
    seen = []
    recommend_all(algo, trainset, 3, chunk_users=7, on_progress=seen.append)
    assert sum(seen) == trainset.n_users


def test_knn_produces_recommendations():
    ratings, _ = taste_ratings()
    algo, trainset = fit_full(ratings, TrainConfig(algo="knn"))
    recs = recommend_all(algo, trainset, top_n=3)
    assert recs and all(len(v) <= 3 for v in recs.values())


def test_unknown_algo_is_rejected():
    ratings, _ = taste_ratings()
    with pytest.raises(ValueError):
        fit_full(ratings, TrainConfig(algo="magic"))


def test_evaluate_reports_error_and_ranking_metrics():
    ratings, _ = taste_ratings()
    metrics = evaluate(ratings, TrainConfig(**FAST))
    assert {"rmse", "mae", "precision_at_10", "recall_at_10", "n_train", "n_test"} <= set(metrics)
    assert np.isfinite(metrics["rmse"]) and metrics["rmse"] < 2.5
    assert metrics["n_train"] + metrics["n_test"] == len(ratings)


def test_evaluate_skips_tiny_datasets():
    ratings = build_ratings(pd.DataFrame(
        [ev("u1", "i1", "rating", 4.0)], columns=EVENT_COLUMNS).assign(
        timestamp=lambda d: pd.to_datetime(d["timestamp"], utc=True)))
    assert evaluate(ratings, TrainConfig()) is None


# ---------------------------------------------------------------- pipeline + store
def test_train_project_end_to_end_logs_every_stage(conn):
    insert_events(conn, taste_group_events()[0])
    result = train_project(conn, PROJECT, TrainConfig(**FAST))

    assert result["stored"]["users"] == 20 and result["stored"]["to_push"] == 20
    assert count_recommendations(conn, PROJECT) == (20, 20)

    events = latest_run_events(conn)
    stages = [(e["stage"], e["status"]) for e in events]
    assert stages == [(s, st) for s in ("prepare", "evaluate", "train", "recommend", "store")
                      for st in ("started", "completed")]
    assert "completed" in describe_run(events)


def test_retraining_on_unchanged_data_does_not_resend_pushed_users(conn):
    insert_events(conn, taste_group_events()[0])
    train_project(conn, PROJECT, TrainConfig(**FAST))
    mark_pushed(conn, PROJECT, [f"u{i}" for i in range(20)])
    assert count_recommendations(conn, PROJECT) == (20, 0)

    again = train_project(conn, PROJECT, TrainConfig(**FAST))
    assert again["stored"]["already_synced"] == 20 and again["stored"]["to_push"] == 0
    assert count_recommendations(conn, PROJECT) == (20, 0)


def test_failed_run_is_recorded_and_reported(conn):
    with pytest.raises(NoDataError):
        train_project(conn, PROJECT, TrainConfig())
    events = latest_run_events(conn)
    assert events[-1]["stage"] == "prepare" and events[-1]["status"] == "failed"
    assert "FAILED" in describe_run(events)


def test_started_without_completion_is_reported_as_interrupted(conn):
    from openrec_cli_package.store import log_stage
    log_stage(conn, "run1", "train", "started")           # simulates a power cut mid-training
    assert "INTERRUPTED" in describe_run(latest_run_events(conn))


def test_replace_recommendations_is_atomic(conn):
    old = {"u1": [it("a"), it("b")], "u2": [it("c")]}
    replace_recommendations(conn, PROJECT, "r1", old)
    with pytest.raises(Exception):
        # a NULL user id violates NOT NULL AFTER the old rows were deleted inside the transaction
        replace_recommendations(conn, PROJECT, "r2", {"u1": [it("z")], None: [it("y")]})
    rows = dict(conn.execute("SELECT user_id, item_ids FROM recommendations WHERE project_id = ?",
                             (PROJECT,)).fetchall())
    assert {u: json.loads(v) for u, v in rows.items()} == old


def test_replace_recommendations_keeps_pushed_state_only_for_unchanged_lists(conn):
    replace_recommendations(conn, PROJECT, "r1", {"u1": [it("a")], "u2": [it("b")], "u3": [it("c")]})
    mark_pushed(conn, PROJECT, ["u1", "u2", "u3"])
    stats = replace_recommendations(conn, PROJECT, "r2", {"u1": [it("a")], "u2": [it("CHANGED")]})
    assert stats == {"users": 2, "already_synced": 1, "to_push": 1, "removed": 1}
    assert count_recommendations(conn, PROJECT) == (2, 1)
