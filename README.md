# Texas Grid Forecast Analysis

ERCOT, the Texas grid operator, forecasts each hour of tomorrow's demand. This project measures how good that forecast has been since July 2015, under which conditions it fails, and how demand itself has changed. It downloads the public hourly data that ERCOT files with the U.S. Energy Information Administration (EIA), checks it, keeps a history of revisions, and serves the results in a local web application.

It is meant for people who work with ERCOT demand data: analysts, planners, researchers and students who want error figures with a stated method, and who need to know when a "miss" is really a problem in the data.

![Forecast accuracy for all years, with baselines and yearly error intervals](docs/accuracy.png)

## Findings

Operating days 1 July 2015 to 21 December 2026, from files downloaded on 23 December 2026. Brackets are 95% intervals, which are somewhat too narrow (see [Method](#method-and-what-it-assumes)). `texas-grid report` prints all of these; the full output is in [docs/findings.md](docs/findings.md).

- **The forecast is good.** Its error is 2.35% of demand [2.25, 2.45], or 1,109 MW. It removes 64% [62, 65] of the error of the best simple baseline that used only data known by 10:00 the day before. 2026 is the best year, at 1.68%.
- **A small average bias hides a daily pattern.** Overall the forecast is 110 MW too high. In 2022 it was about 650 MW too low from 02:00 to 06:00 and about 790 MW too high from 13:00 to 17:00. It is strongest in 2022 and 2023 and present in every year but 2020.
- **The apparent jump in bias in 2025 is battery charging, counted in one figure and not in the other.** From 23 October 2024 to 14 December 2025 the reported total is on average 725 MW below the sum of ERCOT's own eight weather zones. Hour by hour that gap is the charging energy listed in the same files: correlation 0.997 over 9,934 hours, typically 35 MW apart. The zones and the forecast counted charging as demand, and the total did not. Against the total the forecast looks 609 MW too high [467, 754]. Against the zones it is 109 MW too low [-243, 29], no different from zero. On 15 December 2025 the zones and the forecast dropped charging as well, and the gap closed.
- **Base load grew faster than the peak.** With the weather held constant, the lowest hour of the day grew 54% from 2016 to 2026, the daily mean 44% and the highest hour 38%. Without battery charging it is 52%, 41% and 36%. The Far West zone doubled its mean demand between 2020 and 2026.
- **The net-load ramp nearly doubled and moved to the evening as solar grew.** The largest three-hour rise in net load (demand minus wind and solar) on a median day went from 8.6 GW in 2019 to 15.6 GW in 2026, or to 16.8 GW if battery charging is not counted as demand. It now ends between 18:00 and 22:00 on 95% of days, up from 7%.
- **Most unusual demand comes with cold weather.** Of 62 events of eight hours or more, 47 are high demand on days at least 4 °C colder than usual. In the ten largest the forecast had 84% or more of the deviation. It saw least of the drop during Hurricane Beryl, when many customers lost power: 44%.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and macOS or Linux. No API key is needed.

```sh
git clone https://github.com/mislam09/texas-grid-forecast-analysis
cd texas-grid-forecast-analysis
uv run texas-grid run        # 45 files, half a minute to three minutes
uv run texas-grid serve      # http://127.0.0.1:8000
```

Run the same command again at any time to update. If nothing changed at the source, it stops after asking. After updating the program, run it once before `serve` or `report` (`--offline` is enough): both refuse results that another version wrote. `uv run texas-grid run --since 2024` fetches only recent years. The first nine days or so of the first loaded year are then not scored, because the baselines need earlier data, so the figures of that year differ slightly. Those of later years stay the same, and growth figures hardly change. What counts as unusual demand and as a hot or cold day is then judged by the loaded years alone, so those results differ from a full run.

| Command | Purpose |
| --- | --- |
| `texas-grid run` | Fetch what is new and update the results. `--offline` uses stored files, `--recheck` asks about old files too, `--rebuild` derives every table again, `--accept FILE` loads a file that was refused as too short |
| `texas-grid serve` | Start the application. `--port` changes the port |
| `texas-grid report` | Print the findings as Markdown. `--output FILE` writes them to a file |

Exit codes of `run`: 0 for success, 3 if some files could not be brought up to date and the rest was, 1 for failure. Data goes to `./data`, or to the directory given by `--data` or `TEXAS_GRID_DATA`.

## The application

- **Accuracy**: error, bias and skill for any period, by year, month, hour, kind of day, temperature, load and ramp. The largest misses list what coincided, problems in the data included, and open hour by hour.
- **Unusual demand**: events on a time line. Measurements and possible causes are listed separately, because a coincidence is not a cause.
- **Trends**: growth at constant weather, net-load ramps and growth by zone.
- **Data quality**: the state of every day, the result of every check, and values that the source has revised.

Every view keeps its state in the address, so it can be bookmarked. Most charts have a table of the same values below them.

![Demand, forecast and usual demand around Hurricane Beryl](docs/unusual-demand.png)

## How it works

```
fetch ─ load ─ model ─ quality ─┬─ anomalies ─┬─ publish
                       trends ──┘             │
```

One process runs these steps in order. A step is skipped if neither its input nor its code has changed since it last succeeded. Every run and step is recorded in the warehouse.

**Fetching.** Each file is requested with `If-Modified-Since`. EIA rewrites old files without changing them, so the content is compared by checksum too. Only the ERCOT lines are kept, byte for byte, one compressed file per version. A download that ends early is repeated. A version that arrives whole but lacks more than 72 values of a series that the one before had is refused: the earlier values stay in use, and the run ends as partial and says why. Closed half-years are checked again every 30 days.

**Loading.** Column names changed in July 2018 and July 2024. Each layout is declared by name, and a file that fits none is refused while its earlier values stay in use. Rows with a wrong or repeated timestamp, and values that are not numbers or are out of range, go to a quarantine table with the reason. When a value changes, goes or comes back, the old one is kept as a revision. The first value of an hour that EIA had listed blank is not one. After a change to the program all stored files are parsed again, so an ordinary run gives the same tables as a rebuild. If a stored version of a file is damaged at that point, the values and revisions already loaded for this file stay in use, and the run ends as partial and names it.

**Time.** The key is the hour ending in UTC. Local dates and hours are derived from it, so the days of 23 and 25 hours need no special cases. EIA's own local labels are used only as a cross-check.

**Publishing.** The application reads a separate file that is replaced in one step. An interrupted or failed run leaves the last good results in place, and the next run continues from there.

A [weekly job](.github/workflows/refresh.yml) runs the pipeline against the live sources and keeps the findings as an artifact.

The analysis is SQL, in [`src/texas_grid/sql`](src/texas_grid/sql). Python does the downloads, the parsing, the resampling and the temperature regressions.

## Method, and what it assumes

- **When the forecast was made.** Form EIA-930 asks for "yesterday's hourly day-ahead demand forecast for today" ([instructions](https://www.eia.gov/survey/form/eia_930/instructions.pdf)). So the forecast was made the day before, at an hour nobody records. The baselines here may use demand up to 10:00 Central on that day, when ERCOT's day-ahead market closes. This is an assumption. With midnight at the start of the day the forecast removes 68% of the baseline's error, and with midnight at the end 53%.
- **Same hours for all.** A score counts an hour only if demand, forecast and all baselines have a value. That is 97.5% of the hours with demand.
- **Imputed demand is never used.** EIA fills some gaps in demand with the forecast itself ([method](https://www.eia.gov/electricity/930-content/about.html)). All 216 imputed ERCOT hours are of this kind. Scoring against them would be circular.
- **Which demand.** EIA's instructions ask for energy used to charge storage to be left out of demand and counted as negative generation. The reported total has done so since 23 October 2024, the zones and the forecast since 15 December 2025. The forecast is therefore judged by what it counts itself: the sum of zones between those dates and the reported total otherwise. The application can switch to the reported total throughout, or to the total with charging added back. Unusual demand is always measured by what the forecast counts, so that the two can be compared. ERCOT began to [model batteries as a single device](https://www.ercot.com/news/release/12052025-ercot-goes-live) on 5 December 2025. That may be why the zones and the forecast changed ten days later, but this was not confirmed.
- **Trends count battery charging as demand**, because that is the one definition that holds in all years. Before October 2024 EIA's figures include it and do not show how much it was. Figures without charging are given next to it from 2025 on.
- **Load shed.** 71 hours in February 2021 are left out, because demand was cut by order. A switch includes them.
- **Load and ramp bands use the forecast, not the outcome.** Sorting hours by actual demand would sort them by forecast error.
- **Intervals** come from a bootstrap over blocks of 14 days. Errors on neighbouring days are correlated, and treating hours as independent would give intervals that are far too narrow. The Diebold-Mariano test allows for the same correlation.
- **The intervals are still too narrow.** `uv run python benchmarks/coverage.py` simulates errors that are related like the real ones and counts how often a 95% interval contains the true value: 74 to 79% of the time for ten weeks of data, 84 to 87% for one year and 85 to 90% for all years. With four weeks it would be 55 to 61%, so data in fewer than six blocks, about ten weeks, gets no interval and no test.

## Limits

- The revision history starts with your own first run. EIA does not publish old versions. If an older stored version is damaged and you have no copy, `--rebuild` goes on without it: its revisions are lost, and a later version that was refused as too short may be loaded.
- The data has gaps, for example 1 and 2 July 2018, 10 to 12 November 2018 and 4 to 6 December 2025. They are shown, not filled.
- Since 15 December 2025 EIA gives charging only net of what other batteries discharge in the same hour, so demand with charging is slightly too low from then on. During the break, when both were given, the overlap was 184 MW on average.
- Temperature comes from five airports, weighted by the demand they stood for in 2020. It says nothing about humidity, wind or cloud.
- NOAA publishes temperatures later than EIA publishes demand, by 15 days on 23 December 2026. Until then a recent event is shown with the remark that its temperature is not available.
- Unusual demand is judged by nearby days that count the same load. Next to 15 December 2025 there are too few for the weekends, so 13, 14, 20 and 21 December 2025 have no usual level.
- What is usual is judged by days up to five weeks before and after. Events that ended in the last five weeks are marked as "may still change": with past data cut off at 128 dates, 14 of 34 events from the last two weeks before a cut were gone once later days were known.
- Possible causes come from temperature, holidays, data problems and a short list of [known events](src/texas_grid/reference/known_events.csv) with sources. The list is not complete.
- Growth by zone is not adjusted for weather, and EIA does not give battery charging by zone.
- The limit of 72 values for a file that is too short is a judgement. No real revision by EIA has been seen since this project began on 23 December 2026.
- Fuel data starts in July 2018, so net load does too. Trends use years with at least 330 days of data.
- The server has no login. It listens on this machine only, unless you change `--host`.

## Tests

```sh
uv run pytest
uv run ruff check
```

The tests run without network access. They use a small sample cut from the real files and a local server that can send truncated, unchanged, revised or failing responses. Among other things they change all demand after the cut-off and check that no baseline moves, interrupt a load and resume it, serve a file cut short, change a parsing rule, and compare a rebuild with the incremental result table by table.

## Benchmarks

`uv run python benchmarks/run.py --download`, on 23 December 2026. Apple M6 with 12 cores and 32 GB, macOS 27.2.1, Python 3.13.18, DuckDB 2.0.1. Other work was running at the time (load average 7 to 10), so single results vary. The download depends on the network and the source: earlier the same day it took 84.6 s.

| Ingestion | Time |
| --- | --- |
| Download 45 files, 4 at a time | 8.6 s |
| Parse, check and load 1,960,383 observations | 9.6 s (205,260 per second) |
| Whole pipeline from stored files | 10.7 s |
| Whole pipeline after one file changed | 1.2 s |
| Run with nothing new, without network | 0.02 s |

| Query, 40 times over HTTP | Median | 95th percentile |
| --- | --- | --- |
| Accuracy, all years, with intervals | 43 ms | 47 ms |
| Accuracy by hour of day | 103 ms | 132 ms |
| Accuracy by temperature band | 36 ms | 37 ms |
| Worst days with what coincided | 17 ms | 20 ms |
| Hourly detail, two months | 6 ms | 8 ms |
| Unusual events | 3 ms | 4 ms |
| Data quality, all years | 16 ms | 21 ms |

## Data and licence

Hourly grid data: U.S. Energy Information Administration, [Form EIA-930](https://www.eia.gov/electricity/gridmonitor/). Temperatures: NOAA National Centers for Environmental Information, [Global Historical Climatology Network daily](https://www.ncei.noaa.gov/products/land-based-station/global-historical-climatology-network-daily). Both are works of the U.S. government in the public domain. The sample in `tests/fixtures` is cut from the same files. EIA, NOAA and ERCOT have not reviewed or endorsed this project.

The code is under the [MIT licence](LICENSE).
