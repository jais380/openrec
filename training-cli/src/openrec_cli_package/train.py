"""Train a collaborative-filtering model and produce top-N recommendations.

Stages (each one is logged to ``checkpoint_logs``): prepare -> evaluate -> train
-> recommend -> store. The final ``store`` step swaps the new recommendation set
in atomically, so a crash at any earlier point leaves the previous set intact.
"""
from __future__ import annotations

import sqlite3
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd
from surprise import SVD, KNNWithMeans, accuracy
from surprise.model_selection import train_test_split

from openrec_cli_package.prepare import (
    DEFAULT_SCALE,
    DEFAULT_WEIGHTS,
    prepare,
    to_surprise_dataset,
)
from openrec_cli_package.store import (
    ensure_tables,
    log_stage,
    new_run_id,
    replace_recommendations,
)

MIN_PAIRS_FOR_EVAL = 20
SUPPORTED_ALGOS = ("svd", "knn")


@dataclass(frozen=True)
class TrainConfig:
    algo: str = "svd"                      # "svd" (default, lean) or "knn" (item-based, memory heavy)
    n_factors: int = 50
    n_epochs: int = 20
    lr_all: float = 0.005
    reg_all: float = 0.02
    knn_k: int = 40
    top_n: int = 10
    test_size: float = 0.2
    seed: int = 42
    relevance_threshold: float = 3.5       # a held-out rating >= this counts as "relevant"
    scale: tuple[float, float] = DEFAULT_SCALE
    weights: tuple[tuple[str, float], ...] = tuple(DEFAULT_WEIGHTS.items())
    min_user: int = 1
    min_item: int = 1
    skip_eval: bool = False


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
def make_algo(cfg: TrainConfig):
    if cfg.algo == "svd":
        return SVD(n_factors=cfg.n_factors, n_epochs=cfg.n_epochs, lr_all=cfg.lr_all,
                   reg_all=cfg.reg_all, random_state=cfg.seed)
    if cfg.algo == "knn":
        return KNNWithMeans(k=cfg.knn_k, min_k=1, verbose=False,
                            sim_options={"name": "cosine", "user_based": False})
    raise ValueError(f"Unknown algo '{cfg.algo}'. Choose one of {SUPPORTED_ALGOS}.")


def precision_recall_at_k(predictions, k: int = 10, threshold: float = 3.5) -> tuple[float, float]:
    """Mean precision@k and recall@k over users (recipe from the Surprise FAQ)."""
    per_user = defaultdict(list)
    for uid, _iid, true_r, est, _ in predictions:
        per_user[uid].append((est, true_r))

    precisions, recalls = [], []
    for ratings in per_user.values():
        ratings.sort(key=lambda x: x[0], reverse=True)
        n_rel = sum(true_r >= threshold for _, true_r in ratings)
        top = ratings[:k]
        n_rec_k = sum(est >= threshold for est, _ in top)
        n_hit = sum((true_r >= threshold) and (est >= threshold) for est, true_r in top)
        precisions.append(n_hit / n_rec_k if n_rec_k else 0.0)
        recalls.append(n_hit / n_rel if n_rel else 0.0)
    if not precisions:
        return 0.0, 0.0
    return float(np.mean(precisions)), float(np.mean(recalls))


def evaluate(ratings: pd.DataFrame, cfg: TrainConfig) -> dict | None:
    """Hold out part of the ratings, train on the rest, report error and ranking metrics.

    Returns None when there is too little data for a meaningful split.
    """
    if len(ratings) < MIN_PAIRS_FOR_EVAL:
        return None
    data = to_surprise_dataset(ratings, cfg.scale)
    trainset, testset = train_test_split(data, test_size=cfg.test_size, random_state=cfg.seed)
    if not testset:
        return None

    algo = make_algo(cfg)
    algo.fit(trainset)
    preds = algo.test(testset)
    precision, recall = precision_recall_at_k(preds, cfg.top_n, cfg.relevance_threshold)
    return {
        "rmse": float(accuracy.rmse(preds, verbose=False)),
        "mae": float(accuracy.mae(preds, verbose=False)),
        f"precision_at_{cfg.top_n}": precision,
        f"recall_at_{cfg.top_n}": recall,
        "n_train": int(trainset.n_ratings),
        "n_test": len(testset),
    }


def fit_full(ratings: pd.DataFrame, cfg: TrainConfig):
    """Train on ALL ratings (after evaluation) to produce the production model."""
    data = to_surprise_dataset(ratings, cfg.scale)
    trainset = data.build_full_trainset()
    algo = make_algo(cfg)
    algo.fit(trainset)
    return algo, trainset


# --------------------------------------------------------------------------
# Recommendations
# --------------------------------------------------------------------------
def _score_rows(algo, trainset, start: int, stop: int) -> np.ndarray:
    """Predicted scores for users [start, stop) against every item; seen items get -inf."""
    n_items = trainset.n_items
    if isinstance(algo, SVD):
        # Vectorised: mu + bu + bi + pu . qi  (same formula Surprise uses internally)
        mu = trainset.global_mean if algo.biased else 0.0
        scores = mu + algo.bu[start:stop, None] + algo.bi[None, :] + algo.pu[start:stop] @ algo.qi.T
    else:
        scores = np.empty((stop - start, n_items), dtype=np.float64)
        for local, inner_u in enumerate(range(start, stop)):
            raw_u = trainset.to_raw_uid(inner_u)
            for inner_i in range(n_items):
                scores[local, inner_i] = algo.predict(raw_u, trainset.to_raw_iid(inner_i), clip=False).est

    for local, inner_u in enumerate(range(start, stop)):
        seen = [i for i, _ in trainset.ur[inner_u]]
        scores[local, seen] = -np.inf
    return scores


def _top_n_rows(scores: np.ndarray, n: int) -> list[list[tuple[int, float]]]:
    """(item index, score) of the n best finite scores per row; ties broken by item index."""
    k = min(n, scores.shape[1])
    cand = np.argpartition(-scores, k - 1, axis=1)[:, :k]
    cand_scores = np.take_along_axis(scores, cand, axis=1)
    result = []
    for row in range(scores.shape[0]):
        order = np.lexsort((cand[row], -cand_scores[row]))
        result.append([(int(cand[row][j]), float(cand_scores[row][j]))
                       for j in order if np.isfinite(cand_scores[row][j])])
    return result


def normalise_score(estimate: float, scale: tuple[float, float]) -> float:
    """Predicted rating -> 0..1 (the server's `score` field), rounded to keep payloads small."""
    lo, hi = scale
    return round(min(1.0, max(0.0, (estimate - lo) / (hi - lo))), 3)


def recommend_all(algo, trainset, top_n: int = 10, *, scale: tuple[float, float] = DEFAULT_SCALE,
                  chunk_users: int = 1024,
                  on_progress: Callable[[int], None] | None = None) -> dict[str, list[dict]]:
    """Top-N unseen items per user as [{"itemId": ..., "score": 0..1}, ...], best first.

    Users are processed in chunks so memory stays bounded: chunk_users x n_items floats.
    """
    recs: dict[str, list[dict]] = {}
    for start in range(0, trainset.n_users, chunk_users):
        stop = min(start + chunk_users, trainset.n_users)
        rows = _top_n_rows(_score_rows(algo, trainset, start, stop), top_n)
        for offset, inner_items in enumerate(rows):
            if inner_items:                      # skip users who have already seen everything
                raw_u = trainset.to_raw_uid(start + offset)
                recs[raw_u] = [{"itemId": trainset.to_raw_iid(i), "score": normalise_score(sc, scale)}
                               for i, sc in inner_items]
        if on_progress:
            on_progress(stop - start)
    return recs


# --------------------------------------------------------------------------
# Orchestration with checkpoints
# --------------------------------------------------------------------------
@contextmanager
def _stage(conn, run_id: str, name: str, on_stage: Callable[[str], None] | None):
    """Log started/completed/failed for a stage, with its duration."""
    log_stage(conn, run_id, name, "started")
    if on_stage:
        on_stage(name)
    info: dict = {}
    t0 = time.perf_counter()
    try:
        yield info
    except BaseException as exc:                 # includes KeyboardInterrupt: record, then re-raise
        log_stage(conn, run_id, name, "failed", {"error": repr(exc)})
        raise
    info["seconds"] = round(time.perf_counter() - t0, 3)
    log_stage(conn, run_id, name, "completed", info)


def train_project(conn: sqlite3.Connection, project_id: str, cfg: TrainConfig | None = None, *,
                  on_stage: Callable[[str], None] | None = None,
                  on_progress: Callable[[int], None] | None = None,
                  on_ranking_start: Callable[[int], None] | None = None) -> dict:
    """prepare -> evaluate -> train -> recommend -> store. Returns a summary dict."""
    cfg = cfg or TrainConfig()
    ensure_tables(conn)
    run_id = new_run_id()
    weights = dict(cfg.weights)

    with _stage(conn, run_id, "prepare", on_stage) as info:
        ratings, report = prepare(conn, project_id, scale=cfg.scale, weights=weights,
                                  min_user=cfg.min_user, min_item=cfg.min_item)
        info.update({k: v for k, v in report.items() if k != "events_by_type"})

    metrics = None
    if not cfg.skip_eval:
        with _stage(conn, run_id, "evaluate", on_stage) as info:
            metrics = evaluate(ratings, cfg)
            info.update(metrics or {"skipped": f"fewer than {MIN_PAIRS_FOR_EVAL} ratings"})

    with _stage(conn, run_id, "train", on_stage) as info:
        algo, trainset = fit_full(ratings, cfg)
        info.update({"algo": cfg.algo, "n_users": trainset.n_users, "n_items": trainset.n_items})

    with _stage(conn, run_id, "recommend", on_stage) as info:
        if on_ranking_start:
            on_ranking_start(trainset.n_users)
        recs = recommend_all(algo, trainset, cfg.top_n, scale=cfg.scale, on_progress=on_progress)
        info["users_with_recommendations"] = len(recs)

    with _stage(conn, run_id, "store", on_stage) as info:
        stored = replace_recommendations(conn, project_id, run_id, recs)
        info.update(stored)

    return {"run_id": run_id, "report": report, "metrics": metrics, "stored": stored,
            "algo": cfg.algo}
