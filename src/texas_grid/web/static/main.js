import { hideTip } from "./charts.js";
import { formatDay, formatDays, h, shiftDay } from "./dom.js";
import * as accuracy from "./views/accuracy.js";
import * as quality from "./views/quality.js";
import * as trends from "./views/trends.js";
import * as unusual from "./views/unusual.js";

const views = { accuracy, unusual, trends, quality };
const main = document.getElementById("view");
const form = document.getElementById("filters");
const note = document.getElementById("filter-note");
const status = document.getElementById("status");
const { preset, from, to, basis, curtailed } = form.elements;

let meta;
let current;
let shownEvent;
let shownView;

async function get(path, parameters = {}) {
  const query = new URLSearchParams(Object.entries(parameters).filter(([, value]) => value !== undefined));
  const response = await fetch(`api/${path}?${query}`, { signal: current?.signal });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : `The server answered ${response.status}.`;
    throw new Error(detail);
  }
  return response.json();
}

/** The address holds the whole state, so a view can be bookmarked or sent to someone. */
function readAddress() {
  const [path, query] = location.hash.slice(2).split("?");
  return { name: path in views ? path : "accuracy", parameters: new URLSearchParams(query) };
}

function writeAddress(changes, { replace = false } = {}) {
  const { name, parameters } = readAddress();
  for (const [key, value] of Object.entries(changes)) {
    if (value === null || value === "") parameters.delete(key); else parameters.set(key, value);
  }
  const query = parameters.toString();
  const address = `#/${name}${query ? `?${query}` : ""}`;
  if (replace) {
    history.replaceState(null, "", address);
  } else {
    location.hash = address;
  }
}

const presets = () => {
  const last = meta.last_day;
  const lastYear = Number(last.slice(0, 4));
  const years = Array.from({ length: lastYear - Number(meta.first_day.slice(0, 4)) + 1 }, (_, back) => lastYear - back);
  return [
    ["All years", meta.first_day, last],
    ["Last 12 months", shiftDay(last, -364), last],
    ["Last 90 days", shiftDay(last, -89), last],
    ...years.map((year) => [
      String(year),
      `${year}-01-01` < meta.first_day ? meta.first_day : `${year}-01-01`,
      `${year}-12-31` > last ? last : `${year}-12-31`,
    ]),
  ];
};

function fillForm({ name, parameters }) {
  // Fields refuse what is not a date or an option. The default takes its place.
  const fill = (field, name, standard) => {
    field.value = parameters.get(name) ?? "";
    if (!field.value) field.value = standard;
  };
  fill(from, "from", meta.first_day);
  fill(to, "to", meta.last_day);
  fill(basis, "basis", "comparable");
  curtailed.checked = parameters.get("curtailed") === "true";
  const index = presets().findIndex(([, first, last]) => first === from.value && last === to.value);
  preset.value = index === -1 ? "custom" : String(index);
  for (const field of form.querySelectorAll("[data-only]")) field.hidden = field.dataset.only !== name;
  form.hidden = views[name].ignoresPeriod === true;
  note.hidden = true;
}

async function render() {
  current?.abort();
  current = new AbortController();
  const { signal } = current;
  const address = readAddress();
  hideTip();
  for (const link of document.querySelectorAll("nav a")) {
    const name = link.getAttribute("href").slice(2).split("?")[0];
    link.toggleAttribute("aria-current", name === address.name);
    const kept = new URLSearchParams(address.parameters);
    for (const key of ["event", "day", "by"]) kept.delete(key);
    link.href = `#/${name}${kept.size ? `?${kept}` : ""}`;
  }
  main.setAttribute("aria-busy", "true");
  try {
    if (!meta) {
      meta = await get("meta");
      document.getElementById("coverage").textContent =
        `How close the ERCOT day-ahead demand forecast came, ${formatDay(meta.first_day)} to ${formatDay(meta.last_day)}.`;
      preset.replaceChildren(
        ...presets().map(([label], index) => h("option", { value: index }, label)),
        h("option", { value: "custom" }, "Custom"),
      );
    }
    fillForm(address);
    const period = { from: from.value, to: to.value };
    const scope = { ...period, basis: basis.value, curtailed: curtailed.checked };
    const content = await views[address.name].render({
      get, period, scope, meta, parameters: address.parameters, navigate: writeAddress,
    });
    if (signal.aborted) return;
    main.replaceChildren(...content);
    if (shownView !== undefined && shownView !== address.name) scrollTo(0, 0);
    shownView = address.name;
    const title = document.querySelector("nav [aria-current]").textContent;
    status.textContent = form.hidden ? title : `${title}, ${formatDays(from.value, to.value)}`;
    // An event picked from the list or the timeline is shown further up or down the page.
    const event = address.parameters.get("event");
    if (event && shownEvent !== undefined && event !== shownEvent) document.getElementById("event")?.focus();
    shownEvent = event;
  } catch (error) {
    if (signal.aborted) return;
    const message = error instanceof TypeError ? "The server cannot be reached." : error.message;
    main.replaceChildren(h("p", { class: "state", role: "alert" }, message,
      h("button", { type: "button", onclick: render }, "Try again")));
  }
  main.removeAttribute("aria-busy");
}

form.addEventListener("submit", (event) => event.preventDefault());
form.addEventListener("change", (event) => {
  if (event.target === preset) {
    if (preset.value === "custom") return from.focus();
    const [, first, last] = presets()[preset.value];
    return writeAddress({ from: first, to: last, day: null, event: null });
  }
  if (!form.reportValidity()) return undefined;
  if (from.value > to.value) {
    note.hidden = false;
    note.textContent = "The period ends before it starts.";
    return undefined;
  }
  return writeAddress({
    from: from.value,
    to: to.value,
    basis: basis.value === "comparable" ? null : basis.value,
    curtailed: curtailed.checked ? "true" : null,
    event: null,
    ...(event.target === from || event.target === to ? { day: null } : {}),
  });
});
document.querySelector(".skip").addEventListener("click", (event) => {
  event.preventDefault(); // The fragment holds the state of the application.
  main.focus();
});
addEventListener("hashchange", render);
render();
