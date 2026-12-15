"""Shared test doubles: a recorded feed, a fake S3 client and a throwaway HTTP server on 127.0.0.1.

fixtures/all_hour.geojson is a real response of the USGS all_hour feed, recorded 2026-12-14 22:15:27 UTC and
kept byte for byte (12 events, 8,891 bytes). The function reads the all_day feed, which has the same format
(same header, metadata and feature layout, only more features); the small past-hour recording keeps the fixture
light. USGS data is in the public domain.
"""

from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FIXTURE = Path(__file__).parent / "fixtures" / "all_hour.geojson"
FIXTURE_GENERATED = 1797286527000
FIXTURE_EVENTS = 12
# The headers the feed's CDN sent with the recording, minus the per-request ones. It sent no ETag.
FIXTURE_HEADERS = {
    "content-type": "application/json; charset=utf-8",
    "last-modified": "Mon, 14 Dec 2026 22:15:27 GMT",
    "cache-control": "public, max-age=60",
}


@pytest.fixture
def feed_bytes() -> bytes:
    return FIXTURE.read_bytes()


class ClientError(Exception):
    """Shaped like botocore's ClientError: the parsed error is in .response."""

    def __init__(self, code: str, status: int):
        super().__init__(f"An error occurred ({code}) when calling the PutObject operation")
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


class FakeS3:
    """Records put_object calls and keeps one body per key. Like S3, a PUT with IfNoneMatch="*" on a key that
    exists fails with 412 PreconditionFailed and leaves the object alone; a PUT without it overwrites."""

    def __init__(self, error: Exception | None = None):
        self.error = error
        self.calls: list[dict] = []
        self.objects: dict[str, dict] = {}

    def put_object(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        if kwargs.get("IfNoneMatch") == "*" and kwargs["Key"] in self.objects:
            raise ClientError("PreconditionFailed", 412)
        self.objects[kwargs["Key"]] = kwargs
        return {"ETag": '"fake"'}


@pytest.fixture
def fake_s3() -> FakeS3:
    return FakeS3()


@pytest.fixture
def http_server():
    """Serves routes[path] = (status, headers, body, delay_s); records each request's headers."""
    routes: dict[str, tuple[int, dict, bytes, float]] = {}
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append({k.lower(): v for k, v in self.headers.items()})
            status, headers, body, delay = routes[self.path]
            if delay:
                time.sleep(delay)
            try:
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the client gave up (the timeout test)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", routes, seen
    finally:
        server.shutdown()
        server.server_close()
