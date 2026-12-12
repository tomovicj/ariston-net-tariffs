import { h, messageBox } from "../dom.js";
import { t, kindLabel } from "../i18n.js";
import * as fmt from "../format.js";
import { fetchBlocks } from "../api.js";
import { blocksChart, blockColors, chartAvailable } from "../charts.js";

function blockKind(b) {
  if (b.missing) return "missing";
  if (b.estimated) return "mixed";
  return (b.cheap_kwh || 0) >= (b.expensive_kwh || 0) ? "cheap" : "expensive";
}

const blockRange = (b) => `${fmt.clock(b.start_local)} – ${fmt.clock(b.end_local)}`;
const isPartial = (b, config) => !b.missing && Object.keys(b.by_kind_kwh).length < config.kinds.length;

function nav(day, config) {
  const prev = fmt.addDays(day, -1);
  const next = fmt.addDays(day, 1);
  const hasNext = next <= config.today;
  return h("div", { class: "daynav" },
    h("a", { class: "btn", href: `#/day/${prev}`, rel: "prev" }, `‹ ${t("day.prev")}`),
    h("a", { class: "btn", href: "#/" }, t("nav.overview")),
    day !== config.today ? h("a", { class: "btn", href: `#/day/${config.today}` }, t("day.today")) : null,
    hasNext ? h("a", { class: "btn", href: `#/day/${next}`, rel: "next" }, `${t("day.next")} ›`)
      : h("span", { class: "btn disabled", "aria-disabled": "true" }, `${t("day.next")} ›`));
}

function kpi(label, value, sub) {
  return h("div", { class: "kpi" }, h("div", { class: "kpi-label" }, label), h("div", { class: "kpi-value" }, value),
    sub ? h("div", { class: "kpi-sub" }, sub) : null);
}

function kpiCards(totals, config) {
  const cards = [
    kpi(t("ov.kpi.total"), fmt.kwh(totals.total_kwh)),
    kpi(t("ov.kpi.cheap"), fmt.kwh(totals.cheap_kwh), t("ov.kpi.shareOfTotal", { pct: fmt.percent(totals.cheap_share) })),
    kpi(t("ov.kpi.expensive"), fmt.kwh(totals.expensive_kwh)),
  ];
  if (config.has_price) cards.push(kpi(t("ov.kpi.cost"), fmt.money(totals.cost)));
  for (const kind of config.kinds) cards.push(kpi(kindLabel(kind), fmt.kwh(totals.by_kind_kwh[kind] ?? 0)));
  cards.push(
    kpi(t("ov.kpi.estimated"), fmt.kwh(totals.estimated_kwh), t("ov.kpi.estimatedHint")),
    kpi(t("day.kpi.blocks"), `${totals.blocks_seen} / ${totals.blocks_expected}`));
  return h("section", { class: "kpis" }, cards);
}

function legend() {
  const p = blockColors();
  const swatch = (kind, key) => {
    const s = h("span", { class: "swatch" });
    if (kind === "mixed") s.classList.add("mixed"); else s.style.background = p[kind];
    return h("span", { class: "legend-item" }, s, t(key));
  };
  return h("div", { class: "legend" },
    swatch("cheap", "day.legend.cheap"), swatch("expensive", "day.legend.expensive"),
    swatch("mixed", "day.legend.mixed"), swatch("missing", "day.legend.missing"));
}

function chartBars(blocks, config) {
  const peak = Math.max(...blocks.map((b) => b.total_kwh || 0), 0);
  return blocks.map((b) => {
    const tooltip = b.missing ? [t("common.noData")] : [
      `${t("common.total")}: ${fmt.kwh(b.total_kwh)}`,
      ...config.kinds.filter((k) => k in b.by_kind_kwh).map((k) => `${kindLabel(k)}: ${fmt.kwh(b.by_kind_kwh[k])}`),
      t("day.tip.partOfBlock", { cheap: fmt.kwh(b.cheap_kwh), expensive: fmt.kwh(b.expensive_kwh) }),
      ...(b.estimated ? [t("day.badge.estimated")] : []),
    ];
    return { label: blockRange(b), value: b.missing ? Math.max(peak * 0.06, 0.05) : b.total_kwh, kind: blockKind(b), tooltip };
  });
}

function noteBadges(b, config) {
  const out = [];
  if (b.missing) out.push(h("span", { class: "badge danger" }, t("day.badge.missing")));
  if (b.estimated) out.push(h("span", { class: "badge info", title: t("ov.badge.estimatedTitle", { kwh: fmt.num(b.total_kwh) }) }, t("day.badge.estimated")));
  if (isPartial(b, config)) out.push(h("span", { class: "badge warn" }, t("day.badge.partial")));
  return out;
}

function blockTable(blocks, config) {
  const rows = blocks.map((b) => h("tr", { class: b.missing ? "row-missing" : null },
    h("td", {}, blockRange(b)),
    config.kinds.map((k) => h("td", { class: "num" }, b.missing ? "–" : fmt.num(b.by_kind_kwh[k]))),
    h("td", { class: "num strong" }, fmt.num(b.total_kwh)),
    h("td", { class: "num" }, fmt.num(b.cheap_kwh)),
    h("td", { class: "num" }, fmt.num(b.expensive_kwh)),
    h("td", {}, noteBadges(b, config))));
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {},
      h("th", {}, t("day.table.block")),
      config.kinds.map((k) => h("th", { class: "num" }, `${kindLabel(k)} ${t("common.kwh")}`)),
      h("th", { class: "num" }, t("common.total")),
      h("th", { class: "num" }, t("day.table.cheap")), h("th", { class: "num" }, t("day.table.expensive")),
      h("th", {}, t("day.table.note")))),
    h("tbody", {}, rows)));
}

export async function render(root, ctx) {
  const { config, day } = ctx;
  const body = h("div", {}, messageBox("info", t("common.loading")));
  root.append(h("h1", {}, t("day.title", { date: fmt.longDate(day) })), nav(day, config), body);

  let data;
  try {
    data = await fetchBlocks(day);
  } catch (err) {
    body.replaceChildren(messageBox("error", t("error.load", { message: err.message })));
    return;
  }
  if (ctx.cancelled()) return;

  const canvas = h("canvas", { role: "img", "aria-label": t("day.chart.title") });
  body.replaceChildren(
    data.totals ? kpiCards(data.totals, config) : messageBox("info", t("day.noDay")),
    h("section", { class: "card" },
      h("h2", {}, t("day.chart.title")),
      h("p", { class: "hint" }, t("day.chart.hint", { hours: config.block_hours })),
      legend(),
      h("div", { class: "chart-box" }, canvas)),
    h("section", { class: "card" }, blockTable(data.blocks, config)));
  if (!chartAvailable()) return;
  const chart = blocksChart(canvas, chartBars(data.blocks, config));
  return () => chart.destroy();
}
