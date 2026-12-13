// Thin wrappers around Chart.js (loaded as window.Chart by a classic script tag).
import { t } from "./i18n.js";
import { num, percent, money } from "./format.js";

// Phones get smaller fonts, no axis titles and fewer, unrotated labels.
export const NARROW = "(max-width: 600px)";
export const isNarrow = () => window.matchMedia(NARROW).matches;

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

export const colors = () => ({
  cheap: css("--cheap"),
  expensive: css("--expensive"),
  missing: css("--missing"),
  line: css("--line-series"),
  text: css("--muted"),
  grid: css("--border"),
});

// The same colour, see-through (CSS colours here are #rrggbb).
const fade = (hex) => (/^#[0-9a-f]{6}$/i.test(hex) ? `${hex}59` : hex);

function baseOptions(c) {
  if (window.Chart) window.Chart.defaults.font.size = isNarrow() ? 11 : 12;
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    interaction: { mode: "index", intersect: false },
    color: c.text,
    plugins: {
      legend: {
        labels: { color: c.text, usePointStyle: true, pointStyle: "rectRounded", boxWidth: 10, boxHeight: 10, padding: isNarrow() ? 10 : 16 },
        sort: (a, b) => a.datasetIndex - b.datasetIndex,
      },
    },
  };
}

const axis = (c, extra = {}) => ({ ticks: { color: c.text }, grid: { color: c.grid }, border: { color: c.grid }, ...extra });
const axisTitle = (c, text) => ({ display: !isNarrow(), text, color: c.text });
// A short tick mark right under the middle of every labelled bar, so each label points at its bar.
const xGrid = (c) => ({ display: true, offset: false, drawOnChartArea: false, drawTicks: true, tickLength: 6, color: c.grid });

/**
 * Which bars get an axis label, and which labels get their second line.
 * `ticks`: [{main, sub, key, anchor}] from fmt.periodTick. Every bar is labelled when the labels fit;
 * otherwise only anchors (Mondays), and failing that only the first bar of each key (month).
 * The second line shows on the first visible label of each key.
 */
function visibleTicks(ticks, width) {
  const perBar = width / Math.max(ticks.length, 1);
  const need = Math.max(...ticks.map((tk) => tk.main.length), 1) * 7 + 8; // px for the widest label
  const firstOfKey = (tk, i) => i === 0 || ticks[i - 1].key !== tk.key;
  let show;
  if (perBar >= need) show = () => true;
  else if (ticks.some((tk) => !tk.anchor) && perBar * 7 >= need) {
    // The first bar is labelled too, unless the first anchor sits so close that the labels would touch.
    const firstAnchor = ticks.findIndex((tk) => tk.anchor);
    const labelFirst = firstAnchor < 0 || firstAnchor * perBar >= 2 * need;
    show = (tk, i) => tk.anchor || (i === 0 && labelFirst);
  }
  else {
    const step = Math.ceil(need / perBar);
    show = ticks.every((tk) => tk.anchor) ? (_tk, i) => i % step === 0 : (tk, i) => firstOfKey(tk, i);
  }
  const out = new Map();
  let lastKey = null;
  ticks.forEach((tk, i) => {
    if (!show(tk, i)) return;
    out.set(i, tk.key !== lastKey ? [tk.main, tk.sub] : tk.main);
    lastKey = tk.key;
  });
  return out;
}

function tickCallback(ticks) {
  let memo = { width: -1, map: null };
  return function (_value, index) {
    if (memo.width !== this.width) memo = { width: this.width, map: visibleTicks(ticks, this.width) };
    return memo.map.get(index) ?? null; // null hides the label and its tick mark
  };
}

export function chartAvailable() {
  return typeof window.Chart === "function";
}

/**
 * Stacked cheap/expensive bars per period plus the cheap share (%) on a second axis.
 * `rows`: [{label, short, tick, cheap, expensive, share, costCheap, costExpensive, key}]; kWh and share may be
 * null (gap), costs are null when no prices are set. `tick` (see visibleTicks) drives the axis labels,
 * `label` is the tooltip title.
 * `onBarClick(row)` is called when a bar is clicked.
 */
export function overviewChart(canvas, rows, { onBarClick } = {}) {
  const c = colors();
  const options = baseOptions(c);
  options.scales = {
    x: axis(c, {
      stacked: true, grid: xGrid(c),
      ticks: { color: c.text, maxRotation: 0, autoSkip: false, callback: tickCallback(rows.map((r) => r.tick)) },
    }),
    y: axis(c, { stacked: true, beginAtZero: true, title: axisTitle(c, t("common.kwh")) }),
    y1: axis(c, {
      position: "right", min: 0, max: 100, grid: { drawOnChartArea: false },
      title: axisTitle(c, t("common.cheapShare")),
      ticks: { color: c.text, callback: (v) => `${v}%` },
    }),
  };
  const cost = (ctx) => (ctx.datasetIndex === 0 ? rows[ctx.dataIndex].costCheap : rows[ctx.dataIndex].costExpensive);
  options.plugins.tooltip = {
    callbacks: {
      title: (items) => rows[items[0].dataIndex].label,
      label: (ctx) => {
        if (ctx.parsed.y == null) return null;
        if (ctx.dataset.yAxisID === "y1") return `${ctx.dataset.label}: ${percent(ctx.parsed.y / 100)}`;
        const kwh = `${num(ctx.parsed.y)} kWh`;
        return cost(ctx) == null ? `${ctx.dataset.label}: ${kwh}`
          : t("ov.tip.withCost", { label: ctx.dataset.label, kwh, cost: money(cost(ctx)) });
      },
    },
  };
  if (onBarClick) {
    options.onClick = (_event, elements) => elements.length && onBarClick(rows[elements[0].index]);
    options.onHover = (event, elements) => { event.native.target.style.cursor = elements.length ? "pointer" : ""; };
  }
  return new window.Chart(canvas, {
    data: {
      labels: rows.map((r) => r.short), // full label is the tooltip title
      datasets: [
        { type: "bar", label: t("common.cheap"), data: rows.map((r) => r.cheap), backgroundColor: c.cheap, stack: "kwh", order: 2 },
        { type: "bar", label: t("common.expensive"), data: rows.map((r) => r.expensive), backgroundColor: c.expensive, stack: "kwh", order: 2 },
        {
          type: "line", label: t("common.cheapShare"), data: rows.map((r) => (r.share == null ? null : r.share * 100)),
          yAxisID: "y1", borderColor: c.line, backgroundColor: c.line, borderWidth: 2,
          pointRadius: rows.length > (isNarrow() ? 14 : 40) ? 0 : 3,
          spanGaps: false, order: 1,
        },
      ],
    },
    options,
  });
}

// Diagonal stripes of two colors, for blocks that straddle a tariff change.
function hatch(a, b) {
  const tile = document.createElement("canvas");
  tile.width = tile.height = 10;
  const ctx = tile.getContext("2d");
  ctx.fillStyle = a;
  ctx.fillRect(0, 0, 10, 10);
  ctx.strokeStyle = b;
  ctx.lineWidth = 5;
  ctx.beginPath();
  ctx.moveTo(-2, 12); ctx.lineTo(12, -2);
  ctx.moveTo(-7, 7); ctx.lineTo(7, -7);
  ctx.moveTo(3, 17); ctx.lineTo(17, 3);
  ctx.stroke();
  return ctx.createPattern(tile, "repeat");
}

export function blockColors() {
  const c = colors();
  return { cheap: c.cheap, expensive: c.expensive, mixed: hatch(c.cheap, c.expensive), missing: c.missing };
}

/**
 * One bar per 2h block. `bars`: [{label, axis, short, value, rest, kind: cheap|expensive|mixed|missing, tooltip: [lines]}].
 * `value` is the kWh on this day (a small placeholder for missing blocks); `rest`, the part of a block
 * that falls on the neighbouring day, is stacked on top in a faded colour.
 */
export function blocksChart(canvas, bars) {
  const c = colors();
  const palette = blockColors();
  const options = baseOptions(c);
  options.interaction = { mode: "index", intersect: true };
  options.plugins.legend = { display: false };
  options.plugins.tooltip = {
    filter: (item) => item.datasetIndex === 0, // one tooltip per block, also when the faded part is hovered
    callbacks: { title: (items) => bars[items[0].dataIndex].label, label: (item) => bars[item.dataIndex].tooltip },
  };
  options.scales = {
    x: axis(c, { stacked: true, grid: xGrid(c), ticks: { color: c.text, maxRotation: 0, autoSkip: false } }),
    y: axis(c, { stacked: true, beginAtZero: true, suggestedMax: 1, title: axisTitle(c, t("common.kwh")) }),
  };
  return new window.Chart(canvas, {
    type: "bar",
    data: {
      labels: bars.map((b) => (isNarrow() ? b.short : b.axis)),
      datasets: [{
        data: bars.map((b) => b.value),
        backgroundColor: bars.map((b) => palette[b.kind]),
        borderColor: bars.map((b) => (b.kind === "mixed" ? c.text : "transparent")),
        borderWidth: bars.map((b) => (b.kind === "mixed" ? 1 : 0)),
      }, {
        data: bars.map((b) => b.rest),
        backgroundColor: bars.map((b) => fade(b.kind === "expensive" ? c.expensive : c.cheap)),
      }],
    },
    options,
  });
}
