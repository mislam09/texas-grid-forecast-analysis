-- The hourly fact table: one row for every hour between the first and last hour the source lists,
-- whether or not it has data. A gap is a row with NULLs, never a missing row.
--
-- What ERCOT's figures say about batteries has changed twice:
--   until 22 October 2024   Discharging is part of "other" generation and charging appears nowhere, so
--                           demand, which is generation minus interchange, includes charging.
--   from 23 October 2024    Charging is counted as negative generation. EIA's instructions ask for that,
--                           and it takes charging out of the reported total. The zones and the forecast
--                           still include it.
--   from 15 December 2025   Charging and discharging share one net column. The zones and the forecast
--                           leave charging out as well.
-- `demand_with_charging` adds the charging back and so means the same in all years. Since December
-- 2025 charging is known only net of what other batteries discharge in the same hour, so it is
-- slightly too low.

CREATE OR REPLACE MACRO kind_of_day(day, holiday) AS
    CASE WHEN holiday IS NOT NULL THEN 'holiday' WHEN isodow(day) = 6 THEN 'saturday'
         WHEN isodow(day) = 7 THEN 'sunday' ELSE 'weekday' END;

CREATE OR REPLACE TABLE hour_fact AS
WITH wide AS (
    SELECT ts,
           max(value) FILTER (series = 'demand')         AS demand_total,
           max(value) FILTER (series = 'forecast')       AS forecast,
           max(value) FILTER (series = 'net_generation') AS net_generation,
           max(value) FILTER (series = 'interchange')    AS interchange,
           max(value) FILTER (series = 'demand_imputed') AS demand_imputed,
           -- All eight weather zones or nothing: a partial sum is not a demand figure.
           CASE WHEN count(value) FILTER (starts_with(series, 'zone_')) = 8
                THEN sum(value) FILTER (starts_with(series, 'zone_')) END AS demand_zones,
           sum(value) FILTER (starts_with(series, 'gen_')) AS generation_by_fuel,
           sum(value) FILTER (series IN ('gen_solar', 'gen_solar_with_battery')) AS solar,
           sum(value) FILTER (series IN ('gen_wind', 'gen_wind_with_battery'))   AS wind,
           -- Negative while batteries charge.
           coalesce(max(value) FILTER (series = 'gen_unknown_storage'),
                    max(value) FILTER (series = 'gen_battery')) AS storage,
           bool_or(series = 'demand')                    AS listed
    FROM observation
    WHERE NOT starts_with(series, 'tm')
    GROUP BY ts
),
spine AS (
    SELECT unnest(generate_series(min(ts), max(ts), INTERVAL 1 HOUR)) AS utc_end FROM wide
),
local AS (
    SELECT utc_end,
           utc_end AT TIME ZONE 'UTC' AT TIME ZONE 'America/Chicago' AS local_end,
           (utc_end - INTERVAL 1 HOUR) AT TIME ZONE 'UTC' AT TIME ZONE 'America/Chicago' AS local_start
    FROM spine
),
calendar AS (
    SELECT utc_end, local_end,
           local_start::DATE AS operating_day,
           hour(local_start)::INTEGER AS clock_hour,
           -- 1 for the second pass through the repeated hour in November.
           (row_number() OVER (PARTITION BY local_start ORDER BY utc_end) - 1)::INTEGER AS fold
    FROM local
),
last_actual AS (
    SELECT max(ts) AS ts FROM wide WHERE demand_total IS NOT NULL
),
charging_reported AS (
    SELECT min(ts) AS since FROM wide WHERE storage IS NOT NULL
)
SELECT c.utc_end, c.local_end, c.operating_day, c.clock_hour, c.fold,
       row_number() OVER day_hours::INTEGER AS hour_ending,
       year(c.operating_day)::INTEGER AS year,
       month(c.operating_day)::INTEGER AS month,
       CASE WHEN month(c.operating_day) IN (12, 1, 2) THEN 'winter'
            WHEN month(c.operating_day) IN (3, 4, 5) THEN 'spring'
            WHEN month(c.operating_day) IN (6, 7, 8, 9) THEN 'summer'
            ELSE 'autumn' END AS season,
       kind_of_day(c.operating_day, h.name) AS day_type,
       h.name AS holiday,
       w.demand_total, w.demand_zones, w.forecast, w.net_generation, w.interchange,
       w.demand_imputed, w.generation_by_fuel, w.solar, w.wind,
       CASE WHEN w.storage IS NOT NULL THEN greatest(-w.storage, 0) END AS charging,
       CASE WHEN c.utc_end >= r.since THEN w.demand_total + charging
            ELSE w.demand_total END AS demand_with_charging,
       CASE WHEN w.demand_total IS NOT NULL THEN 'reported'
            WHEN q.ts IS NOT NULL THEN 'quarantined'
            WHEN c.utc_end > a.ts THEN 'pending'
            WHEN w.listed THEN 'blank'
            ELSE 'absent' END AS demand_status,
       coalesce(e.curtailed, false) AS curtailed
FROM calendar AS c
CROSS JOIN last_actual AS a
CROSS JOIN charging_reported AS r
LEFT JOIN wide AS w ON w.ts = c.utc_end
LEFT JOIN holiday AS h ON h.day = c.operating_day
LEFT JOIN (
    SELECT DISTINCT q.ts FROM quarantine AS q
    JOIN (SELECT partition, max(sequence) AS sequence FROM loaded_snapshot GROUP BY ALL) AS newest
        USING (partition, sequence)
    WHERE starts_with(q.partition, 'balance/') AND q.ts IS NOT NULL
      AND (q.series IS NULL OR q.series = 'demand')
) AS q ON q.ts = c.utc_end
LEFT JOIN (
    SELECT DISTINCT unnest(generate_series(utc_start + INTERVAL 1 HOUR, utc_end, INTERVAL 1 HOUR))
               AS utc_end,
           true AS curtailed
    FROM known_event WHERE demand_curtailed
) AS e ON e.utc_end = c.utc_end
WINDOW day_hours AS (PARTITION BY c.operating_day ORDER BY c.utc_end)
ORDER BY c.utc_end;
