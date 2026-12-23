-- The circumstances of each hour, for breaking accuracy down.
-- Load and ramp bands use the forecast, which is known in advance. Sorting hours by actual demand
-- would sort them partly by forecast error: the highest actuals are over-represented among
-- under-forecast hours whatever the forecaster does.

CREATE OR REPLACE TABLE condition_hour AS
WITH ramped AS (
    SELECT h.*, forecast - lag(forecast, 3) OVER (ORDER BY utc_end) AS ramp_3h FROM hour_fact AS h
),
banded AS (
    SELECT *,
           percent_rank() OVER (PARTITION BY year ORDER BY forecast) AS load_rank,
           percent_rank() OVER (PARTITION BY year, ramp_3h IS NULL ORDER BY ramp_3h) AS ramp_rank
    FROM ramped WHERE forecast IS NOT NULL
),
temperature AS (
    SELECT operating_day, percent_rank() OVER (ORDER BY tmean) AS heat_rank
    FROM day_fact WHERE tmean IS NOT NULL
)
SELECT utc_end, operating_day, year, month, season, day_type, holiday, clock_hour,
       CASE WHEN load_rank < 0.25 THEN '1 lowest quarter' WHEN load_rank < 0.5 THEN '2 second quarter'
            WHEN load_rank < 0.75 THEN '3 third quarter' WHEN load_rank < 0.95 THEN '4 up to top 5%'
            ELSE '5 top 5%' END AS load_band,
       CASE WHEN ramp_3h IS NULL THEN NULL
            WHEN ramp_rank < 0.1 THEN '1 steepest falls' WHEN ramp_rank < 0.4 THEN '2 falling'
            WHEN ramp_rank < 0.6 THEN '3 flat' WHEN ramp_rank < 0.9 THEN '4 rising'
            ELSE '5 steepest rises' END AS ramp_band,
       CASE WHEN heat_rank IS NULL THEN NULL
            WHEN heat_rank < 0.05 THEN '1 coldest 5%' WHEN heat_rank < 0.25 THEN '2 cold'
            WHEN heat_rank < 0.75 THEN '3 middle half' WHEN heat_rank < 0.95 THEN '4 hot'
            ELSE '5 hottest 5%' END AS temperature_band
FROM banded LEFT JOIN temperature USING (operating_day)
ORDER BY utc_end;
