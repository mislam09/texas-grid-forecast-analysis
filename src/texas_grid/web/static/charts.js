import { h, s } from "./dom.js";

const MARGIN = { top: 12, right: 16, bottom: 26, left: 66 };

const tip = h("div", { class: "tooltip", hidden: true, role: "status" });
document.body.append(tip);

/** `lines`: [value, label, color]. The value comes first because it is what the reader wants. */
function showTip(x, y, heading, lines) {
  tip.replaceChildren(
    h("p", {}, heading),
    ...lines.map(([value, label, color]) =>
      h("div", {}, color ? h("i", { style: `--key:${color}` }) : null, h("b", {}, value), h("span", {}, label))),
  );
  tip.hidden = false;
  const box = tip.getBoundingClientRect();
  const left = x + 16 + box.width > innerWidth ? x - 16 - box.width : x + 16;
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${Math.min(Math.max(8, y - box.height / 2), innerHeight - box.height - 8)}px`;
}
export const hideTip = () => { tip.hidden = true; };

function niceTicks(low, high, count) {
  const step = 10 ** Math.floor(Math.log10((high - low) / count || 1));
  const factor = [1, 2, 5, 10].find((candidate) => (high - low) / (step * candidate) <= count) ?? 10;
  const size = step * factor;
  const ticks = [];
  for (let tick = Math.ceil(low / size) * size; tick <= high + size * 1e-6; tick += size) {
    ticks.push(Math.abs(tick) < size * 1e-6 ? 0 : tick);
  }
  return ticks;
}

/** Draw again whenever the width changes; a chart is laid out for the space it has. */
function responsive(label, draw) {
  const root = h("div", { class: "chart", role: "group", "aria-label": label });
  let width = 0;
  new ResizeObserver(([entry]) => {
    const next = Math.floor(entry.contentRect.width);
    if (next === width || next === 0) return;
    width = next;
    hideTip();
    root.replaceChildren(draw(width));
  }).observe(root);
  return root;
}

export const legend = (items) =>
  h("ul", { class: "legend" }, items.map(([name, color, box]) =>
    h("li", {}, h("i", { style: `--key:${color}`, class: box ? "box" : null }), name)));

const LABEL_WIDTH = 46;
/** Every label, every second one and so on, whichever fits. */
function thin(ticks, width) {
  const every = Math.ceil((ticks.length * LABEL_WIDTH) / width);
  return ticks.filter((_, index) => index % every === 0);
}

function timeTicks(low, high, width) {
  const days = (high - low) / 86_400_000;
  const room = Math.max(2, Math.floor(width / 90));
  const ticks = [];
  if (days > 800) {
    const first = new Date(low).getUTCFullYear() + 1;
    const step = Math.ceil((new Date(high).getUTCFullYear() - first + 1) / Math.max(2, Math.floor(width / 60)));
    for (let year = first; Date.UTC(year) <= high; year += step) ticks.push([Date.UTC(year), String(year)]);
  } else if (days > 62) {
    const step = [1, 2, 3, 6, 12].find((months) => days / 30 / months <= room) ?? 12;
    const date = new Date(low);
    for (let month = date.getUTCMonth() + 1; ; month += 1) {
      const time = Date.UTC(date.getUTCFullYear(), month);
      if (time > high) break;
      if (month % step === 0) {
        ticks.push([time, new Date(time).toLocaleDateString("en-GB", { month: "short", year: "2-digit", timeZone: "UTC" })]);
      }
    }
  } else {
    const step = Math.max(1, Math.ceil(days / room));
    for (let time = Math.ceil(low / 86_400_000) * 86_400_000; time <= high; time += step * 86_400_000) {
      ticks.push([time, new Date(time).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" })]);
    }
  }
  return ticks;
}

/**
 * Lines over a shared x axis with a crosshair that reads every series at once.
 *
 * `series`: {name, color, points: [[x, y|null]], band: [[x, low, high]], endLabel}. A null breaks
 * the line. `shades`: {from, to, label} marks a stretch of x. Arrow keys move the crosshair.
 */
export function lines(label, { series, height = 280, format, axis = format, heading, time = false, xTicks, zero = false, shades = [], endRoom = 0 }) {
  const all = series.flatMap(({ points, band }) =>
    [...points.map(([, y]) => y), ...(band ?? []).flatMap(([, low, high]) => [low, high])]).filter((y) => y !== null);
  const xs = [...new Set(series.flatMap(({ points }) => points.map(([x]) => x)))].sort((a, b) => a - b);
  if (!all.length) return h("p", { class: "state" }, "No values in this period.");
  const lookup = series.map(({ points }) => new Map(points));
  const low = Math.min(...all);
  const high = Math.max(...all);
  const pad = (high - low) * 0.06 || 1;
  const bounds = [zero ? Math.min(0, low - (low < 0 ? pad : 0)) : low - pad, high + pad];

  return responsive(label, (width) => {
    const right = width - MARGIN.right - endRoom;
    const bottom = height - MARGIN.bottom;
    const span = xs.at(-1) - xs[0] || 1;
    const x = (value) => MARGIN.left + ((value - xs[0]) / span) * (right - MARGIN.left);
    const y = (value) => bottom - ((value - bounds[0]) / (bounds[1] - bounds[0])) * (bottom - MARGIN.top);
    const path = (points) => {
      let open = false;
      return points.map(([px, py]) => {
        if (py === null) { open = false; return ""; }
        const command = `${open ? "L" : "M"}${x(px).toFixed(1)} ${y(py).toFixed(1)}`;
        open = true;
        return command;
      }).join("");
    };
    const cross = s("line", { y1: MARGIN.top, y2: bottom, stroke: "var(--ink-2)", visibility: "hidden" });
    const dots = series.map(({ color }) =>
      s("circle", { r: 4, fill: color, stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" }));
    let index = xs.length - 1;

    const point = (next) => {
      index = Math.min(xs.length - 1, Math.max(0, next));
      const at = xs[index];
      cross.setAttribute("x1", x(at));
      cross.setAttribute("x2", x(at));
      cross.setAttribute("visibility", "visible");
      const readings = [];
      series.forEach(({ name, color }, position) => {
        const value = lookup[position].get(at);
        const known = value !== null && value !== undefined;
        dots[position].setAttribute("visibility", known ? "visible" : "hidden");
        if (known) {
          dots[position].setAttribute("cx", x(at));
          dots[position].setAttribute("cy", y(value));
          readings.push([format(value), name, color]);
        }
      });
      const box = root.getBoundingClientRect();
      showTip(box.left + x(at), box.top + height / 2, heading(at), readings.length ? readings : [["", "No value", null]]);
    };
    const leave = () => {
      hideTip();
      [cross, ...dots].forEach((mark) => mark.setAttribute("visibility", "hidden"));
    };
    const nearest = (event) => {
      const at = xs[0] + ((event.clientX - root.getBoundingClientRect().left - MARGIN.left) / (right - MARGIN.left)) * span;
      let start = 0;
      let end = xs.length - 1;
      while (end - start > 1) {
        const middle = (start + end) >> 1;
        if (xs[middle] < at) start = middle; else end = middle;
      }
      point(at - xs[start] < xs[end] - at ? start : end);
    };
    const keys = { ArrowLeft: -1, ArrowRight: 1, PageUp: -24, PageDown: 24, Home: -Infinity, End: Infinity };

    const root = s("svg", {
      viewBox: `0 0 ${width} ${height}`, height, tabindex: 0, role: "img",
      "aria-label": `${label}. Use the arrow keys to read values.`,
      onpointermove: nearest, onpointerleave: leave, onblur: leave, onfocus: () => point(index),
      onkeydown: (event) => {
        if (!(event.key in keys)) return;
        event.preventDefault();
        point(index + keys[event.key]);
      },
    },
    shades.map(({ from, to, label: text }) => {
      const start = Math.max(x(from), MARGIN.left);
      const end = Math.min(x(to), right);
      return end <= start ? null : s("g", {},
        s("rect", { x: start, y: MARGIN.top, width: end - start, height: bottom - MARGIN.top, fill: "var(--band)" }),
        s("text", { x: start + 6, y: MARGIN.top + 14 }, text));
    }),
    niceTicks(...bounds, Math.floor(height / 55)).map((tick) => s("g", {},
      s("line", { x1: MARGIN.left, x2: right, y1: y(tick), y2: y(tick), stroke: tick === 0 ? "var(--ink-2)" : "var(--grid)" }),
      s("text", { x: MARGIN.left - 8, y: y(tick) + 4, "text-anchor": "end" }, axis(tick)))),
    thin(xTicks ?? (time ? timeTicks(xs[0], xs.at(-1), right - MARGIN.left) : xs.map((value) => [value, String(value)])), right - MARGIN.left)
      .map(([value, text]) => s("text", { x: x(value), y: height - 6, "text-anchor": "middle" }, text)),
    series.map(({ band, color }) => band ? s("path", {
      d: `${path(band.map(([px, lo]) => [px, lo]))}${path(band.toReversed().map(([px, , hi]) => [px, hi])).replace("M", "L")}Z`,
      fill: color, opacity: 0.14,
    }) : null),
    series.map(({ points, color }) => s("path", {
      d: path(points), fill: "none", stroke: color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round",
    })),
    series.map(({ points, endLabel }) => endLabel ? s("text", {
      class: "name", x: right + 8, y: y(points.at(-1)[1]) + 4,
    }, endLabel) : null),
    cross, dots);
    return root;
  });
}

/** A value with its interval, for a table cell. All rows share `domain`. */
export function interval({ value, low, high }, domain, { color, reference = null, text }) {
  const width = 190;
  const height = 30;
  const x = (number) => 8 + ((number - domain[0]) / (domain[1] - domain[0])) * (width - 16);
  const root = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, "aria-hidden": "true" },
    reference === null ? null : s("line", { x1: x(reference), x2: x(reference), y1: 0, y2: height, stroke: "var(--rule)" }),
    low === null ? null : s("line", { x1: x(low), x2: x(high), y1: height / 2, y2: height / 2, stroke: color, "stroke-width": 2, "stroke-linecap": "round", opacity: 0.55 }),
    s("circle", { cx: x(value), cy: height / 2, r: 4.5, fill: color, stroke: "var(--surface)", "stroke-width": 2 }));
  return h("td", {
    class: "plot",
    onpointermove: (event) => showTip(event.clientX, event.clientY, text.heading, text.lines),
    onpointerleave: hideTip,
  }, root);
}

/** Two hues around a gray middle. `strength` runs from -1 to 1. */
export const diverging = (strength) => {
  const share = Math.round(Math.min(1, Math.abs(strength)) * 100);
  return `color-mix(in oklab, var(${strength < 0 ? "--below" : "--above"}) ${share}%, var(--middle))`;
};
export const sequential = (share) =>
  `color-mix(in oklab, var(--ramp-to) ${Math.round(share * 100)}%, var(--ramp-from))`;

/** Grid of cells. `cell(row, column)` returns {color, heading, lines} or null. */
export function heatmap(label, { rows, columns, cell, columnLabel }) {
  const size = 24;
  const left = 46;
  return responsive(label, (width) => {
    const step = (width - left) / columns.length;
    const height = rows.length * size + 22;
    const every = step > 26 ? 1 : step > 14 ? 3 : 6;
    return s("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "img", "aria-label": label },
      rows.map((row, line) => s("text", { x: left - 8, y: line * size + size / 2 + 4, "text-anchor": "end" }, String(row))),
      columns.map((column, position) => position % every === 0
        ? s("text", { x: left + (position + 0.5) * step, y: height - 4, "text-anchor": "middle" }, columnLabel(column)) : null),
      rows.flatMap((row, line) => columns.map((column, position) => {
        const content = cell(row, column);
        return content && s("rect", {
          x: left + position * step + 1, y: line * size + 1, width: step - 2, height: size - 2, rx: 3, fill: content.color,
          onpointermove: (event) => showTip(event.clientX, event.clientY, content.heading, content.lines),
          onpointerleave: hideTip,
        });
      })));
  });
}

/** One strip per year, one column per day, colored by state. Neighbours in the same state merge. */
export function calendar(label, { days, color, describe, onpick }) {
  const years = Map.groupBy(days, ({ day }) => day.slice(0, 4));
  const left = 46;
  const size = 20;
  const position = (day) => (instantOf(day) - Date.UTC(day.slice(0, 4))) / 86_400_000;
  const instantOf = (day) => Date.parse(day);
  return responsive(label, (width) => {
    const step = (width - left) / 366;
    const height = years.size * size + 22;
    return s("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "img", "aria-label": label },
      [...years].map(([year, own], line) => {
        const runs = [];
        for (const entry of own) {
          const last = runs.at(-1);
          if (last?.state === entry.state) last.end = position(entry.day) + 1;
          else runs.push({ state: entry.state, start: position(entry.day), end: position(entry.day) + 1 });
        }
        const order = { pass: 0, info: 1, warn: 2, fail: 3 };
        const at = (event) => {
          const box = event.currentTarget.getBoundingClientRect();
          const target = Math.floor(((event.clientX - box.left) / box.width) * 366);
          return own.find(({ day }) => position(day) === target);
        };
        return s("g", {},
          s("text", { x: left - 8, y: line * size + 14, "text-anchor": "end" }, year),
          runs.toSorted((a, b) => order[a.state] - order[b.state]).map(({ state, start, end }) => s("rect", {
            x: left + start * step, y: line * size + 2, height: size - 4,
            width: Math.max(end * step - start * step, 2), fill: color[state],
          })),
          s("rect", {
            x: left, y: line * size, width: 366 * step, height: size, fill: "transparent", style: "cursor:pointer",
            onpointermove: (event) => {
              const entry = at(event);
              if (entry) showTip(event.clientX, event.clientY, ...describe(entry)); else hideTip();
            },
            onpointerleave: hideTip,
            onclick: (event) => { const entry = at(event); if (entry) onpick(entry.day); },
          }));
      }),
      ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"].map((name, month) =>
        s("text", { x: left + ((Date.UTC(2024, month, 15) - Date.UTC(2024)) / 86_400_000) * step, y: height - 4, "text-anchor": "middle" }, name)));
  });
}

/** Events on a time line: height is the deviation, a stem ties it to zero. */
export function stems(label, { points, format, describe, active, onpick }) {
  const height = 230;
  const times = points.map(({ time }) => time);
  const values = points.map(({ value }) => value);
  const low = Math.min(0, ...values) * 1.15;
  const high = Math.max(0, ...values) * 1.15;
  return responsive(label, (width) => {
    const right = width - MARGIN.right;
    const bottom = height - MARGIN.bottom;
    const first = Math.min(...times);
    const span = Math.max(...times) - first || 1;
    const x = (time) => MARGIN.left + 6 + ((time - first) / span) * (right - MARGIN.left - 12);
    const y = (value) => bottom - ((value - low) / (high - low || 1)) * (bottom - MARGIN.top);
    return s("svg", { viewBox: `0 0 ${width} ${height}`, height },
      niceTicks(low, high, 5).map((tick) => s("g", {},
        s("line", { x1: MARGIN.left, x2: right, y1: y(tick), y2: y(tick), stroke: tick === 0 ? "var(--ink-2)" : "var(--grid)" }),
        s("text", { x: MARGIN.left - 8, y: y(tick) + 4, "text-anchor": "end" }, format(tick)))),
      timeTicks(first, first + span, right - MARGIN.left).map(([time, text]) =>
        s("text", { x: x(time), y: height - 6, "text-anchor": "middle" }, text)),
      points.map((entry) => {
        const color = entry.value < 0 ? "var(--below)" : "var(--above)";
        const show = (event) => {
          const box = event.currentTarget.getBoundingClientRect();
          showTip(box.left + box.width / 2, box.top + box.height / 2, ...describe(entry));
        };
        return s("g", {
          tabindex: 0, role: "button", "aria-label": describe(entry).flat(2).filter(Boolean).join(" "),
          "aria-pressed": String(entry.id === active), style: "cursor:pointer",
          onpointerenter: show, onfocus: show, onpointerleave: hideTip, onblur: hideTip,
          onclick: () => onpick(entry.id),
          onkeydown: (event) => {
            if (event.key !== "Enter" && event.key !== " ") return;
            event.preventDefault();
            onpick(entry.id);
          },
        },
        s("circle", { cx: x(entry.time), cy: y(entry.value), r: 12, fill: "transparent" }),
        s("line", { x1: x(entry.time), x2: x(entry.time), y1: y(0), y2: y(entry.value), stroke: color, opacity: 0.45 }),
        s("circle", {
          cx: x(entry.time), cy: y(entry.value), r: entry.id === active ? 7 : 4.5, fill: color,
          stroke: entry.id === active ? "var(--ink)" : "var(--surface)", "stroke-width": 2,
        }));
      }));
  });
}

/** From one value to another on a shared axis, one row each. */
export function dumbbells(label, { rows, format, axis = format, names }) {
  const size = 32;
  const left = 150;
  const top = 6;
  return responsive(label, (width) => {
    const right = width - 70;
    const high = Math.max(...rows.flatMap(({ from, to }) => [from, to])) * 1.02;
    const x = (value) => left + (value / high) * (right - left);
    const height = rows.length * size + top + 24;
    return s("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "img", "aria-label": label },
      niceTicks(0, high, Math.max(3, Math.floor(width / 140))).map((tick) => s("g", {},
        s("line", { x1: x(tick), x2: x(tick), y1: top, y2: height - 22, stroke: "var(--grid)" }),
        s("text", { x: x(tick), y: height - 6, "text-anchor": "middle" }, axis(tick)))),
      rows.map(({ name, from, to }, line) => {
        const y = top + line * size + size / 2;
        return s("g", {
          onpointermove: (event) => showTip(event.clientX, event.clientY, name, [
            [format(to), names[1], "var(--demand)"], [format(from), names[0], "var(--ink-2)"],
          ]),
          onpointerleave: hideTip,
        },
        s("rect", { x: 0, y: y - size / 2, width, height: size, fill: "transparent" }),
        s("text", { class: "name", x: left - 12, y: y + 4, "text-anchor": "end" }, name),
        s("line", { x1: x(from), x2: x(to), y1: y, y2: y, stroke: "var(--demand)", "stroke-width": 2, opacity: 0.5 }),
        s("circle", { cx: x(from), cy: y, r: 4.5, fill: "var(--ink-2)", stroke: "var(--surface)", "stroke-width": 2 }),
        s("circle", { cx: x(to), cy: y, r: 5, fill: "var(--demand)", stroke: "var(--surface)", "stroke-width": 2 }),
        s("text", { class: "name", x: x(Math.max(from, to)) + 11, y: y + 4 },
          `${to >= from ? "+" : ""}${Math.round((to / from - 1) * 100)}%`));
      }));
  });
}
