{# Epoch milliseconds to a UTC timestamp, at the microsecond precision Iceberg requires. #}
{% macro ms_to_timestamp(ms) -%}
    cast(from_unixtime({{ ms }} / 1e3) at time zone 'UTC' as timestamp(6))
{%- endmacro %}
