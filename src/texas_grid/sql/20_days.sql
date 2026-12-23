-- Daily weather and demand. Station temperatures are weighted by the demand of the zones each
-- station stands for, using shares fixed at 2020 so that demand growth in one part of the state
-- does not show up as a change in the weather.

CREATE OR REPLACE TABLE station_weight AS
WITH energy AS (
    SELECT replace(series, 'zone_', '') AS zone, sum(value) AS mwh
    FROM observation
    WHERE starts_with(series, 'zone_') AND year(ts) = $weight_year
    GROUP BY zone
)
SELECT s.station, any_value(s.city) AS city,
       coalesce(sum(e.mwh) / (SELECT sum(mwh) FROM energy), 1 / (SELECT count(DISTINCT station)
                                                                FROM station_zone)) AS weight
FROM station_zone AS s
LEFT JOIN energy AS e USING (zone)
GROUP BY s.station;

CREATE OR REPLACE TABLE weather_day AS
WITH daily AS (
    SELECT ts::DATE AS day, right(series, 11) AS station,
           max(value) FILTER (starts_with(series, 'tmax')) AS tmax,
           max(value) FILTER (starts_with(series, 'tmin')) AS tmin
    FROM observation
    WHERE starts_with(series, 'tm')
    GROUP BY ALL
),
weighted AS (
    -- Fractions are added in a fixed order. In the order threads happen to finish, the last digits
    -- would differ from one build to the next.
    SELECT day, sum(weight ORDER BY station) AS coverage,
           sum(weight * tmax ORDER BY station) / coverage AS tmax,
           sum(weight * tmin ORDER BY station) / coverage AS tmin,
           sum(weight * (tmax + tmin) / 2 ORDER BY station) / coverage AS tmean
    FROM daily JOIN station_weight USING (station)
    WHERE tmax IS NOT NULL AND tmin IS NOT NULL
    GROUP BY day
)
SELECT w.day, w.tmax, w.tmin, w.tmean, n.normal, w.tmean - n.normal AS departure
FROM weighted AS w
JOIN LATERAL (
    -- What is usual for the time of year: all days within 15 days of this date, in any year.
    SELECT median(o.tmean) AS normal FROM weighted AS o
    WHERE least(abs(dayofyear(o.day) - dayofyear(w.day)),
                365 - abs(dayofyear(o.day) - dayofyear(w.day))) <= 15
) AS n ON true
WHERE w.coverage > 0.8
ORDER BY w.day;

-- Demand includes battery charging, because only that definition holds in all years. Where EIA reports
-- charging, the same figures are given without it.
CREATE OR REPLACE TABLE day_fact AS
SELECT operating_day, any_value(year) AS year, any_value(month) AS month,
       any_value(season) AS season, any_value(day_type) AS day_type, any_value(holiday) AS holiday,
       count(*)::INTEGER AS hours, count(demand_with_charging)::INTEGER AS demand_hours,
       avg(demand_with_charging) AS demand_mean, max(demand_with_charging) AS demand_peak,
       min(demand_with_charging) AS demand_low,
       avg(demand_total) FILTER (charging IS NOT NULL) AS mean_without_charging,
       max(demand_total) FILTER (charging IS NOT NULL) AS peak_without_charging,
       min(demand_total) FILTER (charging IS NOT NULL) AS low_without_charging,
       bool_or(curtailed) AS curtailed,
       any_value(w.tmean) AS tmean, any_value(w.tmax) AS tmax, any_value(w.tmin) AS tmin,
       any_value(w.departure) AS departure
FROM hour_fact LEFT JOIN weather_day AS w ON w.day = operating_day
GROUP BY operating_day
ORDER BY operating_day;
