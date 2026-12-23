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
