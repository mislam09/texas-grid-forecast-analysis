import { diverging, heatmap, interval } from "../charts.js";
import {
  asTable, formatDay, formatWeekday, h, mw, percent, s, shiftDay, signedMw, table, whole,
} from "../dom.js";
import { hourly } from "./hourly.js";

const SEGMENTS = {
  year: "Year",
  month: "Month",
  clock_hour: "Hour",
  day_type: "Kind of day",
  temperature_band: "Temperature",
  load_band: "Forecast load",
  ramp_band: "Forecast ramp",
};
const NOTES = {
  clock_hour: "Hours are named by their start, in local time.",
  temperature_band: "Bands of daily mean temperature over all loaded years, weighted across five cities by their demand in 2020.",
  load_band: "Bands within each year, by the forecast and not by actual demand. Sorting by actual demand would sort hours by forecast error.",
  ramp_band: "Bands within each year, by the change in the forecast over three hours.",
};
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const clock = (hour) => `${String(hour).padStart(2, "0")}:00`;
const TITLES = {
  month: (value) => MONTHS[value - 1],
  clock_hour: clock,
  day_type: (value) => value[0].toUpperCase() + value.slice(1),
  temperature_band: (value) => value.slice(2),
  load_band: (value) => value.slice(2),
  ramp_band: (value) => value.slice(2),
};
/** Null when the data is too short for an interval. */
const between = ({ low, high }, format) => low === null ? null : `${format(low)} to ${format(high)}`;

const coincided = ({ explanations, temperature_known }) =>
  [...explanations, temperature_known ? [] : "temperature not available"].flat().join("; ") || "nothing on record";

const intervalLine = (text) => text ? [[text, "95% interval"]] : [];

export async function render({ get, scope, meta, parameters, navigate }) {
  const segment = parameters.get("by") in SEGMENTS ? parameters.get("by") : "year";
  const [summary, segments, worst, profile] = await Promise.all([
    get("summary", scope),
    get("accuracy", { ...scope, segment }),
    get("worst-days", scope),
    get("bias-profile"),
  ]);
  if (!summary.overall) {
    return [h("p", { class: "state" }, "No hour in this period has both a forecast and demand. Choose another period.")];
  }
  const day = parameters.get("day") ?? worst[0].operating_day;
  return [
    headline(summary, meta),
    await conditions({ get, scope, segments, segment, navigate }),
    byHour(profile),
    await dayByDay({ get, worst, day, basis: scope.basis, navigate }),
  ];
}

function headline({ overall, peaks, tests }, meta) {
  const [best] = Object.keys(meta.baselines);
  const days = peaks.reduce((total, row) => total + row.days, 0);
  const mean = (field) => peaks.reduce((total, row) => total + row[field] * row.days, 0) / days;
  const figure = (label, value, detail, lead) =>
    h("div", { class: lead ? "lead" : null }, h("dt", {}, label), h("dd", { class: "value" }, value), h("dd", { class: "detail" }, detail));
  const test = tests[best];
  const height = mean("bias");
  const error = between(overall.wape, (value) => percent(value, 2));
  const bias = between(overall.bias, signedMw);
  const skill = overall.skill[best].value;
  const removed = between(overall.skill[best], (value) => percent(value, 0));
  return h("section", {},
    h("dl", { class: "figures" },
      figure("Error, as a share of demand", percent(overall.wape.value, 2),
        `${error ? `95% interval ${error}` : "Less than ten weeks of data is too short for an interval"}. ${mw(overall.mae.value)} on average over ${whole.format(overall.hours)} hours.`, true),
      figure("Bias", signedMw(overall.bias.value), `${bias ? `${bias}. ` : ""}Above zero, the forecast was too high.`),
      figure(`${skill < 0 ? "Worse" : "Better"} than the best baseline by`, percent(Math.abs(skill), 0),
        `${removed ? `${removed} of its error removed.` : skill < 0 ? "Additional error, as a share of the baseline's." : "Share of its error removed."}${test ? ` Diebold-Mariano ${test.statistic.toFixed(1)}.` : ""}`),
      peaks.length ? figure("Hour of the daily peak", `${percent(mean("within_one_hour"), 0)}`,
        `of days within one hour. Height too ${height < 0 ? "low" : "high"} by ${mw(Math.abs(height))} on average.`) : null),
    h("h3", {}, "Compared with simple baselines"),
    h("p", { class: "note" }, "Each baseline uses only demand known by 10:00 on the day before. The forecast is made some time that day; EIA does not record the hour."),
    baselines(overall, meta.baselines));
}

function baselines(overall, names) {
  const rows = [["ERCOT day-ahead forecast", overall.wape.value, "var(--forecast)"],
    ...Object.entries(names).map(([key, label]) => [label, overall.baseline_wape[key], "var(--ink-2)"])];
  const longest = Math.max(...rows.map(([, value]) => value));
  return table([
    ["", ([label]) => label],
    ["Error", ([, value]) => percent(value, 2), true],
    ["", ([, value, color]) => h("td", { style: "width:55%" }, s("svg", { width: "100%", height: 14, "aria-hidden": "true" },
      s("rect", { width: `${(value / longest) * 100}%`, height: 14, rx: 4, fill: color }), s("rect", { width: 5, height: 14, fill: color })))],
  ], rows);
}

async function conditions({ get, scope, segments, segment, navigate }) {
  const holder = h("div", {});
  const describe = h("p", { class: "note" });
  const draw = (chosen, rows) => {
    const title = TITLES[chosen] ?? String;
    const domain = (field, zero) => {
      const values = rows.flatMap(({ [field]: { value, low, high } }) => low === null ? [value] : [low, high]);
      const low = zero ? Math.min(0, ...values) : 0;
      const high = Math.max(0, ...values);
      return [low - (high - low) * 0.03, high + (high - low) * 0.03];
    };
    const [errors, biases] = [domain("wape", false), domain("bias", true)];
    const short = rows.some((row) => row.wape.low === null);
    describe.textContent = [NOTES[chosen], short && "Without a line, the data is too short for an interval: it lies in fewer than six blocks of two weeks."]
      .filter(Boolean).join(" ");
    holder.replaceChildren(table([
      [SEGMENTS[chosen], (row) => title(row.segment)],
      ["Hours", (row) => whole.format(row.hours), true],
      ["Error", (row) => percent(row.wape.value, 2), true],
      ["with 95% interval", (row) => interval(row.wape, errors, { color: "var(--forecast)", reference: 0, text: {
        heading: title(row.segment), lines: [[percent(row.wape.value, 2), "error"], ...intervalLine(between(row.wape, (value) => percent(value, 2))), [mw(row.mae.value), "mean absolute error"]] } })],
      ["Bias", (row) => signedMw(row.bias.value), true],
      ["with 95% interval", (row) => interval(row.bias, biases, { color: "var(--demand)", reference: 0, text: {
        heading: title(row.segment), lines: [[signedMw(row.bias.value), "bias"], ...intervalLine(between(row.bias, signedMw))] } })],
      ["Best baseline", (row) => percent(row.baseline_wape.latest_same_hour, 2), true],
      ["Removed", (row) => row.skill.latest_same_hour ? percent(row.skill.latest_same_hour.value, 0) : "–", true],
    ], rows));
  };
  draw(segment, segments);
  const choose = async (chosen) => {
    navigate({ by: chosen }, { replace: true });
    holder.setAttribute("aria-busy", "true");
    try {
      draw(chosen, await get("accuracy", { ...scope, segment: chosen }));
    } catch (error) {
      if (error.name !== "AbortError") holder.replaceChildren(h("p", { class: "state", role: "alert" }, error.message));
    }
    holder.removeAttribute("aria-busy");
  };
  return h("section", {},
    h("h2", {}, "When it is good and when it is not"),
    h("p", { class: "lede" }, "Intervals come from resampling two-week blocks of days, because errors on neighbouring days are related. They are somewhat too narrow, most of all for short periods."),
    h("fieldset", { class: "choices" }, h("legend", {}, "Break down by"),
      Object.entries(SEGMENTS).map(([value, label]) => h("label", {},
        h("input", { type: "radio", name: "segment", value, checked: value === segment, onchange: () => choose(value) }), h("span", {}, label)))),
    describe, holder);
}

function byHour(profile) {
  const cells = new Map(profile.map((row) => [`${row.year}/${row.clock_hour}`, row]));
  const years = [...new Set(profile.map(({ year }) => year))];
  const limit = 1500;
  const hours = Array.from({ length: 24 }, (_, hour) => hour);
  return h("section", {},
    h("h2", {}, "Bias by hour and year"),
    h("p", { class: "lede" }, "Which hours are regularly too low or too high, and when that changed. Always all years, on the comparable series, without the load shed."),
    h("p", { class: "legend" }, "Too low",
      h("span", { class: "scale", style: `background:linear-gradient(to right in oklab, var(--below), var(--middle), var(--above))` }),
      `Too high. Full color at ${whole.format(limit)} MW.`),
    heatmap("Mean forecast error by year and hour of day", {
      rows: years, columns: hours, columnLabel: clock,
      cell: (year, hour) => {
        const row = cells.get(`${year}/${hour}`);
        return row && {
          color: diverging(row.bias_mw / limit),
          heading: `${year}, hour from ${clock(hour)}`,
          lines: [[signedMw(row.bias_mw), "bias"], [percent(row.wape, 2), "error"]],
        };
      },
    }),
    asTable([["Year", (year) => String(year)], ...hours.map((hour) =>
      [clock(hour), (year) => { const row = cells.get(`${year}/${hour}`); return row ? whole.format(row.bias_mw) : ""; }, true])], years));
}

async function dayByDay({ get, worst, day, basis, navigate }) {
  const panel = h("div", {});
  const list = h("div", {});
  const show = async (chosen) => {
    list.replaceChildren(table([
      ["Day", (row) => h("button", { type: "button", class: "nowrap", onclick: () => open(row.operating_day) }, formatDay(row.operating_day))],
      ["Mean error", (row) => mw(row.mae), true],
      ["Bias", (row) => signedMw(row.bias), true],
      ["Coincided with", coincided, "text"],
    ], worst, (row) => ({ "data-active": row.operating_day === chosen })));
    const hours = await get("hours", { from: shiftDay(chosen, -1), to: shiftDay(chosen, 1), basis });
    panel.replaceChildren(
      h("div", { class: "row-end" },
        h("h3", {}, formatWeekday(chosen)),
        h("span", {}, step(chosen, -1, "Day before"), " ", step(chosen, 1, "Day after"))),
      ...hourly(`Demand and forecast around ${formatDay(chosen)}`, hours));
  };
  const step = (chosen, days, label) => h("button", { type: "button", "data-step": days,
    onclick: () => open(shiftDay(chosen, days), () => panel.querySelector(`[data-step="${days}"]`)) }, label);
  const open = async (chosen, pressed = () => list.querySelector("[data-active] button")) => {
    navigate({ day: chosen }, { replace: true });
    try {
      await show(chosen);
      // The button that was pressed has been replaced, and the focus went with it.
      if (document.activeElement === document.body) pressed()?.focus({ preventScroll: true });
    } catch (error) {
      if (error.name !== "AbortError") panel.replaceChildren(h("p", { class: "state", role: "alert" }, error.message));
    }
  };
  await show(day);
  return h("section", {},
    h("h2", {}, "The largest misses"),
    h("p", { class: "lede" }, "Select a day to see it hour by hour. What coincided with a miss is a lead to follow, not a proven cause."),
    h("div", { class: "split" }, list, panel));
}
