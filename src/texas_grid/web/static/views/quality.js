import { calendar, legend, lines } from "../charts.js";
import { formatDay, formatDays, formatHour, h, instant, mw, s, signedMw, table, whole } from "../dom.js";

const COLORS = { fail: "var(--fail)", warn: "var(--warn)", info: "var(--info)", pass: "var(--pass)" };
const NAMES = { fail: "Missing or unusable", warn: "Needs care", info: "For information", pass: "Nothing found" };
const SHAPES = {
  fail: "M4 4l6 6M10 4l-6 6",
  warn: "M7 3.5v4.5M7 10.4v.2",
  info: "M7 6.5V11M7 3.8v.2",
  pass: "M3.8 7.4l2.2 2.2 4.3-5",
};
const series = { demand: "Demand", forecast: "Forecast", net_generation: "Net generation", zones: "Zones", temperature: "Temperature" };

const status = (state) => h("span", { class: "status" },
  s("svg", { viewBox: "0 0 14 14", "aria-hidden": "true" },
    s("circle", { cx: 7, cy: 7, r: 7, fill: COLORS[state] }),
    s("path", { d: SHAPES[state], stroke: state === "fail" ? "#fff" : state === "pass" ? "var(--ink)" : "#191919", "stroke-width": 1.6, fill: "none", "stroke-linecap": "round" })),
  NAMES[state]);

const SHOWN = 60;

export async function render({ get, period, navigate }) {
  const { checks, findings, days, gap, breaks, files, revisions } = await get("quality", period);
  if (!days.length) return [h("p", { class: "state" }, "No data in this period.")];
  return [overview(days, checks, navigate), refused(files), definition(gap, breaks), detail(findings), history(revisions)].filter(Boolean);
}

function overview(days, checks, navigate) {
  const names = new Map(checks.map(({ check_id, name }) => [check_id, name]));
  const counts = Object.groupBy(days, ({ result }) => result);
  return h("section", {},
    h("h2", {}, "State of the data"),
    h("p", { class: "lede" }, `${whole.format(days.length)} days: ${Object.keys(NAMES).filter((state) => counts[state])
      .map((state) => `${whole.format(counts[state].length)} ${NAMES[state].toLowerCase()}`).join(", ")}. Select a day to look at it alone.`),
    legend(Object.entries(NAMES).map(([state, name]) => [name, COLORS[state], true])),
    calendar("Data quality by day", {
      days: days.map((row) => ({ day: row.operating_day, state: row.result, row })),
      color: COLORS,
      describe: ({ day, row }) => [formatDay(day), [
        [`${row.demand_hours} of ${row.hours}`, "hours with demand"],
        [`${row.forecast_hours} of ${row.hours}`, "hours with a forecast"],
        ...(row.checks ?? []).map((check) => ["", names.get(check) ?? check])]],
      onpick: (day) => navigate({ from: day, to: day }),
    }),
    h("h3", {}, "Checks"),
    table([
      ["Check", (row) => row.name],
      ["Result", (row) => status(row.result)],
      ["Findings", (row) => whole.format(row.findings), true],
      ["Hours", (row) => row.hours ? whole.format(row.hours) : "", true],
      ["What is checked", (row) => row.method, "text"],
    ], checks));
}

const cause = ({ is_charging, charging_mw, charging_correlation }) => is_charging
  ? `That is battery charging, ${mw(charging_mw)} on average, with an hourly correlation of ${charging_correlation.toFixed(3)}. The zones and the forecast count it as demand; the reported total does not. ` : "";

function definition(gap, breaks) {
  if (gap.length < 2) return null;
  return h("section", {},
    h("h2", {}, "Do the zones add up to the total?"),
    h("p", { class: "lede" }, "Sum of the eight weather zones minus the reported total, daily mean. A lasting gap means the two count different things. ",
      breaks.map((row) =>
        `From ${formatDays(row.first_day, row.last_day)} the difference averages ${signedMw(row.gap_mw)}. ${cause(row)}On those days the forecast is judged by the zones. `)),
    h("p", { class: "note" }, "Where charging continues and there is no gap, the zones leave it out as well."),
    legend([["Zones minus reported total", "var(--demand)"], ["Battery charging", "var(--forecast)"]]),
    lines("Zones minus reported total, and battery charging", {
      series: [
        { name: "battery charging", color: "var(--forecast)", points: gap.map((row) => [instant(row.operating_day), row.charging_mw]) },
        { name: "zones minus total", color: "var(--demand)", points: gap.map((row) => [instant(row.operating_day), row.gap_mw]) },
      ],
      format: mw, time: true, zero: true, height: 220, heading: (time) => formatDay(new Date(time).toISOString().slice(0, 10)),
    }));
}

function detail(findings) {
  const holder = h("div", {});
  const draw = (count) => holder.replaceChildren(table([
    ["What", (row) => row.title],
    ["Severity", (row) => status(row.severity)],
    ["Series", (row) => series[row.series] ?? row.series],
    ["From, UTC", (row) => formatHour(row.first_hour)],
    ["Hours", (row) => whole.format(row.hours), true],
    ["Largest", (row) => row.largest_mw === null ? "" : signedMw(row.largest_mw), true],
  ], findings.slice(0, count)),
  findings.length > count ? h("p", {}, h("button", { type: "button", onclick: () => draw(findings.length) },
    `Show all ${whole.format(findings.length)}`)) : "");
  if (findings.length) draw(SHOWN); else holder.append(h("p", { class: "state" }, "No finding in this period."));
  return h("section", {}, h("h2", {}, "Findings"), holder);
}

const refused = (files) => files.length ? h("section", {},
  h("h2", {}, "Files that need attention"),
  h("p", { class: "lede" }, "The newest version of each file listed here was refused or has new columns. After a refusal the earlier values stay in use."),
  table([
    ["File", (row) => row.partition],
    ["Version", (row) => whole.format(row.sequence), true],
    ["Result", (row) => row.effect === "blocked" ? "Refused" : "Loaded"],
    ["Reason", (row) => row.detail, "text"],
  ], files)) : null;

const history = (revisions) => h("section", {},
  h("h2", {}, "Revised by the source"),
  h("p", { class: "lede" }, "EIA and NOAA replace files in place. When a value already loaded changes, the old value is kept. History starts with your first run and covers all periods."),
  revisions.length ? table([
    ["Seen", (row) => formatDay(row.seen_at.slice(0, 10))],
    ["File", (row) => row.partition],
    ["Series", (row) => row.series],
    ["Change", (row) => row.kind],
    ["Values", (row) => whole.format(row.cells), true],
    ["First hour, UTC", (row) => formatHour(row.first_hour)],
    ["Largest change", (row) => row.largest_change === null ? "" : whole.format(row.largest_change), true],
  ], revisions) : h("p", { class: "note" }, "No value has changed since the first load."));
