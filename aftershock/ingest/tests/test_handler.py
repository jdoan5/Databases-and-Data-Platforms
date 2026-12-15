"""Stage 1 ingest: key layout, idempotent keys, what gets stored, and that every failure raises without a PUT."""

from __future__ import annotations

import base64
import hashlib
import json
import urllib.error
from types import SimpleNamespace

import pytest

import handler
from conftest import FIXTURE, FIXTURE_EVENTS, FIXTURE_GENERATED, FIXTURE_HEADERS, ClientError, FakeS3


def served(body: bytes, headers: dict | None = None):
    """A stand-in for fetch() that returns a fixed response."""
    return lambda: (body, dict(FIXTURE_HEADERS if headers is None else headers))


# --- key layout -----------------------------------------------------------------------------------------------


def test_key_is_partitioned_by_the_feeds_generated_time_in_utc():
    assert handler.object_key(FIXTURE_GENERATED) == (
        "raw/usgs/all_day/dt=2026-12-14/hour=22/1797286527000.geojson"
    )


@pytest.mark.parametrize(
    ("generated", "partition"),
    [
        (1798761599999, "dt=2026-12-31/hour=23"),  # the last millisecond of 2026
        (1798761600000, "dt=2027-01-01/hour=00"),  # the first of 2027, hour zero-padded
        (1772323200000, "dt=2026-03-01/hour=00"),  # not 2026-02-29
    ],
)
def test_key_partitions_at_utc_boundaries(generated, partition):
    assert handler.object_key(generated) == f"raw/usgs/all_day/{partition}/{generated}.geojson"


# --- what gets stored -------------------------------------------------------------------------------------------


def test_stores_the_exact_bytes_under_the_generated_key(feed_bytes, fake_s3):
    result = handler.run(fake_s3, "bucket-x", served(feed_bytes))

    (put,) = fake_s3.calls
    assert put["Bucket"] == "bucket-x"
    assert put["Key"] == handler.object_key(FIXTURE_GENERATED) == result["key"]
    assert put["Body"] is feed_bytes
    assert put["ContentType"] == "application/json; charset=utf-8"
    assert put["ChecksumSHA256"] == base64.b64encode(hashlib.sha256(feed_bytes).digest()).decode()
    assert put["IfNoneMatch"] == "*"  # write-once; the role's policy refuses a PUT without it
    assert result == {
        "key": put["Key"],
        "generated": FIXTURE_GENERATED,
        "event_count": FIXTURE_EVENTS,
        "bytes": len(feed_bytes),
        "new": True,
    }


def test_object_metadata(feed_bytes, fake_s3):
    handler.run(fake_s3, "bucket-x", served(feed_bytes))

    metadata = fake_s3.calls[0]["Metadata"]
    assert metadata["event-count"] == "12"
    assert metadata["feed-generated"] == str(FIXTURE_GENERATED)
    assert metadata["http-last-modified"] == "Mon, 14 Dec 2026 22:15:27 GMT"
    assert metadata["fetched-at"].endswith("Z") and metadata["fetched-at"][:4] >= "2026"
    assert "http-etag" not in metadata  # the feed sends no ETag, so none is invented
    assert all(isinstance(v, str) and v.isascii() for v in metadata.values())  # S3 user metadata is ASCII


def test_etag_is_kept_when_the_feed_sends_one(feed_bytes, fake_s3):
    handler.run(fake_s3, "bucket-x", served(feed_bytes, {**FIXTURE_HEADERS, "etag": '"abc123"'}))
    assert fake_s3.calls[0]["Metadata"]["http-etag"] == '"abc123"'


def test_a_rerun_on_the_same_feed_version_finds_it_landed_and_leaves_it(feed_bytes, fake_s3):
    first = handler.run(fake_s3, "bucket-x", served(feed_bytes))
    stored = fake_s3.objects[first["key"]]
    second = handler.run(fake_s3, "bucket-x", served(feed_bytes))

    assert first["key"] == second["key"]
    assert (first["new"], second["new"]) == (True, False)
    assert len(fake_s3.calls) == 2
    assert list(fake_s3.objects) == [first["key"]]
    assert fake_s3.objects[first["key"]] is stored  # the first write is kept, not replaced


@pytest.mark.parametrize(
    "error",
    [ClientError("AccessDenied", 403), ClientError("ConditionalRequestConflict", 409), RuntimeError("boom")],
    ids=["access denied", "409 conflict", "not a client error"],
)
def test_only_a_412_counts_as_already_landed(feed_bytes, error):
    s3 = FakeS3(error=error)
    with pytest.raises(type(error)):
        handler.run(s3, "bucket-x", served(feed_bytes))


def test_a_new_feed_version_gets_a_new_key(feed_bytes, fake_s3):
    newer = feed_bytes.replace(b'"generated":1797286527000', b'"generated":1797287427000', 1)
    assert newer != feed_bytes

    handler.run(fake_s3, "bucket-x", served(feed_bytes))
    handler.run(fake_s3, "bucket-x", served(newer))

    assert sorted(fake_s3.objects) == [
        "raw/usgs/all_day/dt=2026-12-14/hour=22/1797286527000.geojson",
        "raw/usgs/all_day/dt=2026-12-14/hour=22/1797287427000.geojson",
    ]


def test_an_empty_hour_is_still_landed(fake_s3):
    body = b'{"type":"FeatureCollection","metadata":{"generated":1797286527000,"count":0},"features":[]}'
    result = handler.run(fake_s3, "bucket-x", served(body))
    assert result["event_count"] == 0
    assert fake_s3.calls[0]["Metadata"]["event-count"] == "0"


# --- every failure raises, and nothing is written ----------------------------------------------------------------


def _without(doc: dict, *path: str) -> bytes:
    target = doc
    for part in path[:-1]:
        target = target[part]
    del target[path[-1]]
    return json.dumps(doc).encode()


def _with(doc: dict, path: tuple[str, ...], value) -> bytes:
    target = doc
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    return json.dumps(doc).encode()


def bad_bodies(feed: bytes) -> dict[str, bytes]:
    def doc():  # a fresh copy per case
        return json.loads(feed)

    return {
        "empty": b"",
        "truncated": feed[: len(feed) // 2],
        "html error page": b"<html><body>503 Service Unavailable</body></html>",
        "not utf-8": b'{"type":"FeatureCollection","x":"\xff\xfe"}',
        "a JSON array": b"[]",
        "a single Feature": _with(doc(), ("type",), "Feature"),
        "no type": _without(doc(), "type"),
        "no metadata": _without(doc(), "metadata"),
        "metadata not an object": _with(doc(), ("metadata",), [1797286527000]),
        "no generated": _without(doc(), "metadata", "generated"),
        "generated is a string": _with(doc(), ("metadata", "generated"), "1797286527000"),
        "generated is a float": _with(doc(), ("metadata", "generated"), 1797286527000.0),
        "generated is a bool": _with(doc(), ("metadata", "generated"), True),
        "generated in seconds": _with(doc(), ("metadata", "generated"), 1797286527),
        "generated in microseconds": _with(doc(), ("metadata", "generated"), 1797286527000000),
        "no features": _without(doc(), "features"),
        "features is null": _with(doc(), ("features",), None),
        "features is an object": _with(doc(), ("features",), {}),
    }


BAD_BODIES = bad_bodies(FIXTURE.read_bytes())


@pytest.mark.parametrize("body", BAD_BODIES.values(), ids=BAD_BODIES.keys())
def test_a_bad_body_raises_and_writes_nothing(body, fake_s3):
    with pytest.raises(handler.FeedError):
        handler.run(fake_s3, "bucket-x", served(body))
    assert fake_s3.calls == []


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.HTTPError(handler.FEED_URL, 503, "Service Unavailable", {}, None),
        urllib.error.URLError("Name or service not known"),
        TimeoutError("timed out"),
        handler.FeedError("HTTP 204"),
    ],
    ids=["http 503", "dns failure", "timeout", "non-200 status"],
)
def test_a_failed_fetch_raises_and_writes_nothing(error, fake_s3):
    def failing():
        raise error

    with pytest.raises(type(error)):
        handler.run(fake_s3, "bucket-x", failing)
    assert fake_s3.calls == []


def test_an_s3_error_propagates(feed_bytes):
    s3 = FakeS3(error=RuntimeError("AccessDenied"))
    with pytest.raises(RuntimeError, match="AccessDenied"):
        handler.run(s3, "bucket-x", served(feed_bytes))
    assert s3.objects == {}


# --- fetch() against a real socket on 127.0.0.1 ------------------------------------------------------------------


def test_fetch_returns_the_bytes_and_lower_cased_headers(http_server, feed_bytes):
    base, routes, seen = http_server
    routes["/feed"] = (200, {"Content-Type": "application/json", "Last-Modified": "Mon, 14 Dec 2026"}, feed_bytes, 0)

    body, headers = handler.fetch(f"{base}/feed", timeout=5)

    assert body == feed_bytes
    assert headers["content-type"] == "application/json"
    assert headers["last-modified"] == "Mon, 14 Dec 2026"
    assert seen[0]["user-agent"].startswith("aftershock-ingest/")


@pytest.mark.parametrize("status", [404, 500, 503])
def test_fetch_raises_on_http_errors(http_server, status):
    base, routes, _ = http_server
    routes["/feed"] = (status, {}, b"nope", 0)
    with pytest.raises(urllib.error.HTTPError):
        handler.fetch(f"{base}/feed", timeout=5)


def test_fetch_raises_on_a_2xx_that_is_not_200(http_server):
    base, routes, _ = http_server
    routes["/feed"] = (203, {}, b"{}", 0)
    with pytest.raises(handler.FeedError, match="HTTP 203"):
        handler.fetch(f"{base}/feed", timeout=5)


def test_fetch_times_out(http_server):
    base, routes, _ = http_server
    routes["/feed"] = (200, {}, b"{}", 1.0)
    with pytest.raises(OSError):  # TimeoutError, or URLError wrapping it
        handler.fetch(f"{base}/feed", timeout=0.2)


def test_fetch_refuses_an_oversized_body(http_server, monkeypatch):
    base, routes, _ = http_server
    monkeypatch.setattr(handler, "MAX_BYTES", 100)
    routes["/feed"] = (200, {}, b" " * 101, 0)
    with pytest.raises(handler.FeedError, match="larger than 100"):
        handler.fetch(f"{base}/feed", timeout=5)


# --- the Lambda entry point: one JSON log line per run -----------------------------------------------------------


@pytest.fixture
def lambda_env(monkeypatch, fake_s3, feed_bytes):
    monkeypatch.setenv("BUCKET_NAME", "bucket-x")
    monkeypatch.setattr(handler, "_s3_client", lambda: fake_s3)
    monkeypatch.setattr(handler, "fetch", served(feed_bytes))
    return fake_s3


def _log_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_handler_logs_one_ok_line(lambda_env, capsys):
    event = {"trigger": "schedule", "scheduled_time": "2026-12-14T22:15:00Z"}
    result = handler.lambda_handler(event, SimpleNamespace(aws_request_id="req-1"))

    (line,) = _log_lines(capsys)
    assert line["status"] == "ok"
    assert line["key"] == result["key"] == handler.object_key(FIXTURE_GENERATED)
    assert line["event_count"] == FIXTURE_EVENTS
    assert line["bytes"] == result["bytes"]
    assert line["new"] is True
    assert isinstance(line["ms"], int)
    assert (line["trigger"], line["scheduled_time"], line["request_id"]) == (
        "schedule",
        "2026-12-14T22:15:00Z",
        "req-1",
    )


def test_handler_logs_ok_with_new_false_when_the_version_had_landed(lambda_env, capsys):
    handler.lambda_handler({"trigger": "manual"}, None)
    handler.lambda_handler({"trigger": "manual"}, None)

    first, second = _log_lines(capsys)
    assert (first["status"], first["new"]) == ("ok", True)
    assert (second["status"], second["new"]) == ("ok", False)
    assert first["key"] == second["key"]
    assert len(lambda_env.objects) == 1


def test_handler_logs_one_error_line_and_reraises(lambda_env, monkeypatch, capsys):
    monkeypatch.setattr(handler, "fetch", served(b"<html>"))
    with pytest.raises(handler.FeedError):
        handler.lambda_handler({}, None)

    (line,) = _log_lines(capsys)
    assert line["status"] == "error"
    assert line["error"] == "FeedError"
    assert "not JSON" in line["message"]
    assert lambda_env.calls == []


def test_handler_without_a_bucket_fails_before_fetching(monkeypatch, capsys):
    monkeypatch.delenv("BUCKET_NAME", raising=False)
    monkeypatch.setattr(handler, "_s3_client", lambda: pytest.fail("no client without a bucket"))
    monkeypatch.setattr(handler, "fetch", lambda: pytest.fail("no fetch without a bucket"))
    with pytest.raises(KeyError):
        handler.lambda_handler(None, None)
    (line,) = _log_lines(capsys)
    assert line["status"] == "error" and line["error"] == "KeyError"
