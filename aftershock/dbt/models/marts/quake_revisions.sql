{#
  Every version of every quake, as USGS published it (SCD type 2).

  A new version starts when a tracked attribute differs from the previous snapshot. USGS often bumps `updated`
  without changing any of these (more felt reports, say); that isn't a revision. Comparing neighbours, rather than
  grouping by value, keeps a change that is later undone as two revisions.
#}

{% set tracked = ['review_status', 'magnitude', 'magnitude_type', 'longitude', 'latitude', 'depth_km', 'place', 'origin_at', 'event_type'] %}

with sightings as (
    select ids.quake_id, s.*, min(s.snapshot_id) over (partition by s.usgs_id) as id_first_seen
    from {{ ref('stg_quake_snapshots') }} s
    join {{ ref('quake_ids') }} ids on ids.usgs_id = s.usgs_id
),

-- Two ids can be listed side by side before USGS links them. Follow the one seen first.
one_per_snapshot as (
    select *
    from (
        select
            *,
            row_number() over (
                partition by quake_id, snapshot_id
                order by id_first_seen, usgs_id
            ) as pick
        from sightings
    )
    where pick = 1
),

compared as (
    select
        *,
        case
            when lag(snapshot_id) over w is null then 1
            {% for column in tracked -%}
            when {{ column }} is distinct from lag({{ column }}) over w then 1
            {% endfor -%}
            else 0
        end as starts_version
    from one_per_snapshot
    window w as (partition by quake_id order by snapshot_id)
),

numbered as (
    select
        *,
        sum(starts_version) over (
            partition by quake_id order by snapshot_id rows unbounded preceding
        ) as version
    from compared
),

versions as (
    select
        quake_id,
        version,
        {% for column in tracked -%}
        min_by({{ column }}, snapshot_id) as {{ column }},
        {% endfor -%}
        -- a new id alone starts no version, so carry the latest one
        max_by(usgs_id, snapshot_id)    as usgs_id,
        max_by(network, snapshot_id)    as network,
        min_by(updated_at, snapshot_id) as published_at,
        min(snapshot_at)                as first_seen_at,
        max(snapshot_at)                as last_seen_at
    from numbered
    group by quake_id, version
),

-- When a quake moves to another network's report, that report's own update time can be the earlier one. A version
-- can't start before the one it replaced, so valid_from never goes back.
dated as (
    select *, max(published_at) over (partition by quake_id order by version) as valid_from
    from versions
)

select
    quake_id,
    cast(version as integer)                                               as version,
    usgs_id,
    network,
    event_type,
    review_status,
    origin_at,
    magnitude,
    magnitude_type,
    longitude,
    latitude,
    depth_km,
    place,
    valid_from,
    lead(valid_from) over w                                                as valid_to,
    lead(valid_from) over w is null                                        as is_current,
    first_seen_at,
    last_seen_at,
    magnitude - lag(magnitude) over w                                      as magnitude_change,
    -- a move from ml to mw is a different scale, so the change isn't like for like
    version > 1 and magnitude_type is distinct from lag(magnitude_type) over w as magnitude_type_changed,
    round(great_circle_distance(
        cast(latitude as double), cast(longitude as double),
        cast(lag(latitude) over w as double), cast(lag(longitude) over w as double)
    ), 2)                                                                  as moved_km
from dated
window w as (partition by quake_id order by version)
