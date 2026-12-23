import { dumbbells, legend, lines, sequential } from "../charts.js";
import { asTable, gw, gwAxis, h, mw, percent, whole } from "../dom.js";

export const ignoresPeriod = true;

const MEASURES = [
  ["peak", "Highest hour", "var(--forecast)"],
  ["mean", "Daily mean", "var(--demand)"],
  ["low", "Lowest hour", "var(--usual)"],
];
const ZONES = {
  COAS: "Coast (Houston)", EAST: "East", FWES: "Far West", NCEN: "North Central (Dallas)",
  NRTH: "North", SCEN: "South Central (Austin)", SOUT: "South", WEST: "West",
};
const clock = (hour) => `${String(hour).padStart(2, "0")}:00`;

export async function render({ get }) {
  const { trend_year: years, ramp_year: ramps, summer_profile: profile, zone_year: zones } = await get("trends");
  const sections = [
    new Set(years.map(({ year }) => year)).size > 1 ? growth(years) : null,
    ramps.filter((row) => row.charging_counted).length > 1 ? netLoad(ramps, profile) : null,
    zones.length ? byZone(zones) : null,
  ].filter(Boolean);
  return sections.length ? sections
    : [h("p", { class: "state" }, "Trends compare years, and there are not two complete ones yet. 'texas-grid run' fetches all years.")];
}

const CHARGING = "Battery charging counts as demand here, because only that definition holds in all years. EIA has reported charging separately since 23 October 2024.";

function growth(rows) {
  const of = (measure, counted = true) => rows
    .filter((row) => row.measure === measure && row.charging_counted === counted)
    .toSorted((a, b) => a.year - b.year);
  const series = MEASURES.map(([measure, name, color]) => ({
    name, color,
    points: of(measure).map((row) => [row.year, row.normal_mw]),
    band: of(measure).map((row) => [row.year, row.normal_low, row.normal_high]),
    endLabel: name,
  }));
  const change = (measure, counted) =>
    `${Math.round((of(measure, counted).at(-1).normal_mw / of(measure)[0].normal_mw - 1) * 100)}%`;
  const means = of("mean");
  const without = new Map(of("mean", false).map((row) => [row.year, row.normal_mw]));
  return h("section", {},
    h("h2", {}, "Growth at constant weather"),
    h("p", { class: "lede" }, `With the weather held constant, the lowest hour of the day grew ${change("low")} from ${means[0].year} to ${means.at(-1).year}, the daily mean ${change("mean")} and the highest hour ${change("peak")}. Bands are 95% intervals.`),
    lines("Demand at constant weather by year", {
      series, format: gw, axis: gwAxis, heading: String, height: 320, endRoom: 90,
    }),
    asTable([
      ["Year", (row) => String(row.year)],
      ["Observed mean", (row) => mw(row.observed_mw), true],
      ["At constant weather", (row) => mw(row.normal_mw), true],
      ["95% interval", (row) => `${whole.format(row.normal_low)} to ${whole.format(row.normal_high)}`, true],
      ["Without battery charging", (row) => without.has(row.year) ? mw(without.get(row.year)) : "", true],
      ["Working day, no heating or cooling", (row) => mw(row.base_mw), true],
      ["Per extra °C at 30 °C", (row) => mw(row.cooling_mw_per_c), true],
      ["Per °C colder at 4 °C", (row) => mw(row.heating_mw_per_c), true],
      ["Variance explained", (row) => percent(row.explained, 0), true],
    ], means),
    h("p", { class: "note" }, `Each year gets its own response to temperature, applied to the weather of all days since 2016. ${CHARGING}${
      without.has(means.at(-1).year) ? ` Without it, growth to ${means.at(-1).year} is ${change("low", false)}, ${change("mean", false)} and ${change("peak", false)}.` : ""}`));
}

function netLoad(rows, profile) {
  const ramps = rows.filter((row) => row.charging_counted);
  const without = new Map(rows.filter((row) => !row.charging_counted).map((row) => [row.year, row]));
  const years = [...new Set(profile.map(({ year }) => year))].toSorted();
  const share = (index) => (years.length > 1 ? index / (years.length - 1) : 1);
  const curves = years.map((year, index) => ({
    name: String(year), color: sequential(share(index)),
    points: profile.filter((row) => row.year === year).toSorted((a, b) => a.clock_hour - b.clock_hour).map((row) => [row.clock_hour, row.net_load]),
  }));
  const [first, last] = [ramps[0], ramps.at(-1)];
  return h("section", {},
    h("h2", {}, "How steeply the rest of the fleet has to rise"),
    h("p", { class: "lede" }, `Net load is demand minus solar and wind. Its largest three-hour rise on a typical day went from ${gw(first.net_ramp_median)} in ${first.year} to ${gw(last.net_ramp_median)} in ${last.year}. The same rise in demand went from ${gw(first.demand_ramp_median)} to ${gw(last.demand_ramp_median)}. The rise in net load now ends between 18:00 and 22:00 on ${percent(last.evening_share, 0)} of days, up from ${percent(first.evening_share, 0)}.`),
    h("div", { class: "split" },
      h("div", {}, h("h3", {}, "Largest three-hour rise, median day"),
        legend([["Net load", "var(--forecast)"], ["Demand", "var(--demand)"]]),
        lines("Median daily three-hour rise by year", {
          format: gw, axis: gwAxis, heading: String, zero: true, series: [
            { name: "Net load", color: "var(--forecast)", points: ramps.map((row) => [row.year, row.net_ramp_median]) },
            { name: "Demand", color: "var(--demand)", points: ramps.map((row) => [row.year, row.demand_ramp_median]) },
          ],
        })),
      years.length ? h("div", {}, h("h3", {}, "Average summer day, net load"),
        legend(curves.map(({ name, color }) => [name, color])),
        lines("Net load by hour of day in summer, one line per year", {
          format: gw, axis: gwAxis, series: curves, heading: (hour) => `Hour from ${clock(hour)}, June to September`,
          xTicks: [0, 4, 8, 12, 16, 20].map((hour) => [hour, clock(hour)]),
        })) : null),
    asTable([
      ["Year", (row) => String(row.year)],
      ["Demand, median", (row) => mw(row.demand_ramp_median), true],
      ["Demand, 95th percentile", (row) => mw(row.demand_ramp_p95), true],
      ["Net load, median", (row) => mw(row.net_ramp_median), true],
      ["Net load, 95th percentile", (row) => mw(row.net_ramp_p95), true],
      ["Net load, largest", (row) => mw(row.net_ramp_max), true],
      ["Ends 18:00 to 22:00", (row) => percent(row.evening_share, 0), true],
      ["Net load without charging, median", (row) => without.has(row.year) ? mw(without.get(row.year).net_ramp_median) : "", true],
    ], ramps),
    h("p", { class: "note" }, `${CHARGING}${without.has(last.year)
      ? ` Without it, the rise in ${last.year} is ${gw(without.get(last.year).net_ramp_median)} in net load and ${gw(without.get(last.year).demand_ramp_median)} in demand. Batteries that begin to charge in the morning add to the rise in demand, and what they take at midday makes the low in net load less deep.` : ""}`));
}

function byZone(rows) {
  const years = [...new Set(rows.map(({ year }) => year))].toSorted();
  const value = (zone, year) => rows.find((row) => row.zone === zone && row.year === year)?.mean_mw;
  const [first, last] = [years[0], years.at(-1)];
  const pairs = Object.entries(ZONES)
    .map(([zone, name]) => ({ zone, name, from: value(zone, first), to: value(zone, last) }))
    .filter(({ from, to }) => from !== undefined && to !== undefined)
    .toSorted((a, b) => (b.to - b.from) - (a.to - a.from));
  if (!pairs.length || first === last) return null;
  const total = pairs.reduce((sum, { from, to }) => sum + to - from, 0);
  const [top] = pairs;
  return h("section", {},
    h("h2", {}, `Where demand grew, ${first} to ${last}`),
    h("p", { class: "lede" }, `${top.name} added the most: ${gw(top.to - top.from)}, or ${percent((top.to - top.from) / total, 0)} of the total. Mean demand over the part of the year that all years have. Not adjusted for weather, and without battery charging from 15 December 2025, when the zones stopped counting it.`),
    dumbbells(`Mean demand by weather zone, ${first} and ${last}`, { rows: pairs, format: gw, axis: gwAxis, names: [String(first), String(last)] }),
    legend([[String(first), "var(--ink-2)", true], [String(last), "var(--demand)", true]]),
    asTable([["Zone", ([, name]) => name], ...years.map((year) => [String(year), ([zone]) => { const known = value(zone, year); return known === undefined ? "" : mw(known); }, true])],
      Object.entries(ZONES)));
}
