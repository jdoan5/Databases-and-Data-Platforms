-- Every landed snapshot is loaded, with as many quakes as the feed said it held. Returns the ones that aren't.
-- Limited to the last two days, since this reads the raw files and loaded snapshots don't change.
with landed as (
    select metadata.generated as snapshot_id, metadata.count as listed
    from {{ source('usgs', 'raw_feed') }}
    where dt >= date_format(current_date - interval '1' day, '%Y-%m-%d')
      -- a file that landed while this build was running is the next build's
      and metadata.generated <= (select max(snapshot_id) from {{ ref('stg_quake_snapshots') }})
),

loaded as (
    select snapshot_id, count(distinct usgs_id) as quakes, count(*) as rows_loaded
    from {{ ref('stg_quake_snapshots') }}
    group by 1
)

select landed.snapshot_id, listed, quakes, rows_loaded
from landed
left join loaded on loaded.snapshot_id = landed.snapshot_id
where coalesce(quakes, 0) <> listed
   or coalesce(rows_loaded, 0) <> listed
