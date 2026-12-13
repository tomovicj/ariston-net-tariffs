import { h, messageBox } from "../dom.js";
import { t } from "../i18n.js";
import * as fmt from "../format.js";
import { fetchDays } from "../api.js";
import { overviewChart, chartAvailable } from "../charts.js";
import { kpi, tariffCards } from "../kpi.js";

const GROUPS = ["day", "week", "month"];
const PRESETS = [
  ["7", "ov.preset.7"], ["30", "ov.preset.30"], ["90", "ov.preset.90"],
  ["thisMonth", "ov.preset.thisMonth"], ["lastMonth", "ov.preset.lastMonth"], ["thisYear", "ov.preset.thisYear"],
];

function presetRange(id, today) {
  switch (id) {
    case "thisMonth": return [fmt.firstOfMonth(today), today];
    case "lastMonth": {
      const first = fmt.addMonths(today, -1);
      return [first, fmt.lastOfMonth(first)];
    }
    case "thisYear": return [`${today.slice(0, 4)}-01-01`, today];
    default: return [fmt.addDays(today, -(Number(id) - 1)), today];
  }
}

// Initial range: hash params, else legacy ?days=N, else 30 days.
function currentRange(params, config) {
  const today = config.today;
  let from = params.get("from");
  let to = params.get("to");
  if (!fmt.isDate(from) || !fmt.isDate(to)) {
    const days = parseInt(new URLSearchParams(location.search).get("days"), 10);
    const n = Number.isFinite(days) && days > 0 ? Math.min(days, config.max_days) : 30;
    [from, to] = presetRange(String(n), today);
  }
  const group = GROUPS.includes(params.get("group")) ? params.get("group") : "day";
  return { from, to, group };
}

const link = ({ from, to, group }) => `#/?from=${from}&to=${to}&group=${group}`;

// Returns an error message, or null if the range is acceptable.
function validateRange(from, to, config) {
  if (!fmt.isDate(from) || !fmt.isDate(to)) return t("ov.err.date");
  if (to < from) return t("ov.err.order");
  if (fmt.diffDays(from, to) >= config.max_days) return t("ov.err.range", { max: config.max_days });
  return null;
}

function controls(range, config, navigate) {
  const error = h("div", { class: "field-error", role: "alert" });
  const fromInput = h("input", { type: "date", id: "f-from", value: range.from });
  const toInput = h("input", { type: "date", id: "f-to", value: range.to });
  const apply = () => {
    const problem = validateRange(fromInput.value, toInput.value, config);
    error.textContent = problem || "";
    if (!problem) navigate(link({ from: fromInput.value, to: toInput.value, group: range.group }));
  };
  const presets = PRESETS.map(([id, key]) => {
    const [from, to] = presetRange(id, config.today);
    const active = from === range.from && to === range.to;
    return h("a", { class: `chip${active ? " active" : ""}`, href: link({ from, to, group: range.group }), "aria-current": active ? "true" : null }, t(key));
  });
  const groups = GROUPS.map((g) =>
    h("a", { class: `seg${g === range.group ? " active" : ""}`, href: link({ ...range, group: g }) }, t(`common.${g}`)));
  return h("section", { class: "controls card" },
    h("div", { class: "chips" }, presets),
    h("form", { class: "custom", onsubmit: (e) => { e.preventDefault(); apply(); } },
      h("label", { for: "f-from" }, t("ov.from")), fromInput,
      h("label", { for: "f-to" }, t("ov.to")), toInput,
      h("button", { type: "submit" }, t("ov.apply")),
      h("span", { class: "segmented", role: "group", "aria-label": t("ov.group") }, groups)),
    error);
}

// Days of the range, up to today, that have no data at all (day grouping; the API lists only days with data).
function missingDays(items, range, today) {
  const seen = new Set(items.map((d) => d.day));
  const last = range.to < today ? range.to : today;
  return range.from > last ? [] : fmt.dateRange(range.from, last).filter((day) => !seen.has(day));
}

const openFrom = (config) => config.open_from || config.today;

function summarize(items, range, config) {
  const group = range.group;
  const hasPrice = config.has_price;
  const sum = (key) => items.reduce((acc, it) => acc + (it[key] || 0), 0);
  const today = config.today;
  // Days from open_from on (today, and yesterday until the fetch after its last block) are not
  // over and fetched yet: they are neither incomplete nor missing, and not in the averages.
  const open = openFrom(config);
  const finished = items.filter((d) => d.day < open && d.total_kwh != null);
  const days = group === "day" ? items.length : sum("days_with_data");
  const incomplete = group === "day" ? finished.filter((d) => !d.complete).length : sum("incomplete_days");
  const missing = group === "day" ? missingDays(items, range, today).filter((d) => d < open).length : sum("missing_days");
  const finishedDays = group === "day" ? finished.length : sum("finished_days");
  const finishedKwh = group === "day" ? finished.reduce((acc, d) => acc + d.total_kwh, 0) : sum("finished_kwh");
  const finishedCost = group === "day" ? finished.reduce((acc, d) => acc + (d.cost || 0), 0) : sum("finished_cost");
  const total = sum("total_kwh");
  return {
    cheap: sum("cheap_kwh"), expensive: sum("expensive_kwh"), total, estimated: sum("estimated_kwh"),
    cost: hasPrice ? sum("cost") : null, costCheap: hasPrice ? sum("cost_cheap") : null,
    costExpensive: hasPrice ? sum("cost_expensive") : null, days, incomplete, missing,
    average: finishedDays ? finishedKwh / finishedDays : null,
    costPerDay: finishedDays && hasPrice ? finishedCost / finishedDays : null,
    share: total ? sum("cheap_kwh") / total : null,
  };
}

function kpiCards(s, config) {
  const perDay = s.costPerDay != null ? t("ov.kpi.costPerDay", { cost: fmt.money(s.costPerDay) }) : null;
  const cards = [
    kpi(t("ov.kpi.total"), fmt.kwh(s.total), [t("ov.kpi.daysWithData", { n: s.days }),
      s.incomplete ? t("ov.kpi.incompleteOf", { n: s.incomplete }) : null,
      s.missing ? t("ov.kpi.missingOf", { n: s.missing }) : null]),
    ...tariffCards(s, config, perDay),
  ];
  cards.push(
    kpi(t("ov.kpi.estimated"), fmt.kwh(s.estimated), t("ov.kpi.estimatedHint")),
    kpi(t("ov.kpi.average"), fmt.kwh(s.average)));
  return h("section", { class: "kpis" }, cards);
}

// Chart rows; in day grouping, days without data become gaps.
function chartRows(items, range) {
  const row = (item) => ({
    key: item.day, label: fmt.periodLabel(item, range.group), short: fmt.periodShort(item, range.group),
    tick: fmt.periodTick(item, range.group),
    cheap: item.cheap_kwh, expensive: item.expensive_kwh, share: item.cheap_share,
    costCheap: item.cost_cheap, costExpensive: item.cost_expensive,
  });
  if (range.group !== "day") return items.map(row);
  const byDay = new Map(items.map((d) => [d.day, d]));
  return fmt.dateRange(range.from, range.to).map((day) =>
    byDay.has(day) ? row(byDay.get(day))
      : { key: day, label: fmt.weekdayDate(day), short: fmt.periodShort({ day }, "day"), tick: fmt.periodTick({ day }, "day"),
        cheap: null, expensive: null, share: null, costCheap: null, costExpensive: null });
}

// Today is still running, so it is "today" rather than "incomplete". The estimated badge is left out
// here: nearly every day has some, the total is in the cards and each block shows it on the day page.
// Weeks and months: "partial" when the range cuts the period, plus days without data and incomplete days.
function badges(item, group, config) {
  const today = config.today;
  if (group === "day") {
    if (item.day === today) return [h("span", { class: "badge info", title: t("ov.badge.todayTitle") }, t("ov.badge.today"))];
    if (item.day >= openFrom(config)) {
      return item.missing || !item.complete ? [h("span", { class: "badge neutral", title: t("ov.badge.waitingTitle") }, t("ov.badge.waiting"))] : [];
    }
    if (item.missing) return [];
    if (!item.complete) {
      return [h("span", { class: "badge warn", title: t("ov.badge.incompleteTitle", { seen: item.blocks_seen, expected: item.blocks_expected }) }, t("ov.badge.incomplete"))];
    }
    return [];
  }
  const badge = (cls, title, text) => h("span", { class: `badge ${cls}`, title }, text);
  const out = [];
  if (item.partial) {
    out.push(badge("info", t("ov.badge.partialTitle", { from: fmt.shortDate(item.start), to: fmt.shortDate(item.end) }),
      t("ov.badge.partial")));
  }
  if (item.missing_days > 0) {
    const n = item.missing_days;
    out.push(badge("danger", t("ov.badge.missingDaysTitle", { n }), t("ov.badge.missingDays", { n })));
  }
  if (item.incomplete_days > 0) {
    const n = item.incomplete_days;
    out.push(badge("warn", t("ov.badge.incompleteDays", { n }), t("ov.badge.incompleteDays", { n })));
  }
  return out;
}

// Day grouping: rows for days without data too, so a gap shows in the table as well as the chart.
function withMissingDays(items, range, today) {
  const missing = missingDays(items, range, today).map((day) => ({
    day, missing: true, cheap_kwh: null, expensive_kwh: null, total_kwh: null, cheap_share: null,
    cost: null, cost_cheap: null, cost_expensive: null,
  }));
  return [...items, ...missing].sort((a, b) => (a.day < b.day ? -1 : 1));
}

function table(items, range, config, summary, navigate) {
  // Columns marked "opt" are hidden on phones.
  const priced = config.has_price;
  const costCells = (cheap, expensive, total) => (priced ? [
    h("td", { class: "num opt" }, fmt.money(cheap)),
    h("td", { class: "num opt" }, fmt.money(expensive)),
    h("td", { class: "num strong" }, fmt.money(total)),
  ] : []);
  const biggest = Math.max(...items.map((i) => i.total_kwh || 0), 0) || 1;
  const listed = range.group === "day" ? withMissingDays(items, range, config.today) : items;
  const rows = [...listed].reverse().map((item) => {
    const label = [h("span", { class: "long" }, fmt.periodLabel(item, range.group)),
      h("span", { class: "short" }, fmt.periodShort(item, range.group))];
    const isDay = range.group === "day";
    const first = isDay ? h("a", { href: `#/day/${item.day}` }, label) : label;
    // In day grouping the whole row opens the day (the link stays for keyboard users).
    const open = isDay ? (e) => { if (!e.target.closest("a")) navigate(`#/day/${item.day}`); } : null;
    return h("tr", { class: [isDay ? "clickable" : "", item.missing ? "row-missing" : ""].join(" ").trim() || null, onclick: open },
      h("td", { class: "period" }, first, " ", h("span", { class: "badges" }, badges(item, range.group, config))),
      h("td", { class: "num" }, fmt.num(item.cheap_kwh)),
      h("td", { class: "num" }, fmt.num(item.expensive_kwh)),
      h("td", { class: "num strong" }, fmt.num(item.total_kwh)),
      h("td", { class: "num opt" }, fmt.percent(item.cheap_share)),
      costCells(item.cost_cheap, item.cost_expensive, item.cost),
      h("td", { class: "bar-cell opt" }, h("div", { class: "minibar" },
        h("span", { class: "c", style: `width:${(100 * (item.cheap_kwh || 0)) / biggest}%` }),
        h("span", { class: "e", style: `width:${(100 * (item.expensive_kwh || 0)) / biggest}%` }))));
  });
  const foot = h("tr", {},
    h("th", {}, t("common.sum")),
    h("td", { class: "num" }, fmt.num(summary.cheap)),
    h("td", { class: "num" }, fmt.num(summary.expensive)),
    h("td", { class: "num strong" }, fmt.num(summary.total)),
    h("td", { class: "num opt" }, fmt.percent(summary.share)),
    costCells(summary.costCheap, summary.costExpensive, summary.cost),
    h("td", { class: "opt" }));
  const costHeads = priced ? [
    h("th", { class: "num opt" }, t("common.costCheap")),
    h("th", { class: "num opt" }, t("common.costExpensive")),
    h("th", { class: "num" }, t("common.cost")),
  ] : [];
  return h("div", { class: "table-wrap" }, h("table", { class: "compact" },
    h("thead", {}, h("tr", {},
      h("th", {}, t("ov.table.period")),
      h("th", { class: "num" }, h("span", { class: "long" }, t("ov.kpi.cheap")), h("span", { class: "short" }, t("common.cheap"))),
      h("th", { class: "num" }, h("span", { class: "long" }, t("ov.kpi.expensive")), h("span", { class: "short" }, t("common.expensive"))),
      h("th", { class: "num" }, t("common.total")), h("th", { class: "num opt" }, t("common.cheapShare")),
      costHeads, h("th", { class: "opt" }))),
    h("tbody", {}, rows), h("tfoot", {}, foot)));
}

export async function render(root, ctx) {
  const { config, params, navigate } = ctx;
  const range = currentRange(params, config);
  const title = h("h1", {}, t("ov.title"));
  const body = h("div", {}, messageBox("info", t("common.loading")));
  root.append(title, controls(range, config, navigate), body);

  const problem = validateRange(range.from, range.to, config);
  if (problem) { body.replaceChildren(messageBox("error", problem)); return; }

  let items;
  try {
    items = await fetchDays(range.from, range.to, range.group);
  } catch (err) {
    body.replaceChildren(messageBox("error", t("error.load", { message: err.message })));
    return;
  }
  if (ctx.cancelled()) return;
  // Weeks and months without data are listed too (with null kWh), so look for any data at all.
  if (!items.some((it) => it.total_kwh != null)) { body.replaceChildren(messageBox("info", t("ov.empty"))); return; }

  const summary = summarize(items, range, config);
  const rows = chartRows(items, range);
  const canvas = h("canvas", { "aria-label": t("ov.chart.title"), role: "img" });
  const clickable = range.group === "day";
  body.replaceChildren(
    kpiCards(summary, config),
    h("section", { class: "card" },
      h("h2", {}, t("ov.chart.title")),
      clickable ? h("p", { class: "hint" }, t("ov.chart.hint")) : null,
      h("div", { class: "chart-box" }, canvas)),
    h("section", { class: "card" }, table(items, range, config, summary, navigate)));
  if (!chartAvailable()) return;
  const chart = overviewChart(canvas, rows, { onBarClick: clickable ? (row) => row.cheap != null && navigate(`#/day/${row.key}`) : null });
  return () => chart.destroy();
}
