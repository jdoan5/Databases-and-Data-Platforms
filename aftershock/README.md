# Aftershock

[![aftershock](https://github.com/jdoan5/Databases-and-Data-Platforms/actions/workflows/aftershock.yml/badge.svg)](https://github.com/jdoan5/Databases-and-Data-Platforms/actions/workflows/aftershock.yml)

An AWS lakehouse for a feed that rewrites its own history.

The USGS publishes every earthquake within minutes, then keeps changing the record: an automatic magnitude
gets revised when a seismologist reviews it, the location moves, some events are deleted. On a sample day
(2026-12-14) the feed held 216 events, 124 of them still `automatic`, and records were still being updated
up to 20 hours after the quake. A pipeline that only keeps the latest value can't answer the obvious
questions: how far does a magnitude move after the first report, and how long does review take?

Aftershock lands a snapshot of the feed in S3 every 15 minutes and never overwrites one, models the snapshots
in Athena as Apache Iceberg tables with dbt (the current state of each event, plus a history of every revision
the snapshots show), and publishes the findings. It is deliberately small: a handful of AWS services, Terraform
for all of it, and a running cost of about $0.

Stage 1 reads the past-day feed, so it sees revisions made up to a day after the quake; the past-hour feed
would miss most of them ([why](#feed-choice-and-its-limits)).

## Stages

| # | Stage | What it produces | Status |
|---|---|---|---|
| 1 | Land | Terraform: an S3 bucket, a Python Lambda that fetches the USGS feed every 15 minutes (EventBridge Scheduler) and stores the raw GeoJSON unchanged, partitioned by date; logs with 7-day retention; a $5 budget alert | Done: deployed 2026-12-14 and landing every 15 minutes ([results](#results)) |
| 2 | Model | dbt on Athena with Iceberg tables: typed snapshots, the current state of each event (`MERGE`), and every revision of magnitude, status and location as history (SCD type 2); dbt tests | Not started |
| 3 | Automate | A scheduled GitHub Actions run of `dbt build` against Athena, authenticated with OIDC (no stored AWS keys), with freshness and data tests | Not started |
| 4 | Show | The measured findings (magnitude drift after first report, time to review, deletions), a static dashboard on johnvdoan.com, and the measured monthly cost | Not started |

## Data

[USGS real-time earthquake feeds](https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php), public domain,
no API key. Aftershock reads the `all_day` summary feed: every event of the past 24 hours, regenerated every
minute and served with `Cache-Control: max-age=60`, about 150 KB for the ~214 events of a day in samples on
2026-12-14. Each event has an `id` and an `updated` timestamp, which is what makes revisions detectable.

The `id` is not stable. USGS documents it as the event's current *preferred* id, which may change over time.
`properties.ids` lists every id associated with the event: 10 of the 214 events in one day's feed had more than
one (`pr71541588` is also `us7000u66f`). Stage 2 has to resolve identity through `ids`, so that a change of
preferred id counts as a re-key, not as one deleted event and one new one.

## Layout

```
aftershock/
  Makefile                   make help lists the targets
  infra/                     Terraform: bucket, Lambda, schedule, IAM, logs, budget
    terraform.tfvars.example copy to terraform.tfvars (gitignored): account id, bucket name, budget email
    .terraform.lock.hcl      the exact provider versions (AWS 6.75.0, archive 2.8.1), macOS arm64 and Linux hashes
  ingest/
    handler.py               the Lambda: standard library and the runtime's boto3, nothing to package
    tests/                   pytest, with a recorded response of the real feed
../.github/workflows/aftershock.yml   CI: the tests on Python 3.15, terraform fmt and validate
```

Later stages add `dbt/` (Stage 2) and `dashboard/` (Stage 4).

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
  are. Stage 2 needs the Amazon Ion Hive SerDe, which doesn't (one row per object, then `UNNEST` the features),
  or a step that rewrites them.
- **One log line per run,** JSON, besides Lambda's START/END/REPORT lines:

  ```json
  {"status":"ok","trigger":"schedule","scheduled_time":"2026-12-14T22:15:00Z","request_id":"…","key":"raw/usgs/all_day/dt=2026-12-14/hour=22/1797286527000.geojson","generated":1797286527000,"event_count":214,"bytes":152908,"new":true,"ms":…}
  ```

  A failed run logs `"status":"error"` with the exception's type and message, and the Python runtime adds its
  own `[ERROR]` entry with the traceback.

The request sends a `User-Agent` naming the project, and polls every 15 minutes a file USGS caches for 60
seconds, so the load on USGS is negligible.

### Run it

Tests and Terraform checks need no AWS account:

```bash
cd aftershock
make venv test        # 47 tests, about 4 s; Python 3.13+ (CI runs them on 3.15, the Lambda runtime)
make validate         # terraform fmt -check and validate
```

To deploy, with AWS credentials for the account and Terraform 1.10+:

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars   # then fill in the three values
make plan             # 15 to add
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
