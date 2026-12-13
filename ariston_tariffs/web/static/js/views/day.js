import { h, messageBox } from "../dom.js";
import { t, kindLabel } from "../i18n.js";
import * as fmt from "../format.js";
import { fetchBlocks } from "../api.js";
import { blocksChart, blockColors, chartAvailable } from "../charts.js";
import { kpi, tariffCards } from "../kpi.js";

function blockKind(b) {
  if (b.missing) return "missing";
  if (b.estimated) return "mixed";
  return (b.cheap_kwh || 0) >= (b.expensive_kwh || 0) ? "cheap" : "expensive";
}

const blockRange = (b) => `${fmt.clock(b.start_local)} – ${fmt.clock(b.end_local)}`;
const blockShort = (b) => `${fmt.clock(b.start_local).slice(0, 2)}–${fmt.clock(b.end_local).slice(0, 2)}`;
const noData = (b) => b.missing || b.pending;
// A block without data yet: over and waiting for the next fetch, or not over yet.
const pendingKey = (b) => (b.ended ? "day.badge.waiting" : "day.badge.pending");
const isPartial = (b, config) => !noData(b) && Object.keys(b.by_kind_kwh).length < config.kinds.length;
const crossesMidnight = (b) => b.in_day_share < 1;

function nav(day, config) {
  const prev = fmt.addDays(day, -1);
  const next = fmt.addDays(day, 1);
  const hasNext = next <= config.today;
  return h("div", { class: "daynav" },
    h("a", { class: "btn", href: `#/day/${prev}`, rel: "prev", "aria-label": t("day.prev") }, "‹ ", h("span", { class: "long" }, t("day.prev"))),
    h("a", { class: "btn", href: "#/" }, t("nav.overview")),
    day !== config.today ? h("a", { class: "btn", href: `#/day/${config.today}` }, t("day.today")) : null,
    hasNext ? h("a", { class: "btn", href: `#/day/${next}`, rel: "next", "aria-label": t("day.next") }, h("span", { class: "long" }, t("day.next")), " ›")
      : h("span", { class: "btn disabled", "aria-disabled": "true" }, h("span", { class: "long" }, t("day.next")), " ›"));
}

function kpiCards(totals, config) {
  const cards = [
    kpi(t("ov.kpi.total"), fmt.kwh(totals.total_kwh), [
      t("day.kpi.blocksOf", { seen: totals.blocks_seen, expected: totals.blocks_expected }),
      totals.estimated_kwh > 0 ? t("day.kpi.estimatedOf", { kwh: fmt.kwh(totals.estimated_kwh) }) : null]),
    ...tariffCards({
      cheap: totals.cheap_kwh, expensive: totals.expensive_kwh, share: totals.cheap_share,
      cost: totals.cost, costCheap: totals.cost_cheap, costExpensive: totals.cost_expensive,
    }, config),
  ];
  for (const kind of config.kinds) cards.push(kpi(kindLabel(kind), fmt.kwh(totals.by_kind_kwh[kind] ?? 0)));
  return h("section", { class: "kpis" }, cards);
}

function legend() {
  const p = blockColors();
  const swatch = (kind, key) => {
    const s = h("span", { class: "swatch" });
    if (kind === "mixed") s.classList.add("mixed"); else s.style.background = p[kind];
    return h("span", { class: "legend-item" }, s, t(key));
  };
  const faded = h("span", { class: "legend-item" }, h("span", { class: "swatch faded" }), t("day.legend.otherDay"));
  return h("div", { class: "legend" },
    swatch("cheap", "day.legend.cheap"), swatch("expensive", "day.legend.expensive"),
    swatch("mixed", "day.legend.mixed"), swatch("missing", "day.legend.missing"), faded);
}

// Each bar is the block's kWh on this day; the part of a midnight block on the other day is
// stacked on top as `rest` and drawn faded, so the whole block is still visible.
function chartBars(blocks, config) {
  const peak = Math.max(...blocks.map((b) => b.block_kwh || 0), 0);
  return blocks.map((b) => {
    const tooltip = b.pending ? [t(pendingKey(b))] : b.missing ? [t("common.noData")] : [
      t("day.tip.thisDay", { kwh: fmt.kwh(b.total_kwh) }),
      ...(crossesMidnight(b) ? [t("day.tip.wholeBlock", { kwh: fmt.kwh(b.block_kwh), pct: fmt.percent(b.in_day_share) })] : []),
      ...config.kinds.filter((k) => k in b.by_kind_kwh).map((k) => `${kindLabel(k)}: ${fmt.kwh(b.by_kind_kwh[k])}`),
      t("day.tip.partOfBlock", { cheap: fmt.kwh(b.cheap_kwh), expensive: fmt.kwh(b.expensive_kwh) }),
      ...(b.cost != null ? [`${t("common.cost")}: ${fmt.money(b.cost)}`] : []),
      ...(b.estimated ? [t("day.badge.estimated")] : []),
    ];
    return {
      label: blockRange(b), axis: blockShort(b), short: fmt.clock(b.start_local).slice(0, 2),
      // A missing block gets a short grey bar; one that has not ended yet gets none.
      value: b.pending ? 0 : b.missing ? Math.max(peak * 0.06, 0.05) : b.total_kwh,
      rest: noData(b) ? 0 : Math.max(0, b.block_kwh - b.total_kwh),
      kind: blockKind(b), tooltip,
    };
  });
}

function noteBadges(b, config) {
  const out = [];
  if (b.missing) out.push(h("span", { class: "badge danger" }, t("day.badge.missing")));
  if (b.pending) out.push(h("span", { class: "badge neutral" }, t(pendingKey(b))));
  if (b.estimated) out.push(h("span", { class: "badge info", title: t("ov.badge.estimatedTitle", { kwh: fmt.num(b.total_kwh) }) }, t("day.badge.estimated")));
  if (isPartial(b, config)) out.push(h("span", { class: "badge warn" }, t("day.badge.partial")));
  if (crossesMidnight(b)) {
    const pct = fmt.percent(b.in_day_share);
    out.push(h("span", { class: "badge neutral", title: t("day.badge.shareTitle", { pct }) }, t("day.badge.share", { pct })));
  }
  return out;
}

// Per-kind columns ("opt") are hidden on phones; the day's per-kind totals are in the cards.
function blockTable(blocks, config) {
  const priced = config.has_price;
  const rows = blocks.map((b) => h("tr", { class: noData(b) ? "row-missing" : null },
    h("td", { class: "period" }, h("span", { class: "long" }, blockRange(b)), h("span", { class: "short" }, blockShort(b)),
      " ", h("span", { class: "badges" }, noteBadges(b, config))),
    config.kinds.map((k) => h("td", { class: "num opt" }, noData(b) ? "–" : fmt.num(b.by_kind_kwh[k]))),
    h("td", { class: "num strong" }, fmt.num(b.total_kwh)),
    h("td", { class: "num" }, fmt.num(b.cheap_kwh)),
    h("td", { class: "num" }, fmt.num(b.expensive_kwh)),
    priced ? h("td", { class: "num strong" }, fmt.money(b.cost)) : null));
  return h("div", { class: "table-wrap" }, h("table", { class: "compact" },
    h("thead", {}, h("tr", {},
      h("th", {}, t("day.table.block")),
      config.kinds.map((k) => h("th", { class: "num opt" }, `${kindLabel(k)} ${t("common.kwh")}`)),
      h("th", { class: "num" }, t("common.total")),
      h("th", { class: "num" }, h("span", { class: "long" }, t("day.table.cheap")), h("span", { class: "short" }, t("common.cheap"))),
      h("th", { class: "num" }, h("span", { class: "long" }, t("day.table.expensive")), h("span", { class: "short" }, t("common.expensive"))),
      priced ? h("th", { class: "num" }, t("common.cost")) : null)),
    h("tbody", {}, rows)));
}

export async function render(root, ctx) {
  const { config, day } = ctx;
  const body = h("div", {}, messageBox("info", t("common.loading")));
  const date = fmt.longDate(day);
  root.append(h("h1", {}, t("day.title", { date: date[0].toUpperCase() + date.slice(1) })), nav(day, config), body);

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
