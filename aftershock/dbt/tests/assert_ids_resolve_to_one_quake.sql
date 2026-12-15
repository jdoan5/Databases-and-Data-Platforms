-- Ids that are linked must share a quake. A row here means a chain of links longer than quake_ids follows.
with latest as (
    select usgs_id, max_by(linked_ids, snapshot_id) as linked_ids
    from {{ ref('stg_quake_snapshots') }}
    group by usgs_id
)

select linked_id, count(distinct quake_id) as quakes
from latest
cross join unnest(latest.linked_ids) as l (linked_id)
join {{ ref('quake_ids') }} ids on ids.usgs_id = latest.usgs_id
group by 1
having count(distinct quake_id) > 1
