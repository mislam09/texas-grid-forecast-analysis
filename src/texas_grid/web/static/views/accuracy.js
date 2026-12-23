import { diverging, heatmap, interval, legend, lines } from "../charts.js";
import {
  asTable, formatDay, formatHour, formatWeekday, gw, gwAxis, h, instant, mw, percent, s, shiftDay, signedMw, table, whole,
} from "../dom.js";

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
  temperature_band: "Bands of daily mean temperature over all years, weighted across five cities by demand.",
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
const between = ({ low, high }, format) => `${format(low)} to ${format(high)}`;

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
    await dayByDay({ get, worst, day, navigate }),
  ];
}

function headline({ overall, peaks, tests }, meta) {
  const [best] = Object.keys(meta.baselines);
  const days = peaks.reduce((total, row) => total + row.days, 0);
  const mean = (field) => peaks.reduce((total, row) => total + row[field] * row.days, 0) / days;
  const figure = (label, value, detail, lead) =>
    h("div", { class: lead ? "lead" : null }, h("dt", {}, label), h("dd", { class: "value" }, value), h("dd", { class: "detail" }, detail));
  const test = tests[best];
  return h("section", {},
    h("dl", { class: "figures" },
      figure("Error, as a share of demand", percent(overall.wape.value, 2),
        `95% interval ${between(overall.wape, (value) => percent(value, 2))}. ${mw(overall.mae.value)} on average over ${whole.format(overall.hours)} hours.`, true),
      figure("Bias", signedMw(overall.bias.value), `${between(overall.bias, signedMw)}. Above zero, the forecast was too high.`),
      figure("Better than the best baseline by", percent(overall.skill[best].value, 0),
        `${between(overall.skill[best], (value) => percent(value, 0))} of its error removed.${test ? ` Diebold-Mariano ${test.statistic.toFixed(1)}.` : ""}`),
      peaks.length ? figure("Hour of the daily peak", `${percent(mean("within_one_hour"), 0)}`,
        `of days within one hour. Height too high by ${mw(mean("bias"))} on average.`) : null),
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
      const values = rows.flatMap((row) => [row[field].low, row[field].high]);
      const low = zero ? Math.min(0, ...values) : 0;
      const high = Math.max(0, ...values);
      return [low - (high - low) * 0.03, high + (high - low) * 0.03];
    };
    const [errors, biases] = [domain("wape", false), domain("bias", true)];
    describe.textContent = NOTES[chosen] ?? "";
    holder.replaceChildren(table([
      [SEGMENTS[chosen], (row) => title(row.segment)],
      ["Hours", (row) => whole.format(row.hours), true],
      ["Error", (row) => percent(row.wape.value, 2), true],
      ["with 95% interval", (row) => interval(row.wape, errors, { color: "var(--forecast)", reference: 0, text: {
        heading: title(row.segment), lines: [[percent(row.wape.value, 2), "error"], [between(row.wape, (value) => percent(value, 2)), "95% interval"], [mw(row.mae.value), "mean absolute error"]] } })],
      ["Bias", (row) => signedMw(row.bias.value), true],
      ["with 95% interval", (row) => interval(row.bias, biases, { color: "var(--demand)", reference: 0, text: {
        heading: title(row.segment), lines: [[signedMw(row.bias.value), "bias"], [between(row.bias, signedMw), "95% interval"]] } })],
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
    h("p", { class: "lede" }, "Intervals come from resampling two-week blocks of days, because errors on neighbouring days are related."),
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
    h("p", { class: "lede" }, "The forecast tends to be too low before dawn and too high in the afternoon. All years, on the comparable series, without the load shed."),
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

async function dayByDay({ get, worst, day, navigate }) {
  const panel = h("div", {});
  const list = h("div", {});
  const show = async (chosen) => {
    list.replaceChildren(table([
      ["Day", (row) => h("button", { type: "button", onclick: () => open(row.operating_day) }, formatDay(row.operating_day))],
      ["Mean error", (row) => mw(row.mae), true],
      ["Bias", (row) => signedMw(row.bias), true],
      ["Coincided with", (row) => row.explanations.join(", ") || "nothing on record"],
    ], worst, (row) => ({ "data-active": row.operating_day === chosen })));
    const hours = await get("hours", { from: shiftDay(chosen, -1), to: shiftDay(chosen, 1) });
    const points = (field) => hours.map((row) => [instant(row.utc_end), row[field]]);
    const local = new Map(hours.map((row) => [instant(row.utc_end), row.local_end]));
    const days = [...new Set(hours.map((row) => row.operating_day))];
    const series = [
      { name: "Demand", color: "var(--demand)", points: points("demand") },
      { name: "Day-ahead forecast", color: "var(--forecast)", points: points("forecast") },
      { name: "Usual for the season", color: "var(--usual)", points: points("expected") },
    ];
    panel.replaceChildren(
      h("div", { class: "row-end" },
        h("h3", {}, formatWeekday(chosen)),
        h("span", {},
          h("button", { type: "button", onclick: () => open(shiftDay(chosen, -1)) }, "Day before"), " ",
          h("button", { type: "button", onclick: () => open(shiftDay(chosen, 1)) }, "Day after"))),
      legend(series.map(({ name, color }) => [name, color])),
      lines(`Demand and forecast around ${formatDay(chosen)}`, {
        series, format: gw, axis: gwAxis, heading: (time) => `Hour ending ${formatHour(local.get(time))}`,
        xTicks: days.map((each) => {
          const own = hours.filter((row) => row.operating_day === each);
          return [instant(own[Math.floor(own.length / 2)].utc_end), formatDay(each).slice(0, -5)];
        }),
      }),
      asTable([
        ["Hour ending", (row) => formatHour(row.local_end)],
        ["Demand", (row) => row.demand === null ? row.demand_status : mw(row.demand), true],
        ["Forecast", (row) => row.forecast === null ? "missing" : mw(row.forecast), true],
        ["Usual", (row) => row.expected === null ? "" : mw(row.expected), true],
      ], hours));
  };
  const open = async (chosen) => {
    navigate({ day: chosen }, { replace: true });
    try {
      await show(chosen);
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
