-- Every classified visit is counted exactly once in the daily counts.
select 'mismatch' as problem
from (select sum(visits) as counted from {{ ref('fct_daily_syndrome_counts') }}) c,
     (select count(*) as visits from {{ ref('int_visits_classified') }}) v
where c.counted != v.visits
