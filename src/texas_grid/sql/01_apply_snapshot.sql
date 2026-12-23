-- Bring one partition from its current state to the state in `incoming`.
-- Runs inside a transaction. Hours that are simply new are not revisions.

INSERT INTO revision
SELECT $partition, $sequence, $seen_at, series, ts, held.value, incoming.value,
       CASE WHEN held.value IS NULL THEN 'filled'
            WHEN incoming.value IS NULL THEN 'withdrawn'
            ELSE 'corrected' END
FROM (SELECT series, ts, value FROM observation WHERE partition = $partition) AS held
LEFT JOIN incoming USING (series, ts)
WHERE held.value IS DISTINCT FROM incoming.value;

DELETE FROM observation
WHERE partition = $partition
  AND NOT EXISTS (
      SELECT 1 FROM incoming
      WHERE incoming.series = observation.series
        AND incoming.ts = observation.ts
        AND incoming.value IS NOT DISTINCT FROM observation.value
  );

INSERT INTO observation
SELECT $partition, series, ts, value
FROM incoming
WHERE NOT EXISTS (
    SELECT 1 FROM observation AS held
    WHERE held.partition = $partition
      AND held.series = incoming.series
      AND held.ts = incoming.ts
);
