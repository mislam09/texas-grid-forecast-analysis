-- Days whose demand the temperature model misses by far more than usual.
CREATE OR REPLACE TABLE unexplained_day AS
WITH residual AS (
    SELECT operating_day, d.demand_mean, e.expected_mw, d.demand_mean - e.expected_mw AS residual_mw,
           d.tmean, d.departure, d.holiday
    FROM day_expected AS e JOIN day_fact AS d USING (operating_day)
),
scored AS (
    SELECT *, residual_mw / (1.4826 * median(abs(residual_mw)) OVER (PARTITION BY year(operating_day))) AS score
    FROM residual
),
candidate AS (
    SELECT operating_day, holiday AS reason FROM day_fact WHERE holiday IS NOT NULL
    UNION
    SELECT h.operating_day, k.name FROM hour_fact AS h
    JOIN known_event AS k ON h.utc_end > k.utc_start AND h.utc_end <= k.utc_end
)
SELECT s.* EXCLUDE (holiday), 100 * residual_mw / expected_mw AS residual_percent,
       coalesce(list_sort(list(c.reason) FILTER (c.reason IS NOT NULL)), []) AS candidates
FROM scored AS s LEFT JOIN candidate AS c USING (operating_day)
WHERE abs(score) >= $score
GROUP BY ALL
ORDER BY operating_day;

-- Net load is demand minus solar and wind: what other plants and discharging batteries have to supply.
-- Ramps are over three hours, the largest of each day. With charging counted as demand the years are
-- alike. Without it a ramp is steeper, because charging fills the midday low; EIA has the figures for
-- that only since October 2024.
CREATE OR REPLACE TABLE ramp_year AS
WITH hours AS (
    SELECT true AS charging_counted, year, operating_day, clock_hour, utc_end, solar + wind AS renewable,
           demand_with_charging AS demand
    FROM hour_fact
    UNION ALL
    SELECT false, year, operating_day, clock_hour, utc_end, solar + wind, demand_total
    FROM hour_fact WHERE charging IS NOT NULL
),
ramps AS (
    SELECT *, demand - lag(demand, 3) OVER hourly AS demand_ramp,
           demand - renewable - lag(demand - renewable, 3) OVER hourly AS net_ramp,
           utc_end - lag(utc_end, 3) OVER hourly AS span
    FROM hours WHERE renewable IS NOT NULL AND demand IS NOT NULL
    WINDOW hourly AS (PARTITION BY charging_counted ORDER BY utc_end)
),
daily AS (
    SELECT charging_counted, year, operating_day, max(demand_ramp) AS demand_ramp,
           max(net_ramp) AS net_ramp, arg_max(clock_hour, net_ramp ORDER BY utc_end) AS last_hour
    FROM ramps WHERE span = INTERVAL 3 HOUR
    GROUP BY ALL HAVING count(*) >= 20
)
SELECT charging_counted, year, count(*)::INTEGER AS days,
       median(demand_ramp) AS demand_ramp_median, quantile_cont(demand_ramp, 0.95) AS demand_ramp_p95,
       median(net_ramp) AS net_ramp_median, quantile_cont(net_ramp, 0.95) AS net_ramp_p95,
       max(net_ramp) AS net_ramp_max,
       -- `last_hour` is named by its start, so these rises end between 18:00 and 22:00.
       avg((last_hour BETWEEN 17 AND 21)::INTEGER) AS evening_share
FROM daily GROUP BY charging_counted, year HAVING count(*) >= 330
ORDER BY charging_counted DESC, year;

-- Average day in summer, June to September, by year.
CREATE OR REPLACE TABLE summer_profile AS
SELECT year, clock_hour, avg(demand_with_charging) AS demand, avg(solar) AS solar,
       avg(demand_with_charging - solar - wind) AS net_load
FROM hour_fact
WHERE season = 'summer' AND solar IS NOT NULL AND wind IS NOT NULL AND demand_with_charging IS NOT NULL
GROUP BY year, clock_hour
HAVING count(*) >= 110
ORDER BY year, clock_hour;

-- Mean demand by weather zone over the part of the year that every year has. A year that has only
-- begun does not count; otherwise every January would shorten the comparison to a few days.
-- The zones leave battery charging out since 15 December 2025, and EIA does not give it by zone.
CREATE OR REPLACE TABLE zone_year AS
WITH daily AS (
    SELECT (ts - INTERVAL 1 HOUR) AT TIME ZONE 'UTC' AT TIME ZONE 'America/Chicago' AS local_start,
           replace(series, 'zone_', '') AS zone, value
    FROM observation WHERE starts_with(series, 'zone_') AND value IS NOT NULL
),
shared AS (
    SELECT min(last_day) AS last_day FROM (
        SELECT max(dayofyear(local_start)) AS last_day FROM daily
        GROUP BY year(local_start) HAVING count(DISTINCT local_start::DATE) >= 330
    )
)
SELECT year(local_start)::INTEGER AS year, zone, avg(value) AS mean_mw, count(*)::INTEGER AS hours
FROM daily WHERE dayofyear(local_start) <= (SELECT last_day FROM shared)
GROUP BY ALL
HAVING count(*) >= 24 * 330
ORDER BY zone, year;

-- Mean forecast error by year and clock hour, on the comparable demand series.
CREATE OR REPLACE TABLE bias_profile AS
SELECT h.year, h.clock_hour, avg(e.forecast - e.actual) AS bias_mw,
       sum(abs(e.forecast - e.actual)) / sum(e.actual) AS wape, count(*)::INTEGER AS hours
FROM evaluation_hour AS e JOIN hour_fact AS h USING (utc_end)
WHERE e.basis = 'comparable' AND e.cutoff_hour = $cutoff_hour AND NOT e.curtailed
  AND e.actual IS NOT NULL AND e.forecast IS NOT NULL
GROUP BY ALL
ORDER BY ALL;
