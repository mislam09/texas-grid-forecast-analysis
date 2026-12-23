-- One row per series and time. `ts` is the UTC end of the hour for EIA series and the calendar
-- date for station series. A NULL value is an hour the source lists but leaves blank.
CREATE TABLE IF NOT EXISTS observation (
    partition VARCHAR NOT NULL,
    series    VARCHAR NOT NULL,
    ts        TIMESTAMP NOT NULL,
    value     DOUBLE
);

-- Every change the source made to a value it had already published.
CREATE TABLE IF NOT EXISTS revision (
    partition VARCHAR NOT NULL,
    sequence  INTEGER NOT NULL,
    seen_at   TIMESTAMP NOT NULL,
    series    VARCHAR NOT NULL,
    ts        TIMESTAMP NOT NULL,
    old_value DOUBLE,
    new_value DOUBLE,
    kind      VARCHAR NOT NULL CHECK (kind IN ('corrected', 'filled', 'withdrawn'))
);

CREATE TABLE IF NOT EXISTS quarantine (
    partition VARCHAR NOT NULL,
    sequence  INTEGER NOT NULL,
    line      INTEGER NOT NULL,
    reason    VARCHAR NOT NULL,
    series    VARCHAR,
    ts        TIMESTAMP,
    raw       VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS loaded_snapshot (
    partition    VARCHAR NOT NULL,
    sequence     INTEGER NOT NULL,
    sha256       VARCHAR NOT NULL,
    layout       VARCHAR NOT NULL,
    observations INTEGER NOT NULL,
    PRIMARY KEY (partition, sequence)
);

-- The version of the program that parsed the slice. A slice parsed by another one is loaded again.
ALTER TABLE loaded_snapshot ADD COLUMN IF NOT EXISTS code VARCHAR;

CREATE TABLE IF NOT EXISTS drift (
    partition VARCHAR NOT NULL,
    sequence  INTEGER NOT NULL,
    effect    VARCHAR NOT NULL CHECK (effect IN ('loaded', 'blocked')),
    detail    VARCHAR NOT NULL,
    PRIMARY KEY (partition, sequence)
);

CREATE TABLE IF NOT EXISTS pipeline_run (
    run_id     VARCHAR PRIMARY KEY,
    started_at TIMESTAMP NOT NULL,
    ended_at   TIMESTAMP,
    status     VARCHAR NOT NULL CHECK (status IN ('running', 'succeeded', 'partial', 'failed'))
);

CREATE TABLE IF NOT EXISTS pipeline_step (
    run_id      VARCHAR NOT NULL,
    step        VARCHAR NOT NULL,
    status      VARCHAR NOT NULL CHECK (status IN ('succeeded', 'skipped', 'partial', 'failed')),
    fingerprint VARCHAR,
    seconds     DOUBLE NOT NULL,
    detail      VARCHAR NOT NULL,
    PRIMARY KEY (run_id, step)
);
