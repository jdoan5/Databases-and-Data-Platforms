{#
  Which quake each USGS id belongs to.

  A feature's id is only the currently preferred one. When another network's report takes over, the same quake
  comes back under a new id, with the old one kept in its linked ids. Keyed on the id alone, that looks like one
  quake deleted and another one added. So every id gets the quake_id of the earliest id it is linked to.

  Links can chain: an id linked to a second id that is linked to a third. Each round below passes the earliest id
  one link further along. assert_ids_resolve_to_one_quake fails if a chain ever needs more rounds.
#}

{% set rounds = 4 %}

with latest as (
    -- what each id was linked to when last listed, so a link USGS made by mistake and undid doesn't stick
    select
        usgs_id,
        max_by(linked_ids, snapshot_id)                                    as linked_ids,
        -- first seen, then the id itself, as one sortable string (snapshot_id is always 13 digits)
        cast(min(snapshot_id) as varchar) || usgs_id                       as oldest
    from {{ ref('stg_quake_snapshots') }}
    group by usgs_id
),

links as (
    select usgs_id, linked_id, oldest
    from latest
    cross join unnest(linked_ids) as l (linked_id)
),

round_0 as (
    select usgs_id, linked_id, oldest from links
),

{% for n in range(1, rounds + 1) -%}
round_{{ n }} as (
    select usgs_id, linked_id, min(oldest) over (partition by usgs_id) as oldest
    from (
        select usgs_id, linked_id, min(oldest) over (partition by linked_id) as oldest
        from round_{{ n - 1 }}
    )
),

{% endfor -%}
resolved as (
    select usgs_id, min(oldest) as oldest
    from round_{{ rounds }}
    group by usgs_id
)

select usgs_id, substr(oldest, 14) as quake_id
from resolved
