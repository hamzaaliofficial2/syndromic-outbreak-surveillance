{{ config(unique_key='visit_id', incremental_strategy='delete+insert') }}

-- classify_cc() is the Python classifier (syndromic.classify), registered as a vectorised DuckDB
-- UDF by the dbt-duckdb plugin in syndromic/dbt_plugin.py.
select visit_id, version, facility_id, region, visit_date, received_date, age_band, chief_complaint,
       classify_cc(chief_complaint) as syndrome
from {{ ref('stg_ed_visits') }}
{% if is_incremental() %}
where received_date > (select max(received_date) from {{ this }})
{% endif %}
