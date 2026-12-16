"""Write the dashboard's data: a few small queries over the dbt tables, checked, as one JSON file.

    python export_snapshot.py data/snapshot.json

Needs AWS credentials that can query the aftershock workgroup. The daily workflow runs this after a build that passed.

The review curve and the network table follow one group: quakes watched for their whole 24 hours in the feed. Ones that
happened before collection began can't be compared: a quake that is slow to be listed would be in the data and a prompt
one, already aged out, would not. Nor can ones that aren't a day old yet: if each age counted whichever quakes had
reached it, the curve would move as the group changed, with nothing reviewed.
"""

import json
import re
import sys
import time
from datetime import datetime, timezone

SCHEMA = 1  # the page ignores data with another number, so bump it when a field changes meaning
REGION, WORKGROUP, DATABASE = "us-east-1", "aftershock", "aftershock"

# Earthquakes watched from the moment they happened until they were a day old. The feed also lists quarry blasts and
# explosions. One first listed right after a gap in collection is left out, since its first report may have been missed.
WATCHED = """
    span as (
        select min(snapshot_at) as started_at, max(snapshot_at) as as_of from stg_quake_snapshots
    ),
    watched as (
        select q.*
        from quakes q
        cross join span
        where q.event_type = 'earthquake' and q.seen_from_first_report
          and q.origin_at >= span.started_at and q.origin_at + interval '24' hour <= span.as_of
    )
"""

QUERIES = {
    "totals": """
        with snapshots as (
            select snapshot_at, lag(snapshot_at) over (order by snapshot_at) as previous_at
            from (select distinct snapshot_at from stg_quake_snapshots)
        )
        select
            min(snapshot_at)                                                    as started_at,
            max(snapshot_at)                                                    as as_of,
            count(*)                                                            as snapshots,
            max(date_diff('minute', previous_at, snapshot_at))                  as longest_gap_minutes,
            (select count(*) from quakes)                                       as quakes,
            (select sum(revisions) from quakes)                                 as changes,
            (select count_if(revisions > 0) from quakes)                        as changed_quakes,
            (select count_if(feed_state = 'withdrawn') from quakes)             as withdrawn
        from snapshots
    """,
    # At each age, how many of the watched quakes had been listed, and how many reviewed?
    "review": f"""
        with {WATCHED},
        reviews as (
            select quake_id, min(first_seen_at) as reviewed_at
            from quake_revisions
            where review_status = 'reviewed'
            group by quake_id
        )
        select
            hours,
            count_if(w.first_seen_at <= w.origin_at + hours * interval '1' hour) as listed,
            count_if(r.reviewed_at <= w.origin_at + hours * interval '1' hour)   as reviewed
        from watched w
        left join reviews r on r.quake_id = w.quake_id
        cross join unnest(sequence(1, 24)) as t (hours)
        group by hours
        order by hours
    """,
    # Every magnitude change on the same scale, rounded to 0.1. Changes of 1.0 or more go in the end bins.
    "magnitude_changes": """
        select
            greatest(least(round(magnitude_change, 1), decimal '1.0'), decimal '-1.0') as change,
            count(*)                                                            as changes
        from quake_revisions
        where event_type = 'earthquake' and magnitude_change <> 0 and not magnitude_type_changed
        group by 1
        order by 1
    """,
    "magnitude_totals": """
        select
            count_if(not magnitude_type_changed)                                as same_scale,
            count_if(not magnitude_type_changed and magnitude_change > 0)       as raised,
            -- rounded like the bins, so the two agree
            count_if(not magnitude_type_changed and abs(round(magnitude_change, 1)) <= decimal '0.3') as within_0_3,
            count_if(magnitude_type_changed)                                    as other_scale
        from quake_revisions
        where event_type = 'earthquake' and magnitude_change <> 0
    """,
    "biggest": """
        select r.usgs_id, r.place, r.magnitude - r.magnitude_change as before, r.magnitude as after, r.valid_from as changed_at
        from quake_revisions r
        where r.event_type = 'earthquake' and r.magnitude_change <> 0 and not r.magnitude_type_changed
        order by abs(r.magnitude_change) desc, r.valid_from desc
        limit 5
    """,
    # By the network that listed the quake first, which isn't always the one that has it now.
    "networks": f"""
        with {WATCHED},
        first_listed as (
            select quake_id, network as listed_by from quake_revisions where version = 1
        )
        select
            network,
            quakes,
            -- the mean of the middle two when the count is even, which approx_percentile isn't
            (waits[(quakes + 1) / 2] + waits[(quakes + 2) / 2]) / 2             as median_minutes_to_list,
            reviewed_when_listed,
            reviewed,
            changed
        from (
            select
                listed_by                                                       as network,
                count(*)                                                        as quakes,
                array_sort(array_agg(date_diff('second', origin_at, first_seen_at) / 60e0)) as waits,
                count_if(first_review_status = 'reviewed')                      as reviewed_when_listed,
                count_if(reviewed_at is not null)                               as reviewed,
                count_if(revisions > 0)                                         as changed
            from watched
            join first_listed using (quake_id)
            group by listed_by
        )
        order by quakes desc, network
    """,
    # The quake the page walks through: withdrawn by one network, back hours later from another.
    "example": """
        select version, usgs_id, network, review_status, magnitude, moved_km, first_seen_at, last_seen_at
        from quake_revisions
        where quake_id = 'aka2026yrslqk'
        order by version
    """,
}


def convert(value, kind):
    """One Athena result value (always text, or None) as JSON: numbers as numbers, timestamps as ISO 8601 UTC."""
    if value is None:
        return None
    if kind in ("tinyint", "smallint", "integer", "bigint"):
        return int(value)
    if kind in ("decimal", "double", "float", "real"):
        return float(value)
    if kind == "boolean":
        return value == "true"
    if kind.startswith("timestamp"):
        return value.split(".")[0].replace(" ", "T") + "Z"
    return value


def run(athena, sql):
    query = athena.start_query_execution(
        QueryString=sql, WorkGroup=WORKGROUP, QueryExecutionContext={"Database": DATABASE}
    )["QueryExecutionId"]
    for _ in range(240):
        status = athena.get_query_execution(QueryExecutionId=query)["QueryExecution"]["Status"]
        if status["State"] == "SUCCEEDED":
            break
        if status["State"] in ("FAILED", "CANCELLED"):
            raise RuntimeError(status.get("StateChangeReason", status["State"]))
        time.sleep(0.5)
    else:
        athena.stop_query_execution(QueryExecutionId=query)
        raise TimeoutError("the query took more than two minutes")
    result = athena.get_query_results(QueryExecutionId=query)["ResultSet"]
    columns = [(c["Name"], c["Type"]) for c in result["ResultSetMetadata"]["ColumnInfo"]]
    # the first row holds the column names
    return [
        {name: convert(cell.get("VarCharValue"), kind) for (name, kind), cell in zip(columns, row["Data"])}
        for row in result["Rows"][1:]
    ]


def build(results, now):
    one = {name: results[name][0] for name in ("totals", "magnitude_totals")}
    return {
        "schema": SCHEMA,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "totals": one["totals"],
        "review": results["review"],
        "magnitude": {**one["magnitude_totals"], "bins": results["magnitude_changes"], "biggest": results["biggest"]},
        "networks": results["networks"],
        "example": results["example"],
    }


def problems(snapshot):
    """What is wrong with a snapshot. Anything here stops the export, so the page keeps its last good data."""
    found = []

    def expect(ok, message):
        if not ok:
            found.append(message)

    totals, magnitude = snapshot["totals"], snapshot["magnitude"]
    expect(totals["snapshots"] > 0 and totals["quakes"] > 0, "no data")
    expect(totals["changed_quakes"] <= totals["changes"], "more changed quakes than changes")
    expect(max(totals["changed_quakes"], totals["withdrawn"]) <= totals["quakes"], "a part bigger than the whole")
    review = snapshot["review"]  # empty until the first quakes have been watched for a day
    expect([p["hours"] for p in review] in ([], list(range(1, 25))), "ages missing from the review curve")
    for p in review:
        expect(0 <= p["reviewed"] <= p["listed"], f"more reviewed than listed at {p['hours']} h")
    for before, after in zip(review, review[1:]):
        same_group = before["listed"] <= after["listed"] and before["reviewed"] <= after["reviewed"]
        expect(same_group, f"the review curve loses quakes at {after['hours']} h")
    expect(sum(b["changes"] for b in magnitude["bins"]) == magnitude["same_scale"], "bins don't add up to the changes")
    expect(all(-1 <= b["change"] <= 1 for b in magnitude["bins"]), "a bin outside -1.0 to 1.0")
    expect(magnitude["raised"] <= magnitude["same_scale"], "a part bigger than the whole")
    small = sum(b["changes"] for b in magnitude["bins"] if abs(b["change"]) <= 0.3)
    expect(small == magnitude["within_0_3"], "the bins disagree with the count of small changes")
    for n in snapshot["networks"]:
        expect(n["reviewed_when_listed"] <= n["reviewed"] <= n["quakes"], f"{n['network']}: reviews don't add up")
    expect(len(snapshot["example"]) >= 2, "the example quake has no history")
    # The file is public. Nothing here should hold an AWS account id or a bucket, so stop if that ever changes.
    text = json.dumps(snapshot)
    expect(not re.search(r"(?<!\d)\d{12}(?!\d)|s3://|arn:aws|aftershock-(raw|lake)-", text), "something that looks private")
    expect(len(text) < 100_000, "too big for the page")
    return found


def main(path):
    import boto3  # here, so the tests don't need it

    athena = boto3.client("athena", region_name=REGION)
    snapshot = build({name: run(athena, sql) for name, sql in QUERIES.items()}, datetime.now(timezone.utc))
    if found := problems(snapshot):
        sys.exit("Not written: " + "; ".join(found))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, indent=1)
        f.write("\n")
    t = snapshot["totals"]
    print(f"{path}: {t['quakes']} quakes, {t['changes']} changes, {t['snapshots']} snapshots up to {t['as_of']}")


if __name__ == "__main__":
    main(sys.argv[1])
