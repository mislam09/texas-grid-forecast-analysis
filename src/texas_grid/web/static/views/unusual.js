import { legend, lines, stems } from "../charts.js";
import {
  asTable, formatDay, formatDays, formatHour, gw, gwAxis, h, instant, mw, shiftDay, signedMw, table, whole,
} from "../dom.js";

const amount = (value) => `${value > 0 ? "+" : ""}${value.toFixed(0)}%`;
const energy = (value) => `${value > 0 ? "+" : ""}${whole.format(value)} GWh`;
const causes = ({ candidates }) => candidates.map(({ kind }) => kind).join(", ") || "none on record";

export async function render({ get, period, parameters, navigate }) {
  const [events, days] = await Promise.all([get("events", period), get("unexplained-days", period)]);
  const largest = events.toSorted((a, b) => Math.abs(b.deviation_gwh) - Math.abs(a.deviation_gwh));
  const chosen = events.find(({ event_id }) => String(event_id) === parameters.get("event")) ?? largest[0];
  return [
    h("section", {},
      h("h2", {}, "Unusual demand"),
      h("p", { class: "lede" }, "Eight or more hours in which demand was at least three robust standard deviations from what the same hour normally shows within a few weeks. This looks back with full knowledge; it is not a forecast."),
      events.length ? overview(events, chosen, navigate) : h("p", { class: "state" }, "No event in this period.")),
    events.length ? await detail(get, chosen) : null,
    events.length ? h("section", {}, h("h2", {}, "All events in the period"), listing(largest, chosen, navigate)) : null,
    unexplained(days),
  ].filter(Boolean);
}

const overview = (events, chosen, navigate) => stems("Events by date and size", {
  points: events.map((event) => ({ id: event.event_id, time: instant(event.first_hour), value: event.deviation_percent, event })),
  active: chosen.event_id,
  format: amount,
  describe: ({ event }) => [formatDays(event.first_day, event.last_day), [
    [amount(event.deviation_percent), "against usual"], [energy(event.deviation_gwh), "in total"], ["", causes(event)]]],
  onpick: (id) => navigate({ event: id }),
});

async function detail(get, event) {
  const long = instant(event.last_day) - instant(event.first_day) > 50 * 86_400_000;
  const hours = await get("hours", {
    from: shiftDay(event.first_day, -2), to: long ? shiftDay(event.first_day, 55) : shiftDay(event.last_day, 2),
  });
  const local = new Map(hours.map((row) => [instant(row.utc_end), row.local_end]));
  const points = (field) => hours.map((row) => [instant(row.utc_end), row[field]]);
  const series = [
    { name: "Demand", color: "var(--demand)", points: points("demand") },
    { name: "Day-ahead forecast", color: "var(--forecast)", points: points("forecast") },
    { name: "Usual", color: "var(--usual)", points: points("expected") },
  ];
  const fact = (label, value) => h("div", {}, h("dt", {}, label), h("dd", {}, value));
  return h("section", {},
    h("h2", {}, formatDays(event.first_day, event.last_day)),
    h("div", { class: "split" },
      h("div", {}, h("h3", {}, "Measured"),
        h("dl", { class: "facts" },
          fact("Against usual", amount(event.deviation_percent)),
          fact("Energy", energy(event.deviation_gwh)),
          fact("Largest hour", signedMw(event.largest_mw)),
          fact("Already in the forecast", event.anticipated_percent === null ? "not known" : `${event.anticipated_percent.toFixed(0)}%`),
          fact("Mean forecast error", event.forecast_error_mw === null ? "not known" : signedMw(event.forecast_error_mw)),
          fact("Unusual hours", String(event.unusual_hours)))),
      h("div", {}, h("h3", {}, "Possible causes"),
        event.candidates.length
          ? h("ul", { class: "candidates" }, event.candidates.map(({ evidence, source_url }) =>
            h("li", {}, evidence, source_url ? [" ", h("a", { href: source_url, rel: "noreferrer" }, "Source")] : null)))
          : h("p", { class: "note" }, "Nothing on record coincided: no holiday, no notable temperature, no listed event and no data problem."))),
    legend(series.map(({ name, color }) => [name, color])),
    lines(`Demand during the event of ${formatDays(event.first_day, event.last_day)}`, {
      series, format: gw, axis: gwAxis, time: true, height: 300, heading: (time) => `Hour ending ${formatHour(local.get(time))}`,
      shades: [{ from: instant(event.first_hour) - 3_600_000, to: instant(event.last_hour), label: "Event" }],
    }),
    asTable([
      ["Hour ending", (row) => formatHour(row.local_end)],
      ["Demand", (row) => row.demand === null ? row.demand_status : mw(row.demand), true],
      ["Forecast", (row) => row.forecast === null ? "missing" : mw(row.forecast), true],
      ["Usual", (row) => row.expected === null ? "" : mw(row.expected), true],
    ], hours));
}

const listing = (events, chosen, navigate) => table([
  ["Days", (event) => h("button", { type: "button", onclick: () => navigate({ event: event.event_id }) }, formatDays(event.first_day, event.last_day))],
  ["Against usual", (event) => amount(event.deviation_percent), true],
  ["Energy", (event) => energy(event.deviation_gwh), true],
  ["Already in the forecast", (event) => event.anticipated_percent === null ? "" : `${event.anticipated_percent.toFixed(0)}%`, true],
  ["Possible causes", causes],
], events, (event) => ({ "data-active": event.event_id === chosen.event_id }));

const unexplained = (days) => h("section", {},
  h("h2", {}, "Days that temperature does not explain"),
  h("p", { class: "lede" }, "Most unusual demand is weather. These days stand out after a yearly model of temperature, weekday and holiday has been taken away."),
  days.length ? table([
    ["Day", (row) => formatDay(row.operating_day)],
    ["Mean demand", (row) => mw(row.demand_mean), true],
    ["Model", (row) => mw(row.expected_mw), true],
    ["Difference", (row) => signedMw(row.residual_mw), true],
    ["Share", (row) => amount(row.residual_percent), true],
    ["Temperature", (row) => `${row.tmean.toFixed(0)} °C`, true],
    ["Possible causes", (row) => row.candidates.join(", ") || "none on record"],
  ], days) : h("p", { class: "state" }, "No such day in this period."));
