select facility_id, region, reporting as reporting_pattern, round(volume, 1) as mean_daily_visits
from {{ ref('facilities') }}
