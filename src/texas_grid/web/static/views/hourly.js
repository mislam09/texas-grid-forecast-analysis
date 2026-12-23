import { legend, lines } from "../charts.js";
import { asTable, formatDay, formatDays, formatHour, gw, gwAxis, h, instant, mw } from "../dom.js";

const SERIES = [
  ["demand", "Demand", "var(--demand)"],
  ["forecast", "Day-ahead forecast", "var(--forecast)"],
  ["expected", "Usual for the season", "var(--usual)"],
];

/** Labels stand at noon, local time, so that each one is inside its own day. */
function dayTicks(hours) {
  const days = [...Map.groupBy(hours, (row) => row.operating_day)];
  return days.map(([day, own]) =>
    [instant(own[Math.floor((own.length - 1) / 2)].utc_end), formatDay(day).slice(0, -5)]);
}

function zones(hours) {
  const days = hours.filter(({ from_zones }) => from_zones).map(({ operating_day }) => operating_day);
  if (!days.length) return null;
  const [first, last] = [days[0], days.at(-1)];
  return h("p", { class: "note" },
    `${first === last ? "On" : "From"} ${formatDays(first, last)} demand is the sum of ERCOT's weather zones, as in the scores. The reported total did not count the same load as the forecast then.`);
}

/** Demand, forecast and usual demand by hour, with legend and table. */
export function hourly(label, hours, options = {}) {
  if (!hours.some((row) => row.demand !== null || row.forecast !== null)) {
    return [h("p", { class: "state" }, "There is no demand and no forecast for these days.")];
  }
  const known = SERIES.filter(([field]) => hours.some((row) => row[field] !== null));
  const local = new Map(hours.map((row) => [instant(row.utc_end), row.local_end]));
  return [
    legend(known.map(([, name, color]) => [name, color])),
    lines(label, {
      series: known.map(([field, name, color]) =>
        ({ name, color, points: hours.map((row) => [instant(row.utc_end), row[field]]) })),
      format: gw,
      axis: gwAxis,
      heading: (time) => `Hour ending ${formatHour(local.get(time))}`,
      xTicks: dayTicks(hours),
      ...options,
    }),
    zones(hours),
    asTable([
      ["Hour ending", (row) => formatHour(row.local_end)],
      ["Demand", (row) => row.demand === null ? row.demand_status : mw(row.demand), true],
      ["Forecast", (row) => row.forecast === null ? "missing" : mw(row.forecast), true],
      known.some(([field]) => field === "expected") && ["Usual", (row) => row.expected === null ? "" : mw(row.expected), true],
    ].filter(Boolean), hours),
  ].filter(Boolean);
}
