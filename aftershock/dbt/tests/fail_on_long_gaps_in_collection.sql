-- Returns gaps of more than two hours that ended in the last 30 hours. Without this, an outage that was over before
-- the daily run would pass the freshness check and only warn. 30 hours, so a run that starts late still sees it.

-- A failed test makes dbt skip the models that depend on what it tested. This one waits for the last model, so the
-- tables are built first:
-- depends_on: {{ ref('quakes') }}

with snapshots as (
    select snapshot_at, lag(snapshot_at) over (order by snapshot_at) as previous_snapshot_at
    from (select distinct snapshot_at from {{ ref('stg_quake_snapshots') }})
)

select previous_snapshot_at as last_before, snapshot_at as first_after
from snapshots
where snapshot_at > previous_snapshot_at + interval '2' hour
  and snapshot_at > current_timestamp at time zone 'UTC' - interval '30' hour
