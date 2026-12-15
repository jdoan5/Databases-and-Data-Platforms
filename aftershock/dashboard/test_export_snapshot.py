"""The export's checks, against the snapshot saved beside the page. No AWS."""

import copy
import json
from pathlib import Path

import pytest

from export_snapshot import SCHEMA, convert, problems

SAVED = json.loads((Path(__file__).parent / "data" / "snapshot.json").read_text(encoding="utf-8"))

# the saved one may predate the first quakes to be watched for a day, so give it a review curve
SAMPLE = {**SAVED, "review": [{"hours": h, "listed": 90 + h, "reviewed": 3 * h} for h in range(1, 25)]}


def test_the_saved_snapshot_is_fit_to_publish():
    assert SAVED["schema"] == SCHEMA
    assert problems(SAVED) == []


def test_the_page_reads_the_schema_the_export_writes():
    page = (Path(__file__).parent / "assets" / "dashboard.js").read_text(encoding="utf-8")
    assert f"const SCHEMA = {SCHEMA};" in page


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda s: s["totals"].update(quakes=0), "no data"),
        (lambda s: s["totals"].update(withdrawn=s["totals"]["quakes"] + 1), "bigger than the whole"),
        (lambda s: s["review"].pop(0), "ages missing"),
        (lambda s: s["review"][0].update(reviewed=s["review"][0]["listed"] + 1), "more reviewed than listed"),
        (lambda s: s["review"][9].update(reviewed=0), "loses quakes at 10 h"),
        (lambda s: s["magnitude"]["bins"].pop(), "add up"),
        (lambda s: s["magnitude"].update(within_0_3=0), "small changes"),
        (lambda s: s["magnitude"]["bins"][0].update(change=-1.1), "outside"),
        (lambda s: s["networks"].append({"network": "xx", "quakes": 1, "reviewed": 2, "reviewed_when_listed": 0}), "xx"),
        (lambda s: s["example"].pop(), "no history"),
        (lambda s: s["example"][0].update(place="s3://somewhere"), "private"),
        (lambda s: s["example"][0].update(place="arn 123456789012"), "private"),
        (lambda s: s["example"][0].update(place="x" * 100_000), "too big"),
    ],
)
def test_a_bad_snapshot_is_refused(change, message):
    snapshot = copy.deepcopy(SAMPLE)
    assert problems(snapshot) == []
    change(snapshot)
    assert any(message in p for p in problems(snapshot))


@pytest.mark.parametrize(
    ("value", "kind", "expected"),
    [
        (None, "bigint", None),
        ("439", "bigint", 439),
        ("-0.92", "decimal", -0.92),
        ("true", "boolean", True),
        ("2026-12-15 01:06:21.000000", "timestamp", "2026-12-15T01:06:21Z"),
        ("7 km W of Pāhala, Hawaii", "varchar", "7 km W of Pāhala, Hawaii"),
    ],
)
def test_athena_text_becomes_json_types(value, kind, expected):
    assert convert(value, kind) == expected
