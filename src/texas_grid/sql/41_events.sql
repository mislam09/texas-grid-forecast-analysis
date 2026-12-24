-- Group unusual hours into events, then list what else was going on.
--
-- `anomaly_event` holds measurements only. `event_candidate` holds possible causes with their
-- evidence. Being on the list means something coincided, not that it was the cause.

CREATE OR REPLACE TABLE anomaly_event AS
WITH unusual AS (
    SELECT *, sign(score) AS direction FROM hour_expectation WHERE abs(score) >= $threshold
),
marked AS (
    SELECT *, CASE WHEN utc_end - lag(utc_end) OVER by_direction <= to_hours($merge_hours::INTEGER)
                   THEN 0 ELSE 1 END AS starts
    FROM unusual WINDOW by_direction AS (PARTITION BY direction ORDER BY utc_end)
),
numbered AS (
    SELECT *, sum(starts) OVER (PARTITION BY direction ORDER BY utc_end) AS run FROM marked
),
grouped AS (
    SELECT direction, min(utc_end) AS first_hour, max(utc_end) AS last_hour,
           count(*)::INTEGER AS unusual_hours
    FROM numbered GROUP BY direction, run
    HAVING count(*) >= $minimum_hours
),
measured AS (
    SELECT CASE WHEN g.direction > 0 THEN 'high' ELSE 'low' END AS direction,
           g.first_hour, g.last_hour, g.unusual_hours,
           min(x.operating_day) AS first_day, max(x.operating_day) AS last_day,
           sum(x.demand - x.expected ORDER BY x.utc_end) / 1000 AS deviation_gwh,
           100 * (sum(x.demand) / sum(x.expected ORDER BY x.utc_end) - 1) AS deviation_percent,
           arg_max(x.demand - x.expected, abs(x.demand - x.expected) ORDER BY x.utc_end) AS largest_mw,
           avg(x.forecast - x.demand) AS forecast_error_mw,
           count(*) FILTER (x.curtailed)::INTEGER AS curtailed_hours,
           -- 100% means the day-ahead forecast had the whole deviation, 0% none of it.
           100 * sum(x.forecast - x.expected ORDER BY x.utc_end)
               / sum(x.demand - x.expected ORDER BY x.utc_end) AS anticipated_percent,
           -- Without it, no candidate cause named temperature means nothing.
           (SELECT count(*) FROM weather_day AS w WHERE w.day BETWEEN min(x.operating_day)
                                                                  AND max(x.operating_day))
               = max(x.operating_day) - min(x.operating_day) + 1 AS temperature_known,
           -- What is usual is judged by days up to five weeks later. Until they are known, a normal
           -- change of season can look unusual.
           max(x.operating_day) + 35 > (SELECT max(operating_day) FROM hour_fact
                                        WHERE demand_total IS NOT NULL) AS provisional
    FROM grouped AS g
    JOIN hour_expectation AS x ON x.utc_end BETWEEN g.first_hour AND g.last_hour
    GROUP BY g.direction, g.first_hour, g.last_hour, g.unusual_hours
)
-- Named by what it is and not by its position, so that a link still leads to the same event after
-- others have come or gone.
SELECT direction || '-' || strftime(first_hour, '%Y-%m-%dT%H') AS event_id, *
FROM measured
ORDER BY first_hour, direction;

CREATE OR REPLACE TABLE event_candidate AS
WITH temperature AS (
    SELECT e.event_id, e.direction, avg(w.tmean ORDER BY w.day) AS tmean,
           avg(w.departure ORDER BY w.day) AS departure
    FROM anomaly_event AS e JOIN weather_day AS w ON w.day BETWEEN e.first_day AND e.last_day
    GROUP BY ALL
)
SELECT event_id, 'temperature' AS kind,
       format('Mean {:.1f} °C, {:.1f} °C {} than usual for the time of year', tmean,
              abs(departure), CASE WHEN departure > 0 THEN 'warmer' ELSE 'colder' END) AS evidence,
       NULL AS source_url
FROM temperature
WHERE abs(departure) >= $notable_departure
  -- Only where the sign fits: heating demand below 16 °C, cooling demand above 18 °C.
  AND ((direction = 'high') = (departure > 0) AND tmean > 18
    OR (direction = 'high') = (departure < 0) AND tmean < 16)
UNION ALL
SELECT DISTINCT e.event_id, 'holiday', d.holiday || ' (' || strftime(d.operating_day, '%-d %b') || ')', NULL
FROM anomaly_event AS e JOIN day_fact AS d ON d.operating_day BETWEEN e.first_day AND e.last_day
WHERE d.holiday IS NOT NULL AND e.direction = 'low'
UNION ALL
SELECT e.event_id, k.kind, k.name || ': ' || k.note, k.source_url
FROM anomaly_event AS e JOIN known_event AS k
  -- An outage does not explain high demand, even when it struck in the middle of it.
  ON k.direction = e.direction AND k.utc_start < e.last_hour AND k.utc_end >= e.first_hour
UNION ALL
SELECT DISTINCT e.event_id, 'data quality', q.title || ' (' || q.series || ')', NULL
FROM anomaly_event AS e
JOIN quality_finding AS q ON q.first_hour <= e.last_hour AND q.last_hour >= e.first_hour
WHERE q.series = 'demand' AND q.severity <> 'info' AND q.check_id <> 'series_break'
ORDER BY event_id, kind;
