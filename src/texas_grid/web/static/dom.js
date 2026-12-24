const SVG = "http://www.w3.org/2000/svg";

function build(element, attributes, children) {
  for (const [name, value] of Object.entries(attributes ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (name === "style") element.style.cssText = value;
    else element.setAttribute(name, value === true ? "" : value);
  }
  element.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined));
  return element;
}

/** Text is always added as text nodes, never parsed as HTML. */
export const h = (tag, attributes, ...children) =>
  build(document.createElement(tag), attributes, children);
export const s = (tag, attributes, ...children) =>
  build(document.createElementNS(SVG, tag), attributes, children);

export const whole = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const signed = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0, signDisplay: "exceptZero" });
export const mw = (value) => `${whole.format(value)} MW`;
export const signedMw = (value) => `${signed.format(value)} MW`;
export const gw = (value) => `${(value / 1000).toFixed(1)} GW`;
export const gwAxis = (value) => `${value / 1000} GW`;
export const percent = (value, digits = 1) => `${(value * 100).toFixed(digits)}%`;

const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

/** API times carry no zone. Reading them as UTC keeps the clock time as written. */
export const instant = (text) => Date.parse(text.length > 10 ? `${text}Z` : text);
export const formatDay = (text) => day.format(instant(text));
export const formatWeekday = (value) => weekday.format(typeof value === "string" ? instant(value) : value);
export const formatDays = (first, last) =>
  first === last ? formatDay(first) : `${formatDay(first)} to ${formatDay(last)}`;
export const formatHour = (value) => {
  const time = new Date(typeof value === "string" ? instant(value) : value);
  return `${weekday.format(time)}, ${String(time.getUTCHours()).padStart(2, "0")}:00`;
};
export const shiftDay = (text, days) =>
  new Date(instant(text) + days * 86_400_000).toISOString().slice(0, 10);

/** `columns`: [heading, row => content, kind]. `kind` is true for numbers, or a class. `props` may give a row attributes. */
export function table(columns, rows, props = () => ({})) {
  return h("div", { class: "scroll" },
    h("table", {},
      h("thead", {}, h("tr", {}, columns.map(([heading, , kind]) =>
        h("th", { scope: "col", class: kind === true ? "number" : kind }, heading)))),
      h("tbody", {}, rows.map((row) =>
        h("tr", props(row), columns.map(([, content, kind]) =>
          content(row)?.tagName === "TD" ? content(row)
            : h("td", { class: kind === true ? "number" : kind }, content(row))))))));
}

export const asTable = (columns, rows) =>
  h("details", {}, h("summary", {}, "Show as table"), table(columns, rows));
