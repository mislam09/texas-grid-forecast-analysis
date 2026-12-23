-- Checks with recorded results. Every finding has a period, so the application can show what was
-- wrong in any range of dates. Severity: 'fail' means that demand or its forecast is missing or not
-- usable, 'warn' that something needs care, 'info' that something is worth knowing but normal.

CREATE OR REPLACE TABLE quality_finding AS
WITH core AS (
    UNPIVOT (SELECT utc_end, demand_total AS demand, forecast, net_generation, demand_zones AS zones
             FROM hour_fact)
    ON demand, forecast, net_generation, zones INTO NAME series VALUE value
),
extent AS (
    SELECT series, min(utc_end) AS first_hour, max(utc_end) AS last_hour,
           max(max(utc_end)) OVER () AS latest
    FROM core GROUP BY series
),
expected AS (
    -- A series that ends before the others has stopped, unless its values are only late. A day-ahead
    -- forecast is made before anything can be measured, so for the forecast there is no such delay.
    SELECT series, first_hour,
           CASE WHEN latest - last_hour > to_hours(CASE series WHEN 'forecast' THEN 0
                                                   ELSE $delay_hours::INTEGER END)
                THEN latest ELSE last_hour END AS last_hour
    FROM extent
),
coverage AS (
    -- UNPIVOT leaves out NULLs, so gaps are what the full grid has and `core` does not.
    SELECT h.utc_end, e.series
    FROM hour_fact AS h CROSS JOIN expected AS e
    ANTI JOIN core USING (utc_end, series)
    WHERE h.utc_end BETWEEN e.first_hour AND e.last_hour
),
repeated AS (
    SELECT series, utc_end, value,
           utc_end - to_hours(row_number() OVER (PARTITION BY series, value ORDER BY utc_end)::INTEGER) AS run
    FROM core
),
neighbours AS (
    SELECT series, utc_end, value,
           lag(value) OVER hours AS before, lead(value) OVER hours AS after,
           lead(utc_end) OVER hours - lag(utc_end) OVER hours AS span
    FROM core WINDOW hours AS (PARTITION BY series ORDER BY utc_end)
),
shape AS (
    -- Does the day's forecast fit demand better when moved by one hour?
    SELECT operating_day, min(utc_end) AS first_hour, max(utc_end) AS last_hour, count(*) AS hours,
           stddev_pop(forecast - demand_total) AS as_given,
           least(stddev_pop(forecast - earlier), stddev_pop(forecast - later)) AS shifted
    FROM (SELECT *, lag(demand_total) OVER (ORDER BY utc_end) AS earlier,
                 lead(demand_total) OVER (ORDER BY utc_end) AS later FROM hour_fact)
    WHERE forecast IS NOT NULL AND demand_total IS NOT NULL
    GROUP BY operating_day
),
weather AS (
    SELECT (SELECT max(day) FROM weather_day WHERE all_stations) AS last_complete,
           (SELECT max(operating_day) FROM day_fact WHERE demand_hours > 0) AS last_demand
),
issue AS (
    SELECT 'gap' AS check_id, series, utc_end,
           CASE WHEN series IN ('demand', 'forecast') THEN 'fail' ELSE 'warn' END AS severity,
           'Hours without a value' AS title,
           NULL::DOUBLE AS size
    FROM coverage
    UNION ALL
    SELECT 'pending', 'demand', utc_end, 'info', 'Forecast published, demand not yet', NULL
    FROM hour_fact ANTI JOIN (FROM coverage WHERE series = 'demand') USING (utc_end)
    WHERE demand_status = 'pending'
    UNION ALL
    SELECT 'imputed', 'demand', utc_end, 'warn',
           'Demand filled in by EIA with the forecast itself', demand_imputed
    FROM hour_fact WHERE demand_imputed IS NOT NULL AND demand_imputed = forecast
    UNION ALL
    SELECT 'imputed', 'demand', utc_end, 'warn', 'Demand filled in by EIA', demand_imputed
    FROM hour_fact WHERE demand_imputed IS NOT NULL AND demand_imputed IS DISTINCT FROM forecast
    UNION ALL
    SELECT 'balance', 'demand', utc_end, 'warn', 'Demand is not generation minus interchange',
           demand_total - (net_generation - interchange)
    FROM hour_fact WHERE abs(demand_total - (net_generation - interchange)) > $tolerance_mw
    UNION ALL
    SELECT 'fuel_sum', 'net_generation', utc_end, 'warn', 'Fuels do not add up to net generation',
           generation_by_fuel - net_generation
    FROM hour_fact WHERE abs(generation_by_fuel - net_generation) > $tolerance_mw
    UNION ALL
    SELECT 'zone_sum', 'zones', utc_end, 'warn', 'Zones do not add up to demand', demand_zones - demand_total
    FROM hour_fact ANTI JOIN series_break_day USING (operating_day)
    WHERE abs(demand_zones - demand_total) > $tolerance_mw
    UNION ALL
    SELECT 'series_break', 'demand', utc_end, 'warn',
           'Zones and reported total do not count the same load', demand_zones - demand_total
    FROM hour_fact JOIN series_break_day USING (operating_day)
    UNION ALL
    SELECT 'spike', series, utc_end, 'warn', 'Single hour out of line with both neighbours',
           CASE WHEN value > before THEN value - greatest(before, after)
                ELSE value - least(before, after) END
    FROM neighbours
    WHERE span = INTERVAL 2 HOUR
      AND (value - greatest(before, after) > $spike_mw OR least(before, after) - value > $spike_mw)
    UNION ALL
    SELECT 'flat', series, utc_end, 'warn', 'Same value for four hours or more', value
    FROM (SELECT *, count(*) OVER (PARTITION BY series, value, run) AS length FROM repeated)
    WHERE length >= 4
    UNION ALL
    SELECT 'temperature', 'temperature', h.utc_end,
           CASE WHEN h.operating_day > last_complete
                 AND last_demand - last_complete <= $temperature_delay_days THEN 'info' ELSE 'warn' END,
           CASE WHEN w.day IS NULL THEN 'No temperature'
                ELSE 'Temperature from some stations only' END, NULL
    FROM hour_fact AS h JOIN day_fact AS d USING (operating_day) CROSS JOIN weather
    LEFT JOIN weather_day AS w ON w.day = h.operating_day
    WHERE d.demand_hours > 0 AND w.all_stations IS NOT TRUE
    UNION ALL
    SELECT 'forecast_shift', 'forecast', h.utc_end, 'warn',
           'Forecast fits demand better when moved by one hour', NULL
    FROM shape AS s JOIN hour_fact AS h USING (operating_day)
    WHERE s.hours >= 23 AND s.as_given > 500 AND s.shifted < s.as_given / 2
),
runs AS (
    SELECT *, utc_end - to_hours(row_number() OVER (
                  PARTITION BY check_id, series, title ORDER BY utc_end)::INTEGER) AS run
    FROM issue
)
SELECT check_id, series, severity, title, min(utc_end) AS first_hour, max(utc_end) AS last_hour,
       count(*)::INTEGER AS hours, arg_max(size, abs(size)) AS largest_mw, avg(size) AS mean_mw
FROM runs
GROUP BY check_id, series, severity, title, run
UNION ALL
SELECT 'quarantine', coalesce(q.series, split_part(q.partition, '/', 1)), 'fail', q.reason, q.ts, q.ts,
       1, NULL, NULL
FROM quarantine AS q
JOIN (SELECT partition, max(sequence) AS sequence FROM loaded_snapshot GROUP BY ALL) AS newest
    USING (partition, sequence)
WHERE q.ts IS NOT NULL
ORDER BY first_hour, check_id, series;

-- One row per check, including those that found nothing. A check that is not listed did not run.
CREATE OR REPLACE TABLE quality_check AS
WITH checks(check_id, name, method) AS (
    VALUES
    ('gap', 'Missing hours', 'Every hour from the first value of a series must have one, up to the latest hour of any series. Measured values may be ' || $delay_hours || ' hours late'),
    ('pending', 'Not yet published', 'Hours after the latest demand value, while that is within the normal delay'),
    ('imputed', 'Values filled in by EIA', 'Never used to score the forecast'),
    ('balance', 'Energy balance', 'Demand equals net generation minus interchange, within ' || $tolerance_mw || ' MW'),
    ('fuel_sum', 'Fuel totals', 'Fuels add up to net generation, within ' || $tolerance_mw || ' MW'),
    ('zone_sum', 'Zone totals', 'Eight zones add up to demand, within ' || $tolerance_mw || ' MW'),
    ('series_break', 'Change of definition', 'Zones and total differ on average for a week or more'),
    ('spike', 'Spikes', 'One hour more than ' || $spike_mw || ' MW above or below both neighbours'),
    ('flat', 'Stuck values', 'Four or more equal hours in a row'),
    ('temperature', 'Temperature', 'Every day with demand has one from all stations. It may be ' || $temperature_delay_days || ' days late'),
    ('forecast_shift', 'Shifted forecast', 'Error spread halves when the day moves by one hour'),
    ('quarantine', 'Rejected rows and cells', 'Bad timestamps, duplicates, non-numbers, implausible values')
)
SELECT c.check_id, c.name, c.method, count(f.check_id)::INTEGER AS findings,
       coalesce(sum(f.hours), 0)::INTEGER AS hours,
       CASE WHEN bool_or(f.severity = 'fail') THEN 'fail' WHEN bool_or(f.severity = 'warn') THEN 'warn'
            WHEN bool_or(f.severity = 'info') THEN 'info' ELSE 'pass' END AS result
FROM checks AS c LEFT JOIN quality_finding AS f USING (check_id)
GROUP BY ALL
UNION ALL
SELECT 'clock', 'Clock changes', 'Every local day has 23, 24 or 25 hours, as the calendar requires',
       count(*) FILTER (hours <> required)::INTEGER, 0,
       CASE WHEN count(*) FILTER (hours <> required) = 0 THEN 'pass' ELSE 'fail' END
FROM (
    SELECT hours, date_diff('hour', operating_day::TIMESTAMP AT TIME ZONE 'America/Chicago',
                            (operating_day + 1)::TIMESTAMP AT TIME ZONE 'America/Chicago') AS required
    FROM day_fact
)
UNION ALL
SELECT 'leakage', 'Baseline cut-off', 'No baseline uses a value from after its cut-off',
       count(*) FILTER (latest_input > cutoff_utc)::INTEGER, 0,
       CASE WHEN count(*) FILTER (latest_input > cutoff_utc) = 0 THEN 'pass' ELSE 'fail' END
FROM evaluation_hour
UNION ALL
SELECT 'schema', 'Files taken over', 'Every version has a known layout and is not short; new columns are reported',
       count(*)::INTEGER, 0,
       CASE WHEN bool_or(effect = 'blocked') THEN 'fail' WHEN count(*) > 0 THEN 'warn' ELSE 'pass' END
FROM drift AS d
-- A refused version no longer matters once a later one has been loaded.
WHERE sequence >= (SELECT coalesce(max(sequence), 0) FROM loaded_snapshot AS l WHERE l.partition = d.partition);

-- Daily state for the calendar view.
CREATE OR REPLACE TABLE quality_day AS
WITH spread AS (
    SELECT DISTINCT check_id, severity,
           unnest(generate_series(first_hour, last_hour, INTERVAL 1 HOUR)) AS utc_end
    FROM quality_finding
)
SELECT h.operating_day, any_value(h.year) AS year, count(DISTINCT h.utc_end)::INTEGER AS hours,
       count(DISTINCT h.utc_end) FILTER (h.demand_total IS NOT NULL)::INTEGER AS demand_hours,
       count(DISTINCT h.utc_end) FILTER (h.forecast IS NOT NULL)::INTEGER AS forecast_hours,
       CASE WHEN bool_or(s.severity = 'fail') THEN 'fail' WHEN bool_or(s.severity = 'warn') THEN 'warn'
            WHEN bool_or(s.severity = 'info') THEN 'info' ELSE 'pass' END AS result,
       list_sort(list(DISTINCT s.check_id) FILTER (s.check_id IS NOT NULL)) AS checks
FROM hour_fact AS h LEFT JOIN spread AS s USING (utc_end)
GROUP BY h.operating_day
ORDER BY h.operating_day;
