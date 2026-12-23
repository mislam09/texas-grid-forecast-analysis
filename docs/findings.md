# Findings

ERCOT, operating days 1 July 2015 to 21 December 2026. Ranges in brackets are 95% intervals from a block bootstrap over days. They are somewhat too narrow, most of all for single years; the README says by how much.

## Day-ahead forecast

- Weighted absolute error: 2.35% (2.25% to 2.45%) of demand over 97,827 hours. Mean absolute error 1,109 MW.
- Bias: +110 MW (+58 to +167). Positive means the forecast was too high.

| Baseline | Its error | Share of that error the forecast removes | Diebold-Mariano |
| --- | ---: | ---: | ---: |
| Latest known same hour | 6.45% | 63.65% (62.25% to 65.09%) | -36.4 |
| Last week, scaled to recent demand | 8.46% | 72.26% (71.00% to 73.49%) | -33.5 |
| Same hour last week | 8.92% | 73.71% (72.47% to 74.95%) | -28.8 |

## By year

| Year | Error | Bias | Skill | Bias at the daily peak | Peak hour within 1 h |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2015 | 2.43% (1.99% to 2.90%) | +81 MW (-86 to +305) | 62% | +264 MW | 90% |
| 2016 | 2.58% (2.33% to 2.84%) | +63 MW (-53 to +184) | 64% | +379 MW | 87% |
| 2017 | 2.56% (2.32% to 2.89%) | +77 MW (-66 to +246) | 65% | +433 MW | 88% |
| 2018 | 2.31% (2.05% to 2.65%) | +126 MW (-74 to +303) | 69% | +304 MW | 90% |
| 2019 | 2.35% (2.14% to 2.58%) | +107 MW (-83 to +292) | 68% | +103 MW | 90% |
| 2020 | 2.22% (1.99% to 2.47%) | +131 MW (-31 to +310) | 69% | +49 MW | 92% |
| 2021 | 2.59% (2.16% to 3.20%) | +160 MW (-81 to +478) | 60% | +534 MW | 89% |
| 2022 | 2.72% (2.40% to 3.06%) | +112 MW (-140 to +347) | 60% | +620 MW | 89% |
| 2023 | 2.55% (2.26% to 2.86%) | +266 MW (+46 to +450) | 56% | +899 MW | 86% |
| 2024 | 2.17% (1.88% to 2.47%) | +95 MW (-90 to +291) | 62% | +398 MW | 84% |
| 2025 | 2.26% (2.08% to 2.45%) | -56 MW (-207 to +113) | 60% | +377 MW | 87% |
| 2026 | 1.68% (1.46% to 1.90%) | +121 MW (-17 to +286) | 68% | +298 MW | 91% |

## Bias by time of day

| Year | 02:00 to 06:00 | 13:00 to 17:00 |
| --- | ---: | ---: |
| 2015 | -59 MW | +169 MW |
| 2016 | -177 MW | +212 MW |
| 2017 | -199 MW | +285 MW |
| 2018 | -187 MW | +407 MW |
| 2019 | -71 MW | +232 MW |
| 2020 | +80 MW | +55 MW |
| 2021 | -145 MW | +453 MW |
| 2022 | -649 MW | +789 MW |
| 2023 | -451 MW | +978 MW |
| 2024 | -333 MW | +450 MW |
| 2025 | -482 MW | +414 MW |
| 2026 | -244 MW | +414 MW |

## A break in the demand series, not in the forecast

From 23 October 2024 to 14 December 2025 the reported total is on average 725 MW below the sum of the eight zones.

The difference is battery charging. In the same files EIA lists the energy used to charge batteries, 724 MW on average. Hour by hour it has a correlation of 0.997 with the difference over 9,934 hours, and the two are typically 35 MW apart. The zones count charging as demand. The reported total does not.

The difference ended because the zones changed. After 14 December 2025 the reported total still leaves charging out, 1,124 MW on average, and the zones now agree with it to 2 MW.

The error of the forecast shows which of the two it is meant to predict:

| Period | Against | Error | Bias |
| --- | ---: | ---: | ---: |
| The year before | reported total | 2.32% (2.00% to 2.69%) | +122 MW (-86 to +331) |
| During the break | reported total | 2.39% (2.21% to 2.62%) | +609 MW (+467 to +754) |
| During the break | sum of zones | 2.23% (2.06% to 2.40%) | -109 MW (-243 to +29) |
| Since then | reported total | 1.69% (1.50% to 1.90%) | +116 MW (-13 to +266) |
| Since then | with charging added | 2.84% (2.72% to 2.95%) | -1,004 MW (-1,167 to -813) |

During the break the forecast is close to demand with charging, and since then to demand without it. The forecast changed together with the zones.

## Load shed is not forecast error

71 hours from 15 to 17 February 2021 are left out of every score above, because ERCOT had ordered load cut off. With them, the error for 2021 is 2.91% and the bias +312 MW; without them 2.59% and +160 MW.

## Effect of the assumed issue time

Against the strongest baseline, the latest known value for the same clock hour.

| Baseline may use demand up to | Its error | Skill of the forecast |
| --- | ---: | ---: |
| Midnight at the start of the day before | 7.43% | 68.43% (67.12% to 69.61%) |
| 10:00 the day before | 6.45% | 63.65% (62.25% to 65.09%) |
| Midnight | 4.99% | 52.80% (50.95% to 54.51%) |

## Growth at constant weather

Battery charging counts as demand in every year. The last two columns leave it out in 2026, when EIA gives it separately.

| Demand | 2016 | 2026 | Change | 2026 without charging | Change |
| --- | ---: | ---: | ---: | ---: | ---: |
| Lowest hour of the day | 31,963 MW | 49,366 MW (49,047 to 49,653) | +54% | 48,681 MW | +52% |
| Daily mean | 40,679 MW | 58,630 MW (58,353 to 58,933) | +44% | 57,477 MW | +41% |
| Highest hour of the day | 48,901 MW | 67,335 MW (66,974 to 67,891) | +38% | 66,318 MW | +36% |

## Mean demand by weather zone

Over the part of the year that every year has. Not adjusted for weather. From 15 December 2025 the zones leave battery charging out.

| Zone | 2020 | 2026 | Change |
| --- | ---: | ---: | ---: |
| FWES | 3,680 MW | 7,570 MW | +106% |
| NCEN | 13,190 MW | 16,411 MW | +24% |
| COAS | 12,267 MW | 14,808 MW | +21% |
| SCEN | 6,933 MW | 9,461 MW | +36% |
| SOUT | 3,496 MW | 4,753 MW | +36% |
| NRTH | 945 MW | 1,830 MW | +94% |
| WEST | 1,377 MW | 1,817 MW | +32% |
| EAST | 1,628 MW | 1,903 MW | +17% |

## Largest three-hour rise of the day

Net load is demand minus wind and solar. Medians over the days of a year. The last three columns leave battery charging out of demand, for the years in which EIA gives it.

| Year | Demand | Net load | Net load, 95th pct | Net load rise ends 18:00-22:00 | Demand, no charging | Net load, no charging | Ends 18:00-22:00 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2019 | 7,572 MW | 8,558 MW | 13,942 MW | 7% |  |  |  |
| 2020 | 7,450 MW | 8,094 MW | 15,187 MW | 9% |  |  |  |
| 2021 | 6,778 MW | 7,828 MW | 13,542 MW | 18% |  |  |  |
| 2022 | 7,915 MW | 9,436 MW | 16,335 MW | 28% |  |  |  |
| 2023 | 7,155 MW | 9,542 MW | 17,515 MW | 35% |  |  |  |
| 2024 | 7,196 MW | 11,041 MW | 19,431 MW | 56% |  |  |  |
| 2025 | 8,073 MW | 13,006 MW | 22,924 MW | 83% | 7,556 MW | 13,764 MW | 79% |
| 2026 | 9,175 MW | 15,570 MW | 25,516 MW | 95% | 7,285 MW | 16,840 MW | 90% |

## Unusual demand

62 events: 53 of high demand, 47 of them at least 4 °C colder than usual, and 9 of low demand. The largest by energy:

| Days | Energy | Against usual | In the forecast | Candidate causes |
| --- | ---: | ---: | ---: | ---: |
| 2021-02-10 to 2021-02-15 | +2,340 GWh | +53% | 90% | temperature |
| 2025-02-18 to 2025-02-22 | +1,945 GWh | +45% | 99% | temperature |
| 2024-01-14 to 2024-01-17 | +1,929 GWh | +48% | 102% | temperature |
| 2022-12-22 to 2022-12-26 | +1,647 GWh | +43% | 89% | temperature |
| 2026-01-24 to 2026-01-27 | +1,431 GWh | +40% | 115% | temperature, winter storm |
| 2023-01-30 to 2023-02-03 | +1,395 GWh | +35% | 98% | temperature |
| 2017-12-31 to 2018-01-04 | +1,251 GWh | +36% | 99% | temperature |
| 2025-01-19 to 2025-01-22 | +1,222 GWh | +34% | 102% | temperature |
| 2022-02-23 to 2022-02-26 | +1,215 GWh | +34% | 84% | temperature |
| 2017-01-05 to 2017-01-08 | +1,117 GWh | +44% | 84% | temperature |

| Days | Energy | Against usual | In the forecast | Candidate causes |
| --- | ---: | ---: | ---: | ---: |
| 2017-08-26 to 2017-08-29 | -841 GWh | -21% | 76% | storm outages, temperature |
| 2024-07-08 to 2024-07-09 | -407 GWh | -22% | 44% | storm outages |
| 2015-08-20 to 2015-08-21 | -290 GWh | -23% | 48% | temperature |
| 2019-07-24 to 2019-07-25 | -269 GWh | -16% | 100% | temperature |
| 2026-07-15 to 2026-07-15 | -150 GWh | -19% | 74% | none recorded |
| 2024-07-26 to 2024-07-26 | -136 GWh | -18% | 98% | temperature |
| 2024-07-23 to 2024-07-23 | -105 GWh | -17% | 91% | none recorded |
| 2022-03-05 to 2022-03-05 | -61 GWh | -18% | 117% | none recorded |
| 2019-07-26 to 2019-07-26 | -57 GWh | -14% | 110% | none recorded |

## Data quality checks

| Check | Result | Findings | Hours |
| --- | ---: | ---: | ---: |
| Missing hours | fail | 95 | 843 |
| Fuel totals | warn | 19 | 84 |
| Zone totals | warn | 16 | 17 |
| Values filled in by EIA | warn | 9 | 216 |
| Spikes | warn | 5 | 7 |
| Change of definition | warn | 1 | 10,033 |
| Energy balance | warn | 1 | 1 |
| Not yet published | info | 1 | 24 |
| Temperature | info | 1 | 360 |
| Baseline cut-off | pass | 0 | 0 |
| Clock changes | pass | 0 | 0 |
| Files taken over | pass | 0 | 0 |
| Rejected rows and cells | pass | 0 | 0 |
| Shifted forecast | pass | 0 | 0 |
| Stuck values | pass | 0 | 0 |
