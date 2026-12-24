import { stems } from "../charts.js";
import {
  formatDay, formatDays, h, instant, mw, shiftDay, signedMw, table, whole,
} from "../dom.js";
import { hourly } from "./hourly.js";

const amount = (value) => `${value > 0 ? "+" : ""}${value.toFixed(0)}%`;
const energy = (value) => `${value > 0 ? "+" : ""}${whole.format(value)} GWh`;
const provisional = "may still change";
const causes = ({ candidates, temperature_known }) =>
  [...candidates.map(({ kind }) => kind), temperature_known ? [] : "temperature not available"].flat().join(", ") || "none on record";

export async function render({ get, period, meta, parameters, navigate }) {
  const [events, days] = await Promise.all([get("events", period), get("unexplained-days", period)]);
  const largest = events.toSorted((a, b) => Math.abs(b.deviation_gwh) - Math.abs(a.deviation_gwh));
  const linked = parameters.get("event");
  const found = linked && find(events, linked);
  const chosen = found ?? largest[0];
  return [
    h("section", {},
      h("h2", {}, "Unusual demand"),
      h("p", { class: "lede" }, "Eight or more hours in which demand was at least three robust standard deviations from what the same hour normally shows within a few weeks. This looks back with full knowledge; it is not a forecast."),
      meta.first_day > meta.collection_start ? h("p", { class: "note" },
        `Only data from ${formatDay(meta.first_day)} is loaded. The normal spread of demand is judged by these years alone, so the events differ from those of a full run.`) : null,
      events.length ? overview(events, chosen, navigate) : h("p", { class: "state" }, "No event in this period."),
      linked && !found ? h("p", { class: "note", role: "alert" }, missing(linked, events.length)) : null),
    events.length ? await detail(get, chosen) : null,
    events.length ? h("section", {}, h("h2", {}, "All events in the period"), listing(largest, chosen, navigate)) : null,
    unexplained(days),
  ].filter(Boolean);
}

const EVENT = /^(high|low)-(\d{4}-\d{2}-\d{2})T(\d{2})$/;

/** A revision can move the first hour of an event, and with it the name. Unusual hours up to twelve
 * hours apart belong together, so an event that close to the linked hour is the same one. */
function find(events, linked) {
  const [, direction, day, hour] = linked.match(EVENT) ?? [];
  const time = instant(`${day}T${hour}:00:00`);
  const reach = 12 * 3_600_000;
  return events.find(({ event_id }) => event_id === linked) ?? events.find((event) => event.direction === direction
    && time >= instant(event.first_hour) - reach && time <= instant(event.last_hour) + reach);
}

function missing(linked, others) {
  const [, direction, day] = linked.match(EVENT) ?? [];
  const event = day ? `The event in this link, ${direction} demand from ${formatDay(day)},` : "The event in this link";
  return `${event} is not among the results for this period. Later days may have changed what is usual, or its hours may have been revised.${
    others ? " The largest event is shown instead." : ""}`;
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
  const fact = (label, value) => h("div", {}, h("dt", {}, label), h("dd", {}, value));
  return h("section", {},
    h("h2", { id: "event", tabindex: -1 }, formatDays(event.first_day, event.last_day)),
    event.provisional ? h("p", { class: "note" },
      "This event may still change or disappear. What is usual is judged by days up to five weeks before and after, and not all of the days after are known yet.") : null,
    h("div", { class: "split" },
      h("div", {}, h("h3", {}, "Measured"),
        h("dl", { class: "facts" },
          fact("Against usual", amount(event.deviation_percent)),
          fact("Energy", energy(event.deviation_gwh)),
          fact("Largest hour", signedMw(event.largest_mw)),
          fact("Already in the forecast", event.anticipated_percent === null ? "not known" : `${event.anticipated_percent.toFixed(0)}%`),
          fact("Mean forecast error", event.forecast_error_mw === null ? "not known" : signedMw(event.forecast_error_mw)),
          fact("Unusual hours", String(event.unusual_hours))),
        event.curtailed_hours ? h("p", { class: "note" },
          `Demand was cut by order in ${event.curtailed_hours} of these hours. Without the cut it would have been higher.`) : null),
      h("div", {}, h("h3", {}, "Possible causes"),
        event.candidates.length
          ? h("ul", { class: "candidates" }, event.candidates.map(({ evidence, source_url }) =>
            h("li", {}, evidence, source_url ? [" ", h("a", { href: source_url, rel: "noreferrer" }, "Source")] : null)))
          : h("p", { class: "note" }, `Nothing on record coincided: no holiday, ${event.temperature_known ? "no notable temperature, " : ""}no listed event and no data problem.`),
        event.temperature_known ? null : h("p", { class: "note" },
          "Temperature is not available for every day of this event, so it is not ruled out. NOAA publishes it with a delay of some weeks."))),
    ...hourly(`Demand during the event of ${formatDays(event.first_day, event.last_day)}`, hours, {
      height: 300,
      shades: [{ from: instant(event.first_hour) - 3_600_000, to: instant(event.last_hour), label: "Event" }],
    }));
}

const listing = (events, chosen, navigate) => table([
  ["Days", (event) => [h("button", { type: "button", onclick: () => navigate({ event: event.event_id }) }, formatDays(event.first_day, event.last_day)),
    event.provisional ? h("div", { class: "note" }, provisional) : null], "days"],
  ["Against usual", (event) => amount(event.deviation_percent), true],
  ["Energy", (event) => energy(event.deviation_gwh), true],
  ["Already in the forecast", (event) => event.anticipated_percent === null ? "" : `${event.anticipated_percent.toFixed(0)}%`, true],
  ["Possible causes", causes, "text"],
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
    ["Possible causes", (row) => row.candidates.join(", ") || "none on record", "text"],
  ], days) : h("p", { class: "state" }, "No such day in this period."));
