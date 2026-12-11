{#- The day's Iceberg snapshot, read in place (time travel by snapshot id; no extract step). -#}
{% macro raw_ed_visits() %}
    iceberg_scan('{{ var("iceberg_metadata") }}', snapshot_from_id = {{ var("snapshot_id") }})
{% endmacro %}
