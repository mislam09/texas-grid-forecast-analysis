-- Days on which the reported total and the sum of its own zones differ systematically.
-- One bad hour is a glitch. A mean gap above the limit for a week or more is a change in what is
-- being counted. Days without zone data inside such a run belong to it.

CREATE OR REPLACE TABLE series_break_day AS
WITH daily AS (
    SELECT operating_day, avg(demand_zones - demand_total) AS gap
    FROM hour_fact
    WHERE demand_zones IS NOT NULL AND demand_total IS NOT NULL
    GROUP BY operating_day
),
smoothed AS (
    SELECT operating_day, gap,
           median(gap) OVER (ORDER BY operating_day ROWS BETWEEN 7 PRECEDING AND 7 FOLLOWING) AS typical
    FROM daily
),
flagged AS (
    SELECT operating_day,
           operating_day - (row_number() OVER (ORDER BY operating_day))::INTEGER AS run
    FROM smoothed
    WHERE abs(typical) > $limit_mw AND abs(gap) > $limit_mw / 2
),
runs AS (
    SELECT min(operating_day) AS first_day, max(operating_day) AS last_day
    FROM flagged GROUP BY run
),
joined AS (
    -- Runs separated by up to a week are one run.
    SELECT first_day, last_day,
           sum(CASE WHEN first_day - previous_last <= 7 THEN 0 ELSE 1 END) OVER (ORDER BY first_day) AS id
    FROM (SELECT *, lag(last_day) OVER (ORDER BY first_day) AS previous_last FROM runs)
)
SELECT unnest(generate_series(min(first_day), max(last_day), INTERVAL 1 DAY))::DATE AS operating_day,
       id AS break_id
FROM joined
GROUP BY id
HAVING max(last_day) - min(first_day) >= 7;

-- Each break with the evidence on battery charging: if charging is what one figure includes and the
-- other does not, the two agree hour by hour.
CREATE OR REPLACE TABLE series_break AS
WITH compared AS (
    SELECT break_id, operating_day, demand_zones - demand_total AS gap, charging,
           demand_zones - demand_total - charging AS unexplained
    FROM series_break_day JOIN hour_fact USING (operating_day)
)
SELECT break_id, min(operating_day) AS first_day, max(operating_day) AS last_day, avg(gap) AS gap_mw,
       count(unexplained)::INTEGER AS charging_hours, avg(charging) AS charging_mw,
       median(abs(unexplained)) AS unexplained_mw,
       -- Undefined, and not evidence, when one of the two does not vary.
       CASE WHEN isfinite(corr(gap, charging)) THEN corr(gap, charging) END AS charging_correlation,
       coalesce(charging_correlation >= $close_match, false) AS is_charging
FROM compared
GROUP BY break_id
ORDER BY break_id;
