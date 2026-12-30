import json

import httpx
import pytest
from typer.testing import CliRunner

from conftest import PROJECT, insert_events, taste_group_events
from openrec_cli_package.cli import app

runner = CliRunner()


@pytest.fixture
def seeded(db_path, conn):
    insert_events(conn, taste_group_events()[0])
    return str(db_path)


def run(*args):
    return runner.invoke(app, list(args))


def test_prepare_prints_report_and_writes_sample(seeded, tmp_path):
    sample = tmp_path / "sample.csv"
    result = run("prepare", "--project-id", PROJECT, "--db-path", seeded, "--sample-out", str(sample))
    assert result.exit_code == 0, result.output
    assert "user-item pairs" in result.output and sample.exists()


def test_train_then_status_then_push_then_nothing_left(seeded, monkeypatch):
    result = run("train", "--project-id", PROJECT, "--db-path", seeded, "--n-factors", "3", "--n-epochs", "60")
    assert result.exit_code == 0, result.output
    assert "Recommendations for 20 users" in result.output

    status = run("status", "--project-id", PROJECT, "--db-path", seeded)
    assert "20 stored, 20 waiting" in status.output and "completed stage 'store'" in status.output

    received = []
    def handler(request):
        body = json.loads(request.content)
        received.append(len(body["recommendations"]))
        return httpx.Response(200, json={"data": {"upserted": len(body["recommendations"])}})
    monkeypatch.setattr("openrec_cli_package.ml_commands.get_client",
                        lambda url: httpx.Client(transport=httpx.MockTransport(handler), base_url=url))

    pushed = run("push", "--project-id", PROJECT, "--db-path", seeded, "--batch-size", "8")
    assert pushed.exit_code == 0, pushed.output
    assert received == [8, 8, 4] and "Pushed 20 recommendations in 3 batches" in pushed.output

    again = run("push", "--project-id", PROJECT, "--db-path", seeded)
    assert "Nothing to push" in again.output and received == [8, 8, 4]


def test_train_without_data_fails_cleanly(db_path):
    result = run("train", "--project-id", "nope", "--db-path", str(db_path))
    assert result.exit_code == 1 and "No interactions found" in result.output


def test_push_before_training_explains_what_to_do(db_path):
    result = run("push", "--project-id", PROJECT, "--db-path", str(db_path))
    assert result.exit_code == 1 and "openrec train" in result.output


def test_bad_algo_and_bad_weights_are_rejected(seeded):
    assert run("train", "--project-id", PROJECT, "--db-path", seeded, "--algo", "magic").exit_code == 1
    for bad in ("view=abc", "view", "=3", "click=-1"):
        result = run("prepare", "--project-id", PROJECT, "--db-path", seeded, "--weights", bad)
        assert result.exit_code == 1 and "weight" in result.output.lower(), bad


def test_run_command_chains_sync_train_push(seeded, monkeypatch):
    from openrec_cli_package import ml_commands

    sync_calls = []
    monkeypatch.setitem(ml_commands._HOOKS, "sync", lambda **kwargs: sync_calls.append(kwargs))
    monkeypatch.setattr(
        "openrec_cli_package.ml_commands.get_client",
        lambda url: httpx.Client(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"data": {"upserted": len(json.loads(r.content)["recommendations"])}})),
            base_url=url))

    result = run("run", "--project-id", PROJECT, "--db-path", seeded)
    assert result.exit_code == 0, result.output
    assert sync_calls and sync_calls[0]["project_id"] == PROJECT        # sync ran first
    assert "Pushed 20 recommendations" in result.output                 # then train and push


def test_custom_event_types_work_through_the_cli(db_path, conn):
    insert_events(conn, [("u1", "i1", "add_to_cart", 1.0, "2026-03-01T00:00:00.000Z"),
                         ("u1", "i2", "VIEW", 1.0, "2026-03-01T00:00:01.000Z"),
                         ("u2", "i1", "Add_To_Cart", 1.0, "2026-03-01T00:00:02.000Z")], project=PROJECT)
    refused = run("prepare", "--project-id", PROJECT, "--db-path", str(db_path))
    assert "add_to_cart" in refused.output                       # dropped, and the report names the type
    accepted = run("prepare", "--project-id", PROJECT, "--db-path", str(db_path), "--weights", "add_to_cart=3")
    assert accepted.exit_code == 0 and "3 user-item pairs" in accepted.output


def test_prepare_error_explains_why_everything_was_dropped(db_path, conn):
    insert_events(conn, [("u1", "i1", "like", 1.0, "2026-03-01T00:00:00.000Z")], project=PROJECT)
    result = run("prepare", "--project-id", PROJECT, "--db-path", str(db_path))
    assert result.exit_code == 1
    assert "Unknown event types: like" in result.output and "--weights like=3" in result.output


def trained(seeded):
    result = run("train", "--project-id", PROJECT, "--db-path", seeded, "--n-factors", "3", "--n-epochs", "60")
    assert result.exit_code == 0, result.output


def test_push_failure_shows_what_the_server_said(seeded, monkeypatch):
    trained(seeded)
    handler = lambda r: httpx.Response(400, json={"message": ["recommendations.0.projectId must be a UUID"]})  # noqa: E731
    monkeypatch.setattr("openrec_cli_package.ml_commands.get_client",
                        lambda url: httpx.Client(transport=httpx.MockTransport(handler), base_url=url))
    result = run("push", "--project-id", PROJECT, "--db-path", seeded)
    assert result.exit_code == 1
    assert "400" in result.output and "must be a UUID" in result.output and "Progress is saved" in result.output


def test_push_recovers_from_a_413_and_accepts_a_payload_cap(seeded, monkeypatch):
    trained(seeded)
    sizes = []
    def handler(request):
        sizes.append(len(request.content))
        if len(request.content) > 3_000:
            return httpx.Response(413)
        return httpx.Response(200, json={"data": {"upserted": len(json.loads(request.content)["recommendations"])}})
    monkeypatch.setattr("openrec_cli_package.ml_commands.get_client",
                        lambda url: httpx.Client(transport=httpx.MockTransport(handler), base_url=url))
    result = run("push", "--project-id", PROJECT, "--db-path", seeded, "--max-payload-kb", "1000")
    assert result.exit_code == 0, result.output
    assert "Pushed 20 recommendations" in result.output
    assert max(s for s in sizes[-3:]) <= 3_000                      # settled on sizes the server accepts
