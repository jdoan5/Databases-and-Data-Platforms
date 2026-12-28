# Aftershock

[![aftershock](https://github.com/jdoan5/Databases-and-Data-Platforms/actions/workflows/aftershock.yml/badge.svg)](https://github.com/jdoan5/Databases-and-Data-Platforms/actions/workflows/aftershock.yml)

An AWS lakehouse for a feed that rewrites its own history.

The USGS publishes most earthquakes within minutes, then keeps changing the record: an automatic magnitude
gets revised when a seismologist reviews it, the location moves, some events are deleted. On a sample day
(2026-12-14) the feed held 216 events, 124 of them still `automatic`, and records were still being updated
up to 20 hours after the quake. A pipeline that only keeps the latest value can't answer the obvious
questions: how far does a magnitude move after the first report, and how long does review take?

Aftershock lands a snapshot of the feed in S3 every 15 minutes and never overwrites one, models the snapshots
in Athena as Apache Iceberg tables with dbt (the current state of each event, plus a history of every revision
the snapshots show), and publishes the findings. It is deliberately small: a handful of AWS services, Terraform
for all of it, and a running cost of well under a dollar a month.

Stage 1 reads the past-day feed, so it sees revisions made up to a day after the quake; the past-hour feed
would miss most of them ([why](#feed-choice-and-its-limits)).

## Stages

| # | Stage | What it produces | Status |
|---|---|---|---|
| 1 | Land | Terraform: an S3 bucket, a Python Lambda that fetches the USGS feed every 15 minutes (EventBridge Scheduler) and stores the raw GeoJSON unchanged, partitioned by date; logs with 7-day retention; a $5 budget alert | Done: deployed 2026-12-14 and landing every 15 minutes ([results](#results)) |
| 2 | Model | dbt on Athena with Iceberg tables: typed snapshots loaded incrementally (`MERGE`), every revision of each quake as history (SCD type 2), and its current state; dbt tests | Done: built 2026-12-15, matches an independent rebuild row for row ([results](#results-1)) |
| 3 | Automate | A scheduled GitHub Actions run of `dbt build` against Athena, authenticated with OIDC (no stored AWS keys), with freshness and data tests | Done: first run on GitHub 2026-12-15 ([results](#results-2)) |
| 4 | Show | The measured findings (magnitude drift after first report, time to review, deletions), a static dashboard on johnvdoan.com, and the monthly cost at list price | Done: published 2026-12-16 at [johnvdoan.com/aftershock](https://johnvdoan.com/aftershock/) ([results](#results-3)) |

## Data

[USGS real-time earthquake feeds](https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php), public domain,
no API key. Aftershock reads the `all_day` summary feed: every event of the past 24 hours, regenerated every
minute and served with `Cache-Control: max-age=60`, about 150 KB for the ~214 events of a day in samples on
2026-12-14. Each event has an `id` and an `updated` timestamp, which is what makes revisions detectable.

The `id` is not stable. USGS documents it as the event's current *preferred* id, which may change over time.
`properties.ids` lists every id associated with the event: 10 of the 214 events in one day's feed had more than
one (`pr71541588` is also `us7000u66f`). Stage 2 resolves identity through `ids`, so that a change of
preferred id counts as a re-key, not as one deleted event and one new one ([how](#the-models)).

## Layout

```
aftershock/
  Makefile                   make help lists the targets
  infra/                     Terraform: Stage 1's bucket, Lambda, schedule, IAM, logs and budget; Stage 2's lake.tf; Stage 3's ci.tf
    terraform.tfvars.example copy to terraform.tfvars (gitignored): account id, bucket name, budget email
    .terraform.lock.hcl      the exact provider versions (AWS 6.75.0, archive 2.8.1), macOS arm64 and Linux hashes
  ingest/
    handler.py               the Lambda: standard library and the runtime's boto3, nothing to package
    tests/                   pytest, with a recorded response of the real feed
  dbt/                       Stage 2: the models, their tests and the Athena profile
  dashboard/                 Stage 4: the page, the script that writes its data, and that script's tests
../.github/workflows/aftershock-daily.yml   Stage 3: the daily dbt build; Stage 4: publishing the page's data
../.github/workflows/aftershock.yml   CI: the tests on Python 3.15, terraform fmt and validate, dbt parse
```

---

## Stage 1: land the raw feed

### What lands where

One object per run, the response body byte for byte:

```
s3://aftershock-raw-<6 hex>/raw/usgs/all_day/dt=2026-12-14/hour=22/1797286527000.geojson
```

- **The key comes from the feed, not the clock.** `1797286527000` is the feed's own `metadata.generated`
  (epoch milliseconds; USGS doesn't document the unit, but it matches the response's `Last-Modified` to the
  second), and `dt=` and `hour=` are its UTC date and hour. A retry that fetches the same version of the feed
  gets the same key and finds it already landed, so a retry never adds a duplicate.
- **Write-once.** The PUT carries `If-None-Match: *`, so S3 refuses it (412) when the key exists, and the
  function's role can't PUT without that header. A run whose feed version has already landed logs
  `"status":"ok"` with `"new":false` and leaves the object as it was. No run of the function, buggy or not,
  can replace stored history.
- **Object metadata:** `fetched-at`, `event-count`, `feed-generated`, `http-last-modified`, and `http-etag` when
  the feed sends one (it currently doesn't). `Content-Type` is the one USGS served. The PUT carries a SHA-256 of
  the body, which S3 checks on arrival (a mismatch fails the PUT) and keeps with the object
  (`aws s3api head-object --checksum-mode ENABLED`).
- **Checked before anything is written:** HTTP 200 (with a 10 s timeout on each socket operation, connect and
  each read, not on the whole request), a body under 5 MB that parses as JSON, `type` is `FeatureCollection`,
  `metadata.generated` is an integer between 2000 and 2100 in epoch milliseconds (so a switch to seconds fails
  instead of landing under 1970), and `features` is a list. An empty hour is a valid feed and is landed.
- **On any failure** (HTTP error, timeout, bad body, S3 error) the function logs the error and raises. Nothing has
  been written: the PUT is the last step and is all or nothing. EventBridge Scheduler invokes Lambda
  asynchronously, so the retries of a failed run come from Lambda's async settings, set in Terraform: 2 retries,
  about 1 and 3 minutes later, and an event older than 10 minutes is dropped because the next run is due. The
  schedule's own retry policy (2 attempts, 10 minutes) covers failing to hand the event to Lambda.
- **A run that reaches the 30 s Lambda timeout** is stopped by Lambda before the function can log anything: it
  leaves only Lambda's `Task timed out` line, has written nothing, and is retried the same way. The S3 client's
  own retries are capped to fit inside the 30 s (2 attempts of 5 s connect and 5 s read), so only a fetch that
  is unusually slow and still trickling data gets there.
- **The objects are the feed's own multi-line GeoJSON:** the `FeatureCollection` header, its `metadata` and
  the first feature on line 1, one feature per line after that, and `bbox` on the last line. No single line is
  a JSON document, so Athena's usual JSON SerDes, which need one record per line, can't read the objects as they
  are. Stage 2 reads them with the Amazon Ion Hive SerDe instead ([below](#the-raw-files-as-a-table)).
- **One log line per run,** JSON, besides Lambda's START/END/REPORT lines:

  ```json
  {"status":"ok","trigger":"schedule","scheduled_time":"2026-12-17T03:06:40Z","request_id":"…","key":"raw/usgs/all_day/dt=2026-12-17/hour=03/1797476812000.geojson","generated":1797476812000,"event_count":203,"bytes":144868,"new":true,"ms":1397}
  ```

  A failed run logs `"status":"error"` with the exception's type and message, and the Python runtime adds its
  own `[ERROR]` entry with the traceback.

The request sends a `User-Agent` naming the project, and polls every 15 minutes a file USGS caches for 60
seconds, so the load on USGS is negligible.

### Run it

Tests and Terraform checks need no AWS account:

```bash
cd aftershock
make venv test        # 68 tests, about 4 s; Python 3.13+ (CI runs them on 3.15, the Lambda runtime)
make validate         # terraform fmt -check and validate
```

To deploy, with AWS credentials for the account and Terraform 1.10+:

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars   # then fill in the three values
make plan             # 27 to add: 15 for Stage 1, 9 for Stage 2, 3 for Stage 3
make deploy           # terraform apply
make invoke           # one run now; prints the key it wrote
make -s output NAME=bucket   # any Terraform output: bucket, function_name, ingest_role_arn, ...
make ls               # the landed objects
make logs             # recent log lines (SINCE=2h for more)
make destroy          # removes all of it, the bucket and everything landed in it
```

The Makefile keeps Terraform's provider cache (`TF_DATA_DIR`) and the venv in `~/.cache/aftershock`, out of
the repo, which lives in iCloud Drive, so read outputs with `make -s output NAME=...`: a bare
`terraform -chdir=infra output` looks for the providers in `infra/.terraform`, finds none and fails. State is
local, in `infra/terraform.tfstate` (gitignored). A team would keep it in an S3 backend with locking
(`use_lockfile = true`), so two applies can't interleave.

Once deployed, a check of the result runs like this:

```bash
key=$(make -s invoke | cut -d' ' -f1)
bucket=$(make -s output NAME=bucket)
aws s3api head-object --bucket "$bucket" --key "$key" --checksum-mode ENABLED   # metadata and SHA-256
aws s3 cp "s3://$bucket/$key" - | python3 -m json.tool > /dev/null && echo parses
make invoke   # in the same feed minute: the same key, "(already landed, left as it was)"
```

Then, after 30 minutes or more, `make ls` should show two new objects about 15 minutes apart and `make logs` two
`"trigger":"schedule"` lines with `"status":"ok"`.

### What each piece is allowed to do

| Principal | May | Nothing else |
|---|---|---|
| The function's role | `s3:PutObject` on `raw/usgs/*` in the raw bucket, only as a conditional write (`If-None-Match: *`, so only for a key that doesn't exist yet); `logs:CreateLogStream` and `logs:PutLogEvents` on its own log group | It can't read, list, delete or overwrite objects, write outside `raw/usgs/`, or touch any other bucket or log group |
| The schedule's role | `lambda:InvokeFunction` on the ingest function | Its trust policy admits only EventBridge Scheduler, for this account's `aftershock` schedule group (the confused-deputy guard AWS recommends) |
| Anyone | | The bucket blocks all public access, has ACLs disabled (bucket owner enforced), encrypts with SSE-S3, and denies any request not made over TLS |

`aws iam simulate-principal-policy` on the function's role (`make -s output NAME=ingest_role_arn`) should allow
`s3:PutObject` on `raw/usgs/all_day/x` with the context key `s3:if-none-match` set to `*` and deny it without
(an overwrite), deny it on `raw/x` and `other/x`, and deny `s3:GetObject`, `s3:DeleteObject` and
`s3:ListBucket`.

Two choices for the bucket, both in [`infra/storage.tf`](infra/storage.tf):

- **No versioning.** Every feed version gets its own key, and the function's role can only create objects, never
  replace one, so there is no older version to keep. The history this project is about is in the keys.
- **No lifecycle rule.** The raw history is the product, so nothing expires. At about 150 KB an object, a
  move to an infrequent-access class would save a few cents a year (and quiet days fall under its 128 KB minimum
  billable size), so it isn't worth the rule yet.

The budget is $5 a month with emails at 50% and 100% of actual spend and 100% of forecast. It covers the
**whole account**: scoping it to `project = aftershock` would need that tag activated as a cost allocation tag,
an account billing setting this project leaves alone. The account's existing zero-spend budget is untouched.

### Results

Deployed to us-east-1 on 2026-12-14. Measured over the first five hours:

| | |
|---|---|
| Schedule | 20 consecutive feed versions landed exactly 15 minutes apart, no gaps, no errors |
| Objects | 152-172 KB each, 164 KB on average; about 16 MB a day |
| Write-once | a second run in the same feed minute found the version landed and left it as it was |
| Deployed role | `simulate-principal-policy`: a conditional PUT under `raw/usgs/` is allowed; an unconditional PUT there, a PUT elsewhere, `GetObject`, `DeleteObject` and `ListBucket` are denied |
| Billed time, cold start | median 6.8 s at 128 MB (12 runs), 1.9 s at 512 MB (8 runs, the setting kept). Runs 15 minutes apart are nearly always cold, and the time goes into importing boto3 on a small CPU share; warm runs took 0.2-0.3 s. The cost is about the same: 0.85 against 0.93 GB-seconds a run |
| Unit tests | 47 pass on Python 3.14.7 in about 4 s (CI runs them on 3.15): key layout and UTC boundaries, exact bytes and metadata, idempotent keys, write-once PUTs (a re-run finds the version landed and leaves it; only a 412 counts as landed), 18 malformed bodies and 4 fetch failures that each raise without a PUT, an S3 error, `fetch()` against a real socket on 127.0.0.1 (404/500/503, a 203, a timeout, an oversized body), and the one log line per run |
| Mutation check | each of 8 deliberate bugs in `handler.py` (no `features` check, local time instead of UTC, any 2xx accepted, the body re-serialized, ...) fails at least one test, and so does each of 5 in the write-once handling (no `If-None-Match`, any S3 error taken as "already landed", ...) |
| IAM policy, simulated | `aws iam simulate-custom-policy` on the function's policy as Terraform renders it (placeholder bucket): `s3:PutObject` under `raw/usgs/` is allowed with `If-None-Match: *` and denied without it; denied on `raw/x`, `other/x`, `raw/usgsx/a` and another bucket; `GetObject`, `DeleteObject`, `PutObjectAcl`, `PutObjectTagging` and `ListBucket` denied |
| `terraform plan` | 15 resources to add, nothing else |
| CI steps | `actionlint` clean; `terraform fmt -check`, `init -backend=false -lockfile=readonly` and `validate` pass on linux/amd64 with Terraform 1.16.0 |

### Cost

At us-east-1 list prices, 96 runs a day, about 2,880 a month:

| Service | Use per month | List price | Free tier |
|---|---|---|---|
| Lambda (arm64, 512 MB) | 2,880 requests; ~2,700 GB-s at the measured 1.9 s a run | $0.0006 + $0.036 | always-free 1M requests and 400,000 GB-s: $0 |
| EventBridge Scheduler | 2,880 invocations | $0.003 | 14M invocations a month: $0 |
| S3 | 2,880 PUTs; ~470 MB added at 164 KB an object | $0.014 PUTs + $0.01 storage in the first month, rising to about $0.12 a month after a year (5.8 GB) | depends on the account's free plan |
| CloudWatch Logs | ~2 MB ingested, kept 7 days | $0.001 | 5 GB: $0 |
| AWS Budgets | one budget, no actions | $0 | |

About **$0.06 a month** at full list price at first, rising to about **$0.18** after a year as the raw history
grows. With the always-free tiers only S3 is left to pay for: about $0.02 a month, rising to about $0.14.

### Feed choice and its limits

USGS publishes past-hour, past-day, past-week and past-month feeds. `all_hour` holds only events whose origin time
is in the past hour (the oldest in a sample was 57 minutes old), so a revision made later never appears in it. In
one day's `all_day` feed on 2026-12-14 (214 events), 66 of the 91 reviewed events got their latest update more
than an hour after the quake, up to 20 hours later. So Aftershock reads `all_day`, switched before the first
deploy so there is no `all_hour` history to special-case. The unit tests still use a small `all_hour` recording:
the two feeds have the same format.

What it still can't see:

- **Revisions after 24 hours.** An event leaves `all_day` a day after its origin time; a later review or
  deletion isn't captured. `all_week` would cover that at about 7× the storage.
- **Two revisions inside one 15-minute window** show up as the last one: the poll keeps one snapshot per run.

---

## Stage 2: model the revisions

### The raw files as a table

`raw_feed` is an Athena table straight over the landed files, defined in [`infra/lake.tf`](infra/lake.tf):

- **One row per file, read with the Ion SerDe.** The feed is one JSON document spread over many lines, which the
  line-based JSON SerDes can't read. JSON is a subset of Amazon Ion, so the Ion SerDe can, with no step that
  rewrites the files.
- **Numbers are `decimal`.** The SerDe reads `2.5` as an exact decimal and fails on a cast to `double`; `decimal`
  takes both the `2.5` and the `2` that the feed mixes in one field.
- **Partition projection.** Athena works out the `dt` and `hour` partitions from a date range, so there is no
  crawler to run and nothing to register as new hours land.

### The models

```
raw_feed ─> stg_quake_snapshots ─┬─> quake_ids ─┐
                                 └──────────────┴─> quake_revisions ─> quakes
```

| Model | One row per | What it does |
|---|---|---|
| `stg_quake_snapshots` | quake per snapshot | Typed, partitioned by day. Loads only snapshots it doesn't have, with an Iceberg `MERGE` on snapshot and id, so an overlapping run can't duplicate rows |
| `quake_ids` | USGS id | Maps each id to one `quake_id`, the earliest id it is linked to. When another network's report takes over, the quake comes back under a new id; this keeps it one quake |
| `quake_revisions` | version of a quake | The history (SCD type 2): `valid_from`, `valid_to`, `is_current`, the magnitude change and how far the epicentre moved |
| `quakes` | quake | Its current values beside the first ones reported, the number of revisions, and whether it is still in the feed |

The definitions that matter:

- **A revision is a changed value, not a changed timestamp.** USGS often bumps `updated` without touching the
  magnitude, type, location, depth, place, time or status. Those are not counted. A change that is later undone
  counts as two.
- **`valid_from` is USGS's own update time**, not when Aftershock noticed. The one exception: when a quake moves to
  a report that was last updated before the version it replaces, the new version starts where the old one ended.
- **Withdrawn is not the same as gone.** Every quake leaves the feed at 24 hours old. One that leaves earlier was
  withdrawn by USGS. The feed doesn't say so: it just stops listing it. A withdrawn quake can come back, sometimes
  under another agency's id, and its state then changes back too.
- **Magnitude changes across scales are flagged** (`magnitude_type_changed`), because a move from `ml` to `mw`
  isn't like for like.
- **`seen_from_first_report` is false** for quakes already listed when collection began, or resumed after a gap of
  more than 30 minutes, whose first values may not have been captured. Questions about the first report should
  leave those out.
- **A `quake_id` can be retired.** If USGS links two separately listed reports later on, they become one quake under
  the older id at the next build. Look a stored id up again in `quake_ids`.

### Run it

```bash
make dbt-venv      # dbt 1.12 and dbt-athena 1.11, in ~/.cache/aftershock/dbt-venv
make dbt-fresh     # fails if nothing has landed for two hours
make dbt-build     # builds the models and runs every test, loading only new snapshots
make dbt-refresh   # rebuilds everything from the raw files
```

The workgroup cancels any query that would scan more than 1 GB. A daily run reads two or three dates of raw
files, 32 to 47 MB, but `make dbt-refresh` reads all of them, and at 16 MB a day that passes 1 GB about two months
after collection began, around 19 February 2027. From then on, raise `bytes_scanned_cutoff_per_query` in
[`infra/lake.tf`](infra/lake.tf) **before** a refresh: dbt drops the old table first, so a refresh stopped by the
limit leaves no table, and `make dbt-build` fails as well until the limit is raised. Nothing is lost, since every
table can be rebuilt from the raw files.

### Results

Run on 2026-12-15 against the first 6 hours of data:

| | |
|---|---|
| Loaded | 26 snapshots, 6,014 rows, equal to the number of quakes the feed said each snapshot held |
| Modelled | 317 quakes, 349 versions |
| `dbt build` | 29 of 29 pass: 4 models, 22 data tests, 3 unit tests, in about a minute |
| Can the tests fail? | nine deliberate mistakes in the models (one round of linking, versions dated backwards, a gap ignored, ...) each gave a wrong answer that a unit test caught. A one-off check |
| Independent check | a separate Python rebuild of the history from the raw files, sharing no code with the SQL: 349 of 349 versions identical in every column but the derived ones, and 317 of 317 quakes with the same state, revision count and magnitude change. It also matched after the first load and an earlier incremental one. A one-off check, not in the repo |
| Cases it has already met | a quake whose id changed from `aka2026ysoxxw` to `us7000u678` (one quake, moved 6.4 km, magnitude 3.3 to 3.2), and 3 quakes withdrawn within a day. One of those, `aka2026yrslqk`, came back 5 hours later under another agency's id, `av93070294`, and is still one quake |
| Cost of a build | 43 statements scanning 9 MB; at Athena's 10 MB minimum per query, about $0.002, plus about $0.0005 of S3 writes |

One build a day comes to about $0.08 a month at list price, on top of Stage 1's.

### What it can't see

A revision made and replaced between two snapshots 15 minutes apart, or anything after a quake's first 24 hours
([why](#feed-choice-and-its-limits)). `reviewed_at` is when a review was first seen, so it is a review time only
for quakes first seen as `automatic`.

---

## Stage 3: run it every day

[`aftershock-daily.yml`](../.github/workflows/aftershock-daily.yml) runs on GitHub Actions at 07:23 UTC, and on demand:

1. **Is the feed still landing?** `dbt source freshness` fails the run if no snapshot has landed for two hours.
2. **Build and test.** `dbt build` loads the new snapshots, rebuilds the tables and runs every test. It runs even if the
   first step failed, so whatever did land is still loaded. Two more tests look for gaps in collection, which nothing
   can fill: one of more than 30 minutes is a warning, and one of more than two hours fails the run, after the tables
   are built.

GitHub emails the owner when a scheduled run fails.

### No stored AWS key

The job trades a token that GitHub signs for an hour of AWS credentials (OIDC), from a role defined in
[`infra/ci.tf`](infra/ci.tf):

| | |
|---|---|
| Who can use it | only jobs on this repository's `main` branch: the trust policy matches the token's `sub` claim exactly. A pull request's token carries a different `sub`, so a fork can't |
| It may | read the raw files; create, replace and delete tables in the `aftershock` database, and their files under `tables/`; run queries in the `aftershock` workgroup, which stops any scan over 1 GB |
| It can't | write or delete raw files, change the raw table, touch any other bucket, database or workgroup, or change IAM |

The whole build was run with temporary credentials cut down to exactly this policy, and `simulate-principal-policy`
confirms the denials.

The repository has three Actions secrets. None is a credential: they keep the AWS account id and the bucket names out
of the public logs. The role's id is one of them because the credentials action prints it, and the account id can be
decoded from it. To set them after a deploy, and again if the role is ever recreated:

```bash
make -s output NAME=dbt_role_arn | gh secret set AFTERSHOCK_ROLE_ARN
make -s output NAME=lake_bucket  | gh secret set AFTERSHOCK_LAKE_BUCKET
aws iam get-role --role-name aftershock-dbt-role --query Role.RoleId --output text | gh secret set AFTERSHOCK_ROLE_ID
```

Every step of the job can request the token, so the actions are pinned to commits and all 74 Python packages to
versions ([`constraints.txt`](dbt/constraints.txt)). Nothing updates those pins by itself. The job uses no pip cache,
because the repository's other workflows can write to it.

### Results

Two runs on GitHub on 2026-12-15, started by hand:

| | |
|---|---|
| Result | 31 of 31 steps pass in both: 4 models, 24 data tests, 3 unit tests. About 2 minutes each |
| Loaded by GitHub | 229 rows, from the one snapshot that had landed since the build before it |
| In the tables after it | 72 snapshots, 16,281 rows, 438 quakes, 472 versions |
| Independent check | the Python rebuild from Stage 2, run again on the larger data: 472 of 472 versions and 438 of 438 quakes match |
| Logs | neither the account id, the bucket names' suffix nor the role's id appears in either |
| Raw files read | exactly the files on or after the cutoff date: moving the cutoff from 14 to 15 December took the query from 11.45 MB to 10.68 MB, the size of that day's files |

### Limits

- **Renaming or transferring the repository stops the runs**, until the new name is in `ci.tf` and applied.
- **An AWS account can hold only one GitHub identity provider.** If another project already has one, look it up in
  `ci.tf` instead of creating it.
- **GitHub switches off scheduled workflows after 60 days without activity in a public repository.** It emails first, and
  one click turns them back on. The raw feed is unaffected: it lands from AWS.
- **A scheduled run can start late, or be skipped,** when GitHub is busy. Nothing depends on the exact time: the next
  build loads whatever is missing. The first one, due at 07:23 UTC on 2026-12-16, started at 18:02 UTC, over 10 hours
  late, and passed.

---

## Stage 4: show it

[`dashboard/`](dashboard/) is a static page: HTML, CSS and one script, with no framework and no chart library. It answers
two questions, how soon a quake is reviewed and how far its magnitude moves, and walks through one quake that was
withdrawn and came back under another agency's id.

### How the page gets its data

```
dbt build passes  ->  export_snapshot.py runs 7 queries, checks the result  ->  snapshot.json  ->  aftershock-data branch  ->  the page
```

The page reads `snapshot.json` from the [`aftershock-data`](https://github.com/jdoan5/Databases-and-Data-Platforms/tree/aftershock-data)
branch, which each run that passes replaces. If that can't be read, it uses the copy saved beside it and says so. No visitor's
browser talks to AWS.

- **Bad data isn't published.** The export only runs after a build that passed, and refuses a file whose numbers
  disagree with each other, or that holds anything like an AWS account id or a bucket name. The page then keeps its
  last good data, and shows its date. An outage of more than two hours can hold it back for two daily runs.
- **The two jobs are separate.** The one that signs in to AWS can't write to the repository. The one that writes to the
  repository can't sign in to AWS, and takes only `snapshot.json` from the first.

### Counting quakes fairly

Some networks list a quake in minutes; others hold it back for hours, until someone has reviewed it. When collection
began, the prompt ones from earlier that day had already been listed, so every quake newly listed but older than that was
a slow one, and almost all were already reviewed. Counting them would have made reviews look much more complete than they
are. So:

- **The review chart and the network table only count earthquakes watched for their full 24 hours**: ones that happened
  after collection began and are at least a day old. Ones first listed right after a gap in collection are left out.
- **Every age on the review chart is the same group of quakes.** "Reviewed at 6 hours" is the share of those listed by
  then that had also been reviewed by then. Letting each age count whichever quakes had reached it looks harmless, but
  the line then moves as the group changes: a first version climbed from 17% to 25% in an hour when no quake had been
  reviewed.
- **A quake counts for the network that listed it first**, since another can take it over.
- **Small groups wait.** The chart needs 30 quakes, and the table 10 from a network.
- **Magnitude changes are only compared on the same scale**, and only for earthquakes. A move from `ml` to `mw` isn't a
  correction of the same number.
- **The totals count every event in the feed**, which also lists a few explosions and quarry blasts.

Times are when a copy of the feed first showed something, so they can be up to 15 minutes late.

### Run it

```bash
make dashboard-data     # query the tables and rewrite dashboard/data/snapshot.json
make dashboard-serve    # http://127.0.0.1:5290/
make dashboard-publish  # copy the page into the portfolio repository; doesn't commit
```

### Results

The run of 2026-12-16 14:38 UTC, started by hand: 31 of 31 steps passed, and the data it published covers 162 copies of
the feed over 40 hours, with no gap longer than 15 minutes.

| | |
|---|---|
| Events and changes | 667 events, 654 of them earthquakes and the rest explosions, quarry blasts and one ice quake; 69 changes to 67 of them; 4 withdrawn by USGS |
| How soon a quake is reviewed | of the 170 earthquakes watched for their full 24 hours, 64 (38%) had been reviewed by then. At 1 hour old it was 12 of the 133 listed (9%) |
| How far a magnitude moves | 45 of the 52 changes on the same scale were about 0.3 or smaller; 22 raised the magnitude and 30 lowered it. 3 changes across scales are left out, and so are 2 made as USGS relabelled the event a quarry blast |
| How networks differ | the USGS national center's 19 and the Alaska Volcano Observatory's 11 were all reviewed before they were listed, typically 88 minutes and 20 hours after the quake. Northern California listed its 42 in about 9 minutes, and 1 was reviewed within the day |
| Independent check | every published total, the review curve, the magnitude bins and the network table, recounted in Python from the 162 raw files without SQL: all match, with waits in whole minutes |

- **It is a small sample.** The 170 quakes all happened within 16 hours, so the shares will move as days are added. The
  page has the current ones.
- **The recount found a mistake before the page went live.** The typical time to list used `approx_percentile`, which
  returns the upper of the two middle values when the count is even: 187 minutes for 12 quakes whose median was 137.5.
  A second check found waits cut to whole minutes, up to a minute short. Builds after this one keep the seconds.

### Cost

About $0.15 a month at list price at first, rising to about $0.30 after a year as the history grows: $0.06 for the Lambda and raw storage, $0.08 for the daily build, and $0.01 for the
export's seven queries, at Athena's 10 MB minimum each.
