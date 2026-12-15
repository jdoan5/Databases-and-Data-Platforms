"""Aftershock Stage 1: land the USGS "all earthquakes, past hour" feed in S3, byte for byte.

Runs in AWS Lambda every 15 minutes, invoked by EventBridge Scheduler. Standard library plus the boto3 that
the Lambda Python runtime ships, so the deployment package is this one file.

    GET https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_day.geojson
    PUT s3://$BUCKET_NAME/raw/usgs/all_day/dt=YYYY-MM-DD/hour=HH/<metadata.generated>.geojson

The key comes from the feed's own `metadata.generated` (epoch milliseconds, UTC), not from the clock, and the
PUT is write-once (If-None-Match: *, which the function's IAM role requires), so a retried run that gets the
same version of the feed finds it already landed instead of adding a copy, and no run can replace an object.
Anything unexpected (an HTTP error, a timeout, a body that is not a GeoJSON FeatureCollection, an S3 error)
raises. Nothing is written before the body has been checked, and a PUT is all or nothing, so a failed run
leaves no partial object; the invocation fails, and Lambda retries it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

FEED_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_day.geojson"
USER_AGENT = "aftershock-ingest/1.0 (USGS all_day feed archiver)"
KEY_PREFIX = "raw/usgs/all_day"
# Per socket operation (connect, each read), as urllib applies it, not for the whole request.
TIMEOUT_S = 10.0
# The feed is a few KB (5-9 KB in samples, 7-12 events an hour). A body this large is not the feed, and reading
# it would only risk the 128 MB.
MAX_BYTES = 5 * 1024 * 1024
# metadata.generated must look like epoch milliseconds (2000-01-01 to 2100-01-01): a switch to seconds or
# microseconds fails loudly instead of landing files under 1970 or the year 58000.
GENERATED_MIN_MS = 946_684_800_000
GENERATED_MAX_MS = 4_102_444_800_000


class FeedError(Exception):
    """The response is not a version of the feed that should be stored."""


def fetch(url: str = FEED_URL, timeout: float = TIMEOUT_S, urlopen=urllib.request.urlopen):
    """GET the feed. Returns (the body exactly as received, the response headers with lower-case names).

    urllib raises HTTPError for 4xx/5xx and TimeoutError/URLError for network trouble; those propagate.
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise FeedError(f"HTTP {response.status} from {url}")
        body = response.read(MAX_BYTES + 1)
        headers = {name.lower(): value for name, value in response.headers.items()}
    if len(body) > MAX_BYTES:
        raise FeedError(f"body is larger than {MAX_BYTES} bytes")
    return body, headers


def parse(body: bytes) -> tuple[int, int]:
    """Check the body is a feed version worth keeping. Returns (metadata.generated, number of features)."""
    try:
        doc = json.loads(body)
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
        raise FeedError(f"body is not JSON: {exc}") from None
    if not isinstance(doc, dict) or doc.get("type") != "FeatureCollection":
        raise FeedError("body is not a GeoJSON FeatureCollection")
    metadata = doc.get("metadata")
    generated = metadata.get("generated") if isinstance(metadata, dict) else None
    if type(generated) is not int or not GENERATED_MIN_MS <= generated < GENERATED_MAX_MS:
        raise FeedError(f"metadata.generated is not epoch milliseconds: {generated!r}")
    features = doc.get("features")
    if not isinstance(features, list):
        raise FeedError("features is not a list")
    return generated, len(features)


def object_key(generated_ms: int) -> str:
    """raw/usgs/all_day/dt=YYYY-MM-DD/hour=HH/<generated_ms>.geojson, date and hour in UTC."""
    at = datetime.fromtimestamp(generated_ms // 1000, tz=timezone.utc)
    return f"{KEY_PREFIX}/dt={at:%Y-%m-%d}/hour={at:%H}/{generated_ms}.geojson"


def _already_landed(exc: Exception) -> bool:
    """S3's 412 to a PUT with If-None-Match: * when the key exists (a botocore ClientError; no botocore import)."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    return (
        response.get("Error", {}).get("Code") == "PreconditionFailed"
        or response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 412
    )


def run(s3, bucket: str, get=fetch) -> dict:
    """Fetch, check, store. Returns what was written; raises, having written nothing, on any problem.

    `new` is False when this feed version had already landed (a retry, or two runs in the same feed minute):
    the object is left as it was, which is not a failure.
    """
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    body, headers = get()
    generated, event_count = parse(body)
    key = object_key(generated)

    metadata = {"fetched-at": fetched_at, "event-count": str(event_count), "feed-generated": str(generated)}
    if "etag" in headers:
        metadata["http-etag"] = headers["etag"]
    if "last-modified" in headers:
        metadata["http-last-modified"] = headers["last-modified"]

    try:
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType=headers.get("content-type", "application/json"),
            # S3 recomputes this and rejects the PUT if the bytes it received differ; it is kept with the object.
            ChecksumSHA256=base64.b64encode(hashlib.sha256(body).digest()).decode("ascii"),
            Metadata=metadata,
            # Write-once: S3 answers 412 if the key exists. The role's policy refuses a PUT without this header.
            IfNoneMatch="*",
        )
        new = True
    except Exception as exc:
        # Anything else, including a 409 from two writes of the same key racing, raises; Lambda's retry then
        # finds the object landed.
        if not _already_landed(exc):
            raise
        new = False
    return {"key": key, "generated": generated, "event_count": event_count, "bytes": len(body), "new": new}


_s3 = None


def _s3_client():
    """One client per execution environment. boto3 comes with the Lambda runtime; the tests never import it."""
    global _s3
    if _s3 is None:
        import boto3
        from botocore.config import Config

        # At most 2 attempts of 5 s connect + 5 s read plus a retry backoff of a second or two, so under 25 s:
        # inside the function's 30 s with room for a normal fetch (botocore's defaults are 60 s reads and 3
        # attempts). A fetch slow enough to use up the rest hits the Lambda timeout; nothing is written then either.
        config = Config(connect_timeout=5, read_timeout=5, retries={"mode": "standard", "max_attempts": 2})
        _s3 = boto3.client("s3", config=config)
    return _s3


def _log(record: dict) -> None:
    print(json.dumps(record, separators=(",", ":")), flush=True)


def lambda_handler(event, context):
    started = time.monotonic()
    event = event if isinstance(event, dict) else {}
    record = {
        "status": None,
        "trigger": event.get("trigger"),
        "scheduled_time": event.get("scheduled_time"),
        "request_id": getattr(context, "aws_request_id", None),
    }
    try:
        bucket = os.environ["BUCKET_NAME"]
        result = run(_s3_client(), bucket, fetch)
    except Exception as exc:
        record.update(status="error", error=type(exc).__name__, message=str(exc)[:500])
        record["ms"] = round((time.monotonic() - started) * 1000)
        _log(record)
        raise
    record.update(status="ok", **result)
    record["ms"] = round((time.monotonic() - started) * 1000)
    _log(record)
    return result
