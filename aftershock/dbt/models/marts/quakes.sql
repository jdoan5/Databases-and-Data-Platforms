{#
  One row per quake: where it stands now, what it was first reported as, and whether it is still in the feed.

  The feed is a 24-hour window, so a quake leaving it is normal. Leaving early is not: if the next snapshot came
  when the quake was less than 24 hours old and it wasn't there, USGS withdrew it.
#}

with snapshots as (
    select
        snapshot_at,
        lag(snapshot_at) over (order by snapshot_at)  as previous_snapshot_at,
        lead(snapshot_at) over (order by snapshot_at) as next_snapshot_at
    from (select distinct snapshot_at from {{ ref('stg_quake_snapshots') }})
),

feed as (
    select max(snapshot_at) as ended_at
    from snapshots
),

history as (
    select
        quake_id,
        max(version)                                                       as versions,
        min(first_seen_at)                                                 as first_seen_at,
        max(last_seen_at)                                                  as last_seen_at,
        min_by(magnitude, version)                                         as first_magnitude,
        min_by(magnitude_type, version)                                    as first_magnitude_type,
        min_by(review_status, version)                                     as first_review_status,
        min(case when review_status = 'reviewed' then valid_from end)      as reviewed_at
    from {{ ref('quake_revisions') }}
    group by quake_id
)

select
    v.quake_id,
    v.usgs_id,
    v.network,
    v.event_type,
    v.place,
    v.origin_at,
    v.longitude,
    v.latitude,
    v.depth_km,
    v.review_status,
    v.magnitude,
    v.magnitude_type,
    h.first_magnitude,
    h.first_magnitude_type,
    h.first_review_status,
    v.magnitude - h.first_magnitude                                        as magnitude_change,
    cast(h.versions - 1 as integer)                                        as revisions,
    h.reviewed_at,
    case
        when h.last_seen_at = feed.ended_at then 'in feed'
        when last_seen.next_snapshot_at < v.origin_at + interval '24' hour then 'withdrawn'
        else 'aged out'
    end                                                                    as feed_state,
    h.first_seen_at,
    h.last_seen_at,
    -- The first report was only seen if the snapshot just before was taken and didn't list the quake. False when
    -- collection began with it already listed, or resumed after a gap.
    coalesce(first_seen.previous_snapshot_at >= h.first_seen_at - interval '30' minute, false)
                                                                           as seen_from_first_report
from {{ ref('quake_revisions') }} v
join history h on h.quake_id = v.quake_id
join snapshots first_seen on first_seen.snapshot_at = h.first_seen_at
join snapshots last_seen on last_seen.snapshot_at = h.last_seen_at
cross join feed
where v.is_current
