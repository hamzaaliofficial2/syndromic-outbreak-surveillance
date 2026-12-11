-- Each facility's reporting-delay curve, learned from its own history: for visits on a given
-- weekday, the share whose first message had arrived within `lag` days. Uses visit dates 30-400
-- days before the run date (old enough to be fully reported). Detection divides recent counts by
-- this share (nowcasting) instead of dropping facilities whose feed is incomplete.
{{ config(materialized='table') }}
with first_msg as (
    select visit_id, facility_id, visit_date, min(received_date) as received_date
    from {{ raw_ed_visits() }}
    where visit_date between cast('{{ var("as_of") }}' as date) - interval 400 day
                         and cast('{{ var("as_of") }}' as date) - interval 30 day
    group by visit_id, facility_id, visit_date
),
lags as (
    select facility_id, isodow(visit_date) - 1 as dow,          -- Monday = 0, as in pandas
           least(date_diff('day', visit_date, received_date), 22) as lag
    from first_msg
),
pmf as (
    select facility_id, dow, lag, count(*) as n,
           sum(count(*)) over (partition by facility_id, dow) as total
    from lags group by facility_id, dow, lag
),
grid as (
    select t.facility_id, t.dow, t.total, l.lag
    from (select distinct facility_id, dow, total from pmf) t
    cross join (select unnest(range(0, 22)) as lag) l
)
select g.facility_id, g.dow, g.lag,
       round(sum(coalesce(p.n, 0)) over w / g.total, 6) as share_received,
       cast('{{ var("as_of") }}' as date) as as_of
from grid g
left join pmf p using (facility_id, dow, lag)
window w as (partition by g.facility_id, g.dow order by g.lag rows between unbounded preceding and current row)
