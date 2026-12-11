{{ config(unique_key='visit_id', incremental_strategy='delete+insert') }}

-- One row per visit: the latest message version received so far.
-- Incremental: each run only reads messages received after the last load already modelled.
with msgs as (
    select * from {{ raw_ed_visits() }}
    {% if is_incremental() %}
    where received_date > (select max(received_date) from {{ this }})
    {% endif %}
),
latest as (
    select *, row_number() over (partition by visit_id order by version desc, received_date desc) as rn
    from msgs
)
select visit_id, version, facility_id, region, visit_date, received_date, age_band,
       trim(chief_complaint) as chief_complaint
from latest
where rn = 1
{% if is_incremental() %}
  -- a re-sent version replaces the row; never let an older version overwrite a newer one
  and not exists (select 1 from {{ this }} t where t.visit_id = latest.visit_id and t.version > latest.version)
{% endif %}
