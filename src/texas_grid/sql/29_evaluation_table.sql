CREATE OR REPLACE TABLE evaluation_hour (
    basis               VARCHAR,
    cutoff_hour         INTEGER,
    utc_end             TIMESTAMP,
    operating_day       DATE,
    actual              DOUBLE,
    forecast            DOUBLE,
    same_hour_last_week DOUBLE,
    latest_same_hour    DOUBLE,
    last_week_scaled    DOUBLE,
    latest_input        TIMESTAMP,
    cutoff_utc          TIMESTAMP,
    curtailed           BOOLEAN
);
