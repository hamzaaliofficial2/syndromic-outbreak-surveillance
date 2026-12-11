-- Visits per facility, visit date and syndrome, as known on the run date (var as_of).
select visit_date, region, facility_id, syndrome, count(*) as visits,
       cast('{{ var("as_of") }}' as date) as as_of
from {{ ref('int_visits_classified') }}
group by all
