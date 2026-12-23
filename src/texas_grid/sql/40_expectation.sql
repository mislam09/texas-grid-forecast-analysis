-- What demand would usually have been in each hour, looking back from today.
--
-- Expected demand is the median of the same clock hour on nearby days of the same kind: working
-- days within three weeks, Saturdays or Sundays within five. Holidays never serve as reference
-- days, so a holiday is compared with an ordinary day. This describes the past and uses data from
-- both sides of each hour; it is not a forecast.
--
-- Demand is the comparable series of 30_baselines.sql, so that the forecast can be compared with it.
-- When a break between zones and total ends, that series may count another load than before. Days on
-- the two sides of such a date never serve as reference for each other.
--
-- The usual spread is the median absolute deviation for the month and clock hour over all years,
-- so a normal March swing is not judged by the standard of August.

CREATE OR REPLACE TABLE hour_expectation AS
WITH classed AS (
    SELECT h.utc_end, h.operating_day, h.clock_hour, h.month, e.actual AS demand, h.forecast, h.curtailed,
           h.day_type,
           CASE WHEN isodow(h.operating_day) <= 5 THEN 0 ELSE isodow(h.operating_day) END AS day_class,
           (SELECT count(*) FROM series_break AS b WHERE b.last_day < h.operating_day) AS definition
    FROM hour_fact AS h JOIN evaluation_hour AS e USING (utc_end)
    WHERE e.basis = 'comparable' AND e.cutoff_hour = $cutoff_hour AND e.actual IS NOT NULL
),
expected AS (
    SELECT t.utc_end, median(r.demand) AS expected
    FROM classed AS t
    JOIN classed AS r
      ON r.day_class = t.day_class AND r.clock_hour = t.clock_hour AND r.definition = t.definition
     AND r.operating_day BETWEEN t.operating_day - CASE WHEN t.day_class = 0 THEN 21 ELSE 35 END
                             AND t.operating_day + CASE WHEN t.day_class = 0 THEN 21 ELSE 35 END
     AND r.operating_day <> t.operating_day
     AND r.day_type <> 'holiday' AND NOT r.curtailed
    GROUP BY t.utc_end
    HAVING count(*) >= 6
),
relative AS (
    SELECT c.*, e.expected, c.demand / e.expected - 1 AS deviation
    FROM classed AS c JOIN expected AS e USING (utc_end)
),
spread AS (
    SELECT month, clock_hour, greatest(1.4826 * median(abs(deviation)), $minimum_spread) AS spread
    FROM relative WHERE day_type <> 'holiday' AND NOT curtailed
    GROUP BY month, clock_hour
)
SELECT utc_end, operating_day, clock_hour, demand, forecast, curtailed, expected, deviation,
       deviation / spread AS score
FROM relative JOIN spread USING (month, clock_hour)
ORDER BY utc_end;
