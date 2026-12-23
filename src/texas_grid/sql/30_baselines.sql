-- Reference forecasts for each operating day, built only from demand observed by the cut-off.
--
-- EIA receives on day D "yesterday's hourly day-ahead demand forecast for today", so the forecast
-- for D was made during D-1. The hour is not recorded. $cutoff_hour counts hours from the start of
-- D-1; the pipeline uses 10 (the ERCOT day-ahead market closes at 10:00 Central) and also computes
-- 0 and 24 to show how much the assumption matters.
--
-- $basis says how demand is measured (see 10_hours.sql for the background):
--   comparable     as the forecast counts it: the sum of zones on the days when they and the forecast
--                  include battery charging and the reported total does not, otherwise the total
--   reported       the reported total throughout
--   with_charging  the reported total with battery charging added back
--
-- Hours are matched by local clock time. When the clock changes, the missing spring hour takes the
-- hour before it and both autumn 1 a.m. hours match the same reference hour.

INSERT INTO evaluation_hour
WITH actual AS (
    SELECT utc_end, operating_day, clock_hour, fold, forecast, curtailed,
           CASE WHEN $basis = 'comparable' AND b.operating_day IS NOT NULL THEN demand_zones
                WHEN $basis = 'with_charging' THEN demand_with_charging
                ELSE demand_total END AS demand
    FROM hour_fact LEFT JOIN series_break_day AS b USING (operating_day)
),
rolling AS (
    SELECT utc_end, CASE WHEN count(demand) OVER last_day = 24 THEN sum(demand) OVER last_day END AS day_sum
    FROM actual
    WINDOW last_day AS (ORDER BY utc_end ROWS BETWEEN 23 PRECEDING AND CURRENT ROW)
),
cutoff AS (
    SELECT DISTINCT operating_day,
           ((operating_day - 1)::TIMESTAMP + to_hours($cutoff_hour::INTEGER))
               AT TIME ZONE 'America/Chicago' AT TIME ZONE 'UTC' AS cutoff_utc
    FROM actual
),
growth AS (
    SELECT c.operating_day, c.cutoff_utc, now.day_sum / week_ago.day_sum AS ratio
    FROM cutoff AS c
    LEFT JOIN rolling AS now ON now.utc_end = c.cutoff_utc
    LEFT JOIN rolling AS week_ago ON week_ago.utc_end = c.cutoff_utc - INTERVAL 168 HOUR
),
target AS (
    SELECT a.*, g.cutoff_utc, g.ratio, a.clock_hour * 2 + 1 AS slot,
           a.operating_day - 7 AS week_before, a.operating_day - 1 AS day_before,
           a.operating_day - 2 AS two_days_before
    FROM actual AS a JOIN growth AS g USING (operating_day)
),
reference AS (
    SELECT operating_day, clock_hour * 2 + fold AS slot, utc_end, demand FROM actual
)
SELECT $basis, $cutoff_hour, t.utc_end, t.operating_day, t.demand, t.forecast,
       w.demand AS same_hour_last_week,
       CASE WHEN d1.utc_end <= t.cutoff_utc THEN d1.demand ELSE d2.demand END AS latest_same_hour,
       w.demand * t.ratio AS last_week_scaled,
       greatest(w.utc_end,
                CASE WHEN d1.utc_end <= t.cutoff_utc THEN d1.utc_end ELSE d2.utc_end END,
                CASE WHEN t.ratio IS NOT NULL THEN t.cutoff_utc END) AS latest_input,
       t.cutoff_utc, t.curtailed
FROM target AS t
ASOF LEFT JOIN reference AS w ON w.operating_day = t.week_before AND w.slot <= t.slot
ASOF LEFT JOIN reference AS d1 ON d1.operating_day = t.day_before AND d1.slot <= t.slot
ASOF LEFT JOIN reference AS d2 ON d2.operating_day = t.two_days_before AND d2.slot <= t.slot;
