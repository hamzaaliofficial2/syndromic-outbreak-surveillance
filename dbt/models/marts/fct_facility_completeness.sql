-- How complete is each facility's feed for the last 14 visit dates, as of the run date?
-- Expected volume = median of the same weekday over the 8 weeks ending 3 weeks ago (old enough to
-- be complete). Detection uses this to leave out facilities whose recent days are still arriving.
with daily as (
    select facility_id, visit_date, count(*) as visits
    from {{ ref('int_visits_classified') }}
    where visit_date >= cast('{{ var("as_of") }}' as date) - interval 90 day
    group by all
),
expected as (
    select facility_id, dayofweek(visit_date) as dow, median(visits) as expected_visits
    from daily
    where visit_date between cast('{{ var("as_of") }}' as date) - interval 77 day
                         and cast('{{ var("as_of") }}' as date) - interval 21 day
    group by all
),
recent as (
    select f.facility_id, d.visit_date
    from {{ ref('dim_facility') }} f
    cross join (select unnest(generate_series(cast('{{ var("as_of") }}' as date) - interval 13 day,
                                              cast('{{ var("as_of") }}' as date), interval 1 day))::date as visit_date) d
)
select r.facility_id, r.visit_date, coalesce(d.visits, 0) as visits_received, e.expected_visits,
       round(coalesce(d.visits, 0) / nullif(e.expected_visits, 0), 3) as completeness,
       cast('{{ var("as_of") }}' as date) as as_of
from recent r
left join daily d using (facility_id, visit_date)
left join expected e on e.facility_id = r.facility_id and e.dow = dayofweek(r.visit_date)
