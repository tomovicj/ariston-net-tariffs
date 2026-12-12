import { h, messageBox } from "../dom.js";
import { t } from "../i18n.js";
import * as fmt from "../format.js";
import { fetchDays } from "../api.js";
import { overviewChart, chartAvailable } from "../charts.js";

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

function kpi(label, value, sub) {
  return h("div", { class: "kpi" }, h("div", { class: "kpi-label" }, label), h("div", { class: "kpi-value" }, value),
    sub ? h("div", { class: "kpi-sub" }, sub) : null);
}

function summarize(items, group, hasPrice) {
  const sum = (key) => items.reduce((acc, it) => acc + (it[key] || 0), 0);
  const days = group === "day" ? items.length : sum("days_with_data");
  const incomplete = group === "day" ? items.filter((d) => !d.complete).length : sum("incomplete_days");
  const total = sum("total_kwh");
  return {
    cheap: sum("cheap_kwh"), expensive: sum("expensive_kwh"), total, estimated: sum("estimated_kwh"),
    cost: hasPrice ? sum("cost") : null, days, incomplete, average: days ? total / days : null,
    share: total ? sum("cheap_kwh") / total : null,
  };
}

function kpiCards(s, config) {
  const cards = [
    kpi(t("ov.kpi.total"), fmt.kwh(s.total), t("ov.kpi.daysWithData", { n: s.days })),
    kpi(t("ov.kpi.cheap"), fmt.kwh(s.cheap), t("ov.kpi.shareOfTotal", { pct: fmt.percent(s.share) })),
    kpi(t("ov.kpi.expensive"), fmt.kwh(s.expensive), t("ov.kpi.shareOfTotal", { pct: fmt.percent(s.share == null ? null : 1 - s.share) })),
  ];
  if (config.has_price) cards.push(kpi(t("ov.kpi.cost"), fmt.money(s.cost)));
  cards.push(
    kpi(t("ov.kpi.estimated"), fmt.kwh(s.estimated), t("ov.kpi.estimatedHint")),
    kpi(t("ov.kpi.average"), fmt.kwh(s.average)),
    kpi(t("ov.kpi.incomplete"), String(s.incomplete)));
  return h("section", { class: "kpis" }, cards);
}

// Chart rows; in day grouping, days without data become gaps.
function chartRows(items, range) {
  const row = (item) => ({
    key: item.day, label: fmt.periodLabel(item, range.group),
    cheap: item.cheap_kwh, expensive: item.expensive_kwh, share: item.cheap_share,
  });
  if (range.group !== "day") return items.map(row);
  const byDay = new Map(items.map((d) => [d.day, d]));
  return fmt.dateRange(range.from, range.to).map((day) =>
    byDay.has(day) ? row(byDay.get(day))
      : { key: day, label: fmt.weekdayDate(day), cheap: null, expensive: null, share: null });
}

function badges(item, group) {
  const out = [];
  if (group === "day" && !item.complete) {
    out.push(h("span", { class: "badge warn", title: t("ov.badge.incompleteTitle", { seen: item.blocks_seen, expected: item.blocks_expected }) }, t("ov.badge.incomplete")));
  } else if (group !== "day" && item.incomplete_days > 0) {
    out.push(h("span", { class: "badge warn" }, t("ov.badge.incompleteDays", { n: item.incomplete_days })));
  }
  if (item.estimated_kwh > 0) {
    out.push(h("span", { class: "badge info", title: t("ov.badge.estimatedTitle", { kwh: fmt.num(item.estimated_kwh) }) }, t("ov.badge.estimated")));
  }
  return out;
}

function table(items, range, config, summary) {
  const reversed = [...items].reverse();
  const costHead = config.has_price ? h("th", { class: "num" }, t("common.cost")) : null;
  const biggest = Math.max(...items.map((i) => i.total_kwh), 0) || 1;
  const rows = reversed.map((item) => {
    const label = fmt.periodLabel(item, range.group);
    const first = range.group === "day" ? h("a", { href: `#/day/${item.day}` }, label) : label;
    return h("tr", {},
      h("td", {}, first, " ", badges(item, range.group)),
      h("td", { class: "num" }, fmt.num(item.cheap_kwh)),
      h("td", { class: "num" }, fmt.num(item.expensive_kwh)),
      h("td", { class: "num strong" }, fmt.num(item.total_kwh)),
      h("td", { class: "num" }, fmt.percent(item.cheap_share)),
      config.has_price ? h("td", { class: "num" }, fmt.money(item.cost)) : null,
      h("td", { class: "bar-cell" }, h("div", { class: "minibar" },
        h("span", { class: "c", style: `width:${(100 * item.cheap_kwh) / biggest}%` }),
        h("span", { class: "e", style: `width:${(100 * item.expensive_kwh) / biggest}%` }))));
  });
  const foot = h("tr", {},
    h("th", {}, t("common.sum")),
    h("td", { class: "num" }, fmt.num(summary.cheap)),
    h("td", { class: "num" }, fmt.num(summary.expensive)),
    h("td", { class: "num strong" }, fmt.num(summary.total)),
    h("td", { class: "num" }, fmt.percent(summary.share)),
    config.has_price ? h("td", { class: "num" }, fmt.money(summary.cost)) : null,
    h("td", {}));
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {},
      h("th", {}, t("ov.table.period")), h("th", { class: "num" }, t("ov.kpi.cheap")), h("th", { class: "num" }, t("ov.kpi.expensive")),
      h("th", { class: "num" }, t("common.total")), h("th", { class: "num" }, t("common.cheapShare")), costHead, h("th", {}))),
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
  if (!items.length) { body.replaceChildren(messageBox("info", t("ov.empty"))); return; }

  const summary = summarize(items, range.group, config.has_price);
  const rows = chartRows(items, range);
  const canvas = h("canvas", { "aria-label": t("ov.chart.title"), role: "img" });
  const clickable = range.group === "day";
  body.replaceChildren(
    kpiCards(summary, config),
    h("section", { class: "card" },
      h("h2", {}, t("ov.chart.title")),
      clickable ? h("p", { class: "hint" }, t("ov.chart.hint")) : null,
      h("div", { class: "chart-box" }, canvas)),
    h("section", { class: "card" }, table(items, range, config, summary)));
  if (!chartAvailable()) return;
  const chart = overviewChart(canvas, rows, { onBarClick: clickable ? (row) => row.cheap != null && navigate(`#/day/${row.key}`) : null });
  return () => chart.destroy();
}
