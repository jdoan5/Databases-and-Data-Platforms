{{ config(
    incremental_strategy='merge',
    unique_key=['snapshot_id', 'usgs_id'],
    partitioned_by=['day(snapshot_at)'],
) }}

{#
  One row per quake per landed snapshot, typed. Everything downstream reads this, not the raw JSON.

  An incremental run loads only the snapshots it doesn't have. The dt filter limits which raw files it reads, and
  starts a day early so a file that landed late is still picked up. The date is looked up first and written into the
  query, so Athena knows which files to skip before it starts reading.
#}

{% if is_incremental() %}
    {% set since = run_query("select date_format(max(snapshot_at) - interval '1' day, '%Y-%m-%d') from " ~ this).columns[0].values()[0] %}
{% endif %}

with snapshots as (
    select metadata.generated as snapshot_id, features
    from {{ source('usgs', 'raw_feed') }}
    {% if is_incremental() and since %}
    where dt >= '{{ since }}'
      and metadata.generated not in (select snapshot_id from {{ this }})
    {% endif %}
)

select
    snapshot_id,
    {{ ms_to_timestamp('snapshot_id') }}                                  as snapshot_at,
    quake.id                                                              as usgs_id,
    -- ",ak123,us456," to [ak123, us456]: every id USGS has linked to this quake so far
    filter(split(quake.properties.ids, ','), id -> id <> '')              as linked_ids,
    quake.properties.type                                                 as event_type,
    quake.properties.net                                                  as network,
    quake.properties.status                                               as review_status,
    {{ ms_to_timestamp('quake.properties.time') }}                        as origin_at,
    {{ ms_to_timestamp('quake.properties.updated') }}                     as updated_at,
    cast(quake.properties.mag as decimal(4, 2))                           as magnitude,
    quake.properties.magtype                                              as magnitude_type,
    cast(quake.geometry.coordinates[1] as decimal(9, 5))                  as longitude,
    cast(quake.geometry.coordinates[2] as decimal(9, 5))                  as latitude,
    cast(quake.geometry.coordinates[3] as decimal(9, 3))                  as depth_km,
    quake.properties.place                                                as place
from snapshots
cross join unnest(features) as f (quake)
