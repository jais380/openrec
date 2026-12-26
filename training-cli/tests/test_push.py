import json

import httpx
import pytest

from conftest import PROJECT
from openrec_cli_package.push import MAX_BATCH, PushError, push_recommendations
from openrec_cli_package.store import count_recommendations, replace_recommendations

NO_SLEEP = lambda s: None  # noqa: E731


def it(item_id, score=0.9):
    return {"itemId": item_id, "score": score}


@pytest.fixture
def five_users(conn):
    replace_recommendations(conn, PROJECT, "r1", {f"u{i}": [it(f"i{i}"), it(f"j{i}", 0.5)] for i in range(5)})


def make_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test")


def users_in(body):
    return [r["userId"] for r in body["recommendations"]]


def recording_handler(requests, *, fail_after=None, upserted=None):
    """Echo back how many recommendations were received; optionally start failing after N calls."""
    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if fail_after is not None and len(requests) > fail_after:
            return httpx.Response(503)
        n = len(body["recommendations"]) if upserted is None else upserted
        return httpx.Response(200, json={"data": {"upserted": n}})
    return handler


def test_payload_matches_the_server_dto(conn, five_users):
    requests = []
    push_recommendations(conn, make_client(recording_handler(requests)), PROJECT, batch_size=2, sleep=NO_SLEEP)
    assert set(requests[0]) == {"recommendations"}
    assert requests[0]["recommendations"][0] == {
        "projectId": PROJECT, "userId": "u0",
        "recommendedItemIds": [{"itemId": "i0", "score": 0.9}, {"itemId": "j0", "score": 0.5}],
    }


def test_pushes_in_batches_and_marks_everything_pushed(conn, five_users):
    requests = []
    result = push_recommendations(conn, make_client(recording_handler(requests)), PROJECT,
                                  batch_size=2, sleep=NO_SLEEP)
    assert result == {"pushed": 5, "batches": 3}
    assert [len(r["recommendations"]) for r in requests] == [2, 2, 1]
    assert count_recommendations(conn, PROJECT) == (5, 0)


def test_second_push_sends_nothing(conn, five_users):
    push_recommendations(conn, make_client(recording_handler([])), PROJECT, sleep=NO_SLEEP)
    requests = []
    result = push_recommendations(conn, make_client(recording_handler(requests)), PROJECT, sleep=NO_SLEEP)
    assert result == {"pushed": 0, "batches": 0} and requests == []


def test_interrupted_push_resumes_with_only_the_remaining_users(conn, five_users):
    first = []
    with pytest.raises(httpx.HTTPStatusError):
        push_recommendations(conn, make_client(recording_handler(first, fail_after=1)), PROJECT,
                             batch_size=2, sleep=NO_SLEEP)
    assert count_recommendations(conn, PROJECT) == (5, 3)      # first batch of 2 survived the failure

    resumed = []
    result = push_recommendations(conn, make_client(recording_handler(resumed)), PROJECT,
                                  batch_size=2, sleep=NO_SLEEP)
    assert result["pushed"] == 3
    assert [u for body in resumed for u in users_in(body)] == ["u2", "u3", "u4"]
    assert count_recommendations(conn, PROJECT) == (5, 0)


def test_transient_failure_is_retried_inside_a_batch(conn, five_users):
    calls = []
    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": {"upserted": 5}})
    result = push_recommendations(conn, make_client(handler), PROJECT, sleep=NO_SLEEP)
    assert result["pushed"] == 5 and len(calls) == 2


def test_server_count_mismatch_aborts_and_keeps_rows_unpushed(conn, five_users):
    with pytest.raises(PushError):
        push_recommendations(conn, make_client(recording_handler([], upserted=1)), PROJECT,
                             batch_size=2, sleep=NO_SLEEP)
    assert count_recommendations(conn, PROJECT) == (5, 5)


def test_server_that_echoes_saved_rows_instead_of_a_count_is_accepted(conn, five_users):
    handler = lambda request: httpx.Response(201, json={"message": "ok", "data": [{"id": "x"}]})  # noqa: E731
    assert push_recommendations(conn, make_client(handler), PROJECT, sleep=NO_SLEEP)["pushed"] == 5


def test_client_error_is_not_retried(conn, five_users):
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(422)
    with pytest.raises(httpx.HTTPStatusError):
        push_recommendations(conn, make_client(handler), PROJECT, sleep=NO_SLEEP)
    assert len(calls) == 1 and count_recommendations(conn, PROJECT) == (5, 5)


def test_default_sleep_is_left_to_request_with_retry(conn, five_users, monkeypatch):
    seen = {}
    def fake(client, method, url, **kwargs):
        seen.update(kwargs)
        return httpx.Response(200, json={"data": {"upserted": 5}})
    monkeypatch.setattr("openrec_cli_package.push.request_with_retry", fake)
    push_recommendations(conn, make_client(lambda r: None), PROJECT)
    assert "sleep" not in seen and "json" in seen


@pytest.mark.parametrize("size", [0, MAX_BATCH + 1])
def test_batch_size_is_validated(conn, size):
    with pytest.raises(ValueError):
        push_recommendations(conn, make_client(recording_handler([])), PROJECT, batch_size=size)
