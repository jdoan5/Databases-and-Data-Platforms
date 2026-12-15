-- Each quake's versions run 1, 2, 3 with each one starting where the last ended, and exactly one is current.
with v as (
    select
        *,
        lag(valid_to) over (partition by quake_id order by version)           as previous_valid_to,
        row_number() over (partition by quake_id order by version)            as expected_version,
        count(case when is_current then 1 end) over (partition by quake_id)   as current_versions
    from {{ ref('quake_revisions') }}
)

select quake_id, version, valid_from, valid_to, previous_valid_to
from v
where version <> expected_version
   or current_versions <> 1
   or (version > 1 and valid_from is distinct from previous_valid_to)
   or valid_to < valid_from
