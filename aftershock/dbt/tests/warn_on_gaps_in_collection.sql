-- Snapshots land every 15 minutes. Returns the gaps of more than 30 in the last two days, where revisions may have
-- been missed. A warning, not a failure: nothing can fill a gap, and the models already allow for one.
-- fail_on_long_gaps_in_collection covers the ones worth an email.
{{ config(severity='warn') }}

with snapshots as (
    select snapshot_at, lag(snapshot_at) over (order by snapshot_at) as previous_snapshot_at
    from (select distinct snapshot_at from {{ ref('stg_quake_snapshots') }})
)

select previous_snapshot_at as last_before, snapshot_at as first_after
from snapshots
where snapshot_at > previous_snapshot_at + interval '30' minute
  and snapshot_at > current_timestamp at time zone 'UTC' - interval '2' day
