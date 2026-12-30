"""CLI commands for the ML half of openRec: prepare, train, push, status, run.

Hook into the existing Typer app with two lines in cli.py:

    from openrec_cli_package.ml_commands import register
    register(app, sync_fn=sync)        # after the `sync` command is defined
"""
from __future__ import annotations

import sys
from typing import Callable, Optional

import httpx
import typer
from tqdm import tqdm

from openrec_cli_package.db import openrec_db
from openrec_cli_package.http import get_client
from openrec_cli_package.prepare import (
    DEFAULT_WEIGHTS,
    NoDataError,
    prepare as run_prepare,
    write_sample,
)
from openrec_cli_package.push import DEFAULT_MAX_PAYLOAD_BYTES, MAX_BATCH, PushError, push_recommendations
from openrec_cli_package.store import (
    count_recommendations,
    describe_run,
    ensure_tables,
    latest_run_events,
    log_stage,
    new_run_id,
)
from openrec_cli_package.train import SUPPORTED_ALGOS, TrainConfig, train_project

HANDLED_ERRORS = (NoDataError, PushError, ValueError, httpx.HTTPError)

# The `sync` command lives in cli.py; register() stores it here so `run` can call it
# (and so tests can replace it without touching the network).
_HOOKS: dict[str, Optional[Callable]] = {"sync": None}


def _describe(exc: Exception) -> str:
    """Short, useful text for an error; for HTTP errors include what the SERVER said."""
    if isinstance(exc, httpx.HTTPStatusError):
        body = " ".join(exc.response.text.split())[:300]
        text = f"{exc.response.status_code} {exc.response.reason_phrase} from {exc.request.url.path}"
        return f"{text}: {body}" if body else text
    return str(exc)


def _fail(message: str) -> typer.Exit:
    typer.secho(f"Error: {message}", fg="red", err=True)
    return typer.Exit(code=1)


def _parse_weights(text: Optional[str]) -> dict[str, float]:
    """'view=1,click=2,add_to_cart=3' -> dict, merged over the defaults (names are lower-cased)."""
    weights = dict(DEFAULT_WEIGHTS)
    if not text:
        return weights
    for part in text.split(","):
        key, _, value = part.partition("=")
        key = key.strip().lower()
        if not key or not value.strip():
            raise ValueError(f"Bad --weights entry '{part}'. Use name=number, e.g. view=1,click=2")
        try:
            number = float(value)
        except ValueError:
            raise ValueError(f"Weight for '{key}' must be a number, got '{value.strip()}'") from None
        if number <= 0:
            raise ValueError(f"Weight for '{key}' must be greater than 0")
        weights[key] = number
    return weights


def _print_report(report: dict) -> None:
    typer.echo(f"Events loaded:   {report['rows_loaded']}  (kept {report['rows_kept']}, dropped {report['rows_dropped']})")
    if report["rows_dropped"]:
        unknown = f" {report['unknown_event_types']}" if report["unknown_event_types"] else ""
        typer.echo(f"  dropped: missing fields {report['dropped_missing_fields']}, "
                   f"unreadable timestamps {report['dropped_bad_timestamp']}, "
                   f"unknown event types {report['dropped_unknown_event_type']}{unknown}, "
                   f"invalid ratings {report['dropped_invalid_rating']}")
    typer.echo(f"Events by type:  {report['events_by_type']}")
    typer.echo(f"Ratings:         {report['pairs']} user-item pairs  "
               f"({report['users']} users x {report['items']} items, density {report['density']:.2%})")
    if report["dropped_by_k_core"]:
        typer.echo(f"  k-core filter removed {report['dropped_by_k_core']} pairs")
    typer.echo(f"Mean rating:     {report['rating_mean']:.2f}")


def _print_metrics(metrics: Optional[dict], top_n: int) -> None:
    if metrics is None:
        typer.echo("Evaluation:      skipped (too little data for a train/test split)")
        return
    typer.echo(
        f"Evaluation:      RMSE {metrics['rmse']:.3f}  MAE {metrics['mae']:.3f}  "
        f"precision@{top_n} {metrics[f'precision_at_{top_n}']:.3f}  "
        f"recall@{top_n} {metrics[f'recall_at_{top_n}']:.3f}  "
        f"(train {metrics['n_train']}, test {metrics['n_test']})"
    )


def register(app: typer.Typer, sync_fn: Optional[Callable] = None) -> None:
    _HOOKS["sync"] = sync_fn
    db_opt = lambda: typer.Option("openrec.db", envvar="OPENREC_DB_PATH", help="Local SQLite file")  # noqa: E731

    # ------------------------------------------------------------------ prepare
    @app.command("prepare")
    def prepare_cmd(
        project_id: str = typer.Option(..., help="Project to prepare"),
        db_path: str = db_opt(),
        min_user: int = typer.Option(1, help="Drop users with fewer ratings than this"),
        min_item: int = typer.Option(1, help="Drop items with fewer ratings than this"),
        weights: Optional[str] = typer.Option(None, help="e.g. view=1,click=2,purchase=5,add_to_cart=3"),
        sample_out: Optional[str] = typer.Option(None, help="Write a 20-row sample CSV for manual checking"),
    ):
        """Show what the cached events look like as a ratings matrix."""
        try:
            with openrec_db(db_path) as conn:
                ratings, report = run_prepare(conn, project_id, weights=_parse_weights(weights),
                                              min_user=min_user, min_item=min_item)
        except HANDLED_ERRORS as exc:
            raise _fail(_describe(exc))
        _print_report(report)
        if sample_out:
            typer.echo(f"Sample written to {write_sample(ratings, sample_out)}")

    # -------------------------------------------------------------------- train
    def _do_train(project_id: str, db_path: str, cfg: TrainConfig) -> None:
        state: dict = {"bar": None}

        def close_bar():
            if state["bar"] is not None:
                state["bar"].close()
                state["bar"] = None

        def on_stage(name: str):
            close_bar()
            typer.secho(f"  - {name}...", err=True)

        def on_ranking_start(n_users: int):
            state["bar"] = tqdm(total=n_users, unit="user", desc="Ranking", colour="green",
                                dynamic_ncols=True, disable=None, file=sys.stderr, leave=False)

        def on_progress(n: int):
            if state["bar"] is not None:
                state["bar"].update(n)

        try:
            with openrec_db(db_path) as conn:
                result = train_project(conn, project_id, cfg, on_stage=on_stage,
                                       on_progress=on_progress, on_ranking_start=on_ranking_start)
        except HANDLED_ERRORS as exc:
            raise _fail(_describe(exc))
        finally:
            close_bar()

        _print_report(result["report"])
        _print_metrics(result["metrics"], cfg.top_n)
        stored = result["stored"]
        typer.secho(
            f"OK Recommendations for {stored['users']} users "
            f"({stored['to_push']} to push, {stored['already_synced']} unchanged)  run {result['run_id']}",
            fg="green",
        )
        if stored["to_push"]:
            typer.echo("Next: openrec push --project-id " + project_id)

    @app.command("train")
    def train_cmd(
        project_id: str = typer.Option(..., help="Project to train"),
        db_path: str = db_opt(),
        algo: str = typer.Option("svd", help=f"Model: {' | '.join(SUPPORTED_ALGOS)}"),
        top_n: int = typer.Option(10, min=1, help="Recommendations per user"),
        n_factors: int = typer.Option(50, min=1, help="SVD latent factors"),
        n_epochs: int = typer.Option(20, min=1, help="SVD epochs"),
        test_size: float = typer.Option(0.2, min=0.05, max=0.5, help="Held-out share for evaluation"),
        seed: int = typer.Option(42, help="Random seed (same seed, same result)"),
        min_user: int = typer.Option(1, help="Drop users with fewer ratings than this"),
        min_item: int = typer.Option(1, help="Drop items with fewer ratings than this"),
        weights: Optional[str] = typer.Option(None, help="e.g. view=1,click=2,purchase=5,add_to_cart=3"),
        relevance_threshold: float = typer.Option(
            3.5, help="A held-out rating at or above this counts as relevant for precision/recall"),
        skip_eval: bool = typer.Option(False, "--skip-eval", help="Skip the train/test evaluation"),
    ):
        """Prepare data, evaluate, train, and store top-N recommendations locally."""
        if algo not in SUPPORTED_ALGOS:
            raise _fail(f"--algo must be one of {SUPPORTED_ALGOS}")
        try:
            cfg = TrainConfig(algo=algo, top_n=top_n, n_factors=n_factors, n_epochs=n_epochs,
                              test_size=test_size, seed=seed, min_user=min_user, min_item=min_item,
                              weights=tuple(_parse_weights(weights).items()), skip_eval=skip_eval,
                              relevance_threshold=relevance_threshold)
        except ValueError as exc:
            raise _fail(_describe(exc))
        _do_train(project_id, db_path, cfg)

    # --------------------------------------------------------------------- push
    def _do_push(project_id: str, db_path: str, server_url: str, batch_size: int,
                 max_payload_kb: int = DEFAULT_MAX_PAYLOAD_BYTES // 1000) -> None:
        run_id = new_run_id()
        bar = None
        try:
            with openrec_db(db_path) as conn:
                ensure_tables(conn)
                total, unpushed = count_recommendations(conn, project_id)
                if total == 0:
                    raise NoDataError("No local recommendations. Run 'openrec train' first.")
                if unpushed == 0:
                    typer.secho(f"Nothing to push: all {total} recommendations are already on the server.",
                                fg="green")
                    return

                log_stage(conn, run_id, "push", "started", {"unpushed": unpushed})
                client = get_client(server_url)
                bar = tqdm(total=unpushed, unit="user", desc="Pushing", colour="green",
                           dynamic_ncols=True, disable=None, file=sys.stderr)
                try:
                    result = push_recommendations(conn, client, project_id, batch_size=batch_size,
                                                  max_payload_bytes=max_payload_kb * 1000,
                                                  on_batch=bar.update, on_notice=bar.write)
                except BaseException as exc:
                    log_stage(conn, run_id, "push", "failed", {"error": repr(exc)})
                    raise
                finally:
                    client.close()
                log_stage(conn, run_id, "push", "completed", result)
        except HANDLED_ERRORS as exc:
            raise _fail(f"{_describe(exc)}\nProgress is saved; run 'openrec push' again to resume.")
        finally:
            if bar is not None:
                bar.close()

        typer.secho(f"OK Pushed {result['pushed']} recommendations in {result['batches']} batches",
                    fg="green")

    @app.command("push")
    def push_cmd(
        project_id: str = typer.Option(..., help="Project to push"),
        db_path: str = db_opt(),
        server_url: str = typer.Option("http://127.0.0.1:4002", envvar="OPENREC_SERVER_URL"),
        batch_size: int = typer.Option(MAX_BATCH, min=1, max=MAX_BATCH, help="Max users per request"),
        max_payload_kb: int = typer.Option(DEFAULT_MAX_PAYLOAD_BYTES // 1000, min=1,
                                           help="Max request size in kB (servers often cap JSON bodies at 100 kB)"),
    ):
        """Push locally stored recommendations to the server (resumable)."""
        _do_push(project_id, db_path, server_url, batch_size, max_payload_kb)

    # ------------------------------------------------------------------- status
    @app.command("status")
    def status_cmd(
        project_id: str = typer.Option(..., help="Project to inspect"),
        db_path: str = db_opt(),
    ):
        """Show sync position, local data, recommendations and the last pipeline run."""
        with openrec_db(db_path) as conn:
            ensure_tables(conn)
            cursor = conn.execute("SELECT last_sync_timestamp FROM sync_state WHERE project_id = ?",
                                  (project_id,)).fetchone()
            n_events = conn.execute("SELECT COUNT(*) FROM interactions WHERE project_id = ?",
                                    (project_id,)).fetchone()[0]
            total, unpushed = count_recommendations(conn, project_id)
            last_run = describe_run(latest_run_events(conn))
        typer.echo(f"Sync cursor:      {cursor[0] if cursor else 'never synced'}")
        typer.echo(f"Cached events:    {n_events}")
        typer.echo(f"Recommendations:  {total} stored, {unpushed} waiting to be pushed")
        typer.echo(f"Last run:         {last_run}")

    # ---------------------------------------------------------------------- run
    if sync_fn is not None:
        @app.command("run")
        def run_cmd(
            project_id: str = typer.Option(..., help="Project to process"),
            server_url: str = typer.Option("http://127.0.0.1:4002", envvar="OPENREC_SERVER_URL"),
            db_path: str = db_opt(),
            limit: int = typer.Option(500, envvar="OPENREC_SYNC_LIMIT"),
            top_n: int = typer.Option(10, min=1),
            algo: str = typer.Option("svd"),
        ):
            """The whole pipeline: sync -> train -> push."""
            if algo not in SUPPORTED_ALGOS:
                raise _fail(f"--algo must be one of {SUPPORTED_ALGOS}")
            _HOOKS["sync"](project_id=project_id, server_url=server_url, db_path=db_path, limit=limit)
            _do_train(project_id, db_path, TrainConfig(algo=algo, top_n=top_n))
            _do_push(project_id, db_path, server_url, MAX_BATCH)
