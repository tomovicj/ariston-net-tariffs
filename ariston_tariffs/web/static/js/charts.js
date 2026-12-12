// Thin wrappers around Chart.js (loaded as window.Chart by a classic script tag).
import { t } from "./i18n.js";
import { num, percent } from "./format.js";

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

export const colors = () => ({
  cheap: css("--cheap"),
  expensive: css("--expensive"),
  missing: css("--missing"),
  line: css("--line-series"),
  text: css("--muted"),
  grid: css("--border"),
});

function baseOptions(c) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    interaction: { mode: "index", intersect: false },
    color: c.text,
    plugins: { legend: { labels: { color: c.text } } },
  };
}

const axis = (c, extra = {}) => ({ ticks: { color: c.text }, grid: { color: c.grid }, border: { color: c.grid }, ...extra });

export function chartAvailable() {
  return typeof window.Chart === "function";
}

/**
 * Stacked cheap/expensive bars per period plus the cheap share (%) on a second axis.
 * `rows`: [{label, cheap, expensive, share, key}] where cheap/expensive/share may be null (gap).
 * `onBarClick(row)` is called when a bar is clicked.
 */
export function overviewChart(canvas, rows, { onBarClick } = {}) {
  const c = colors();
  const options = baseOptions(c);
  options.scales = {
    x: axis(c, { stacked: true, ticks: { color: c.text, maxRotation: 60, autoSkipPadding: 8 }, grid: { display: false } }),
    y: axis(c, { stacked: true, beginAtZero: true, title: { display: true, text: t("common.kwh"), color: c.text } }),
    y1: axis(c, {
      position: "right", min: 0, max: 100, grid: { drawOnChartArea: false },
      title: { display: true, text: t("common.cheapShare"), color: c.text },
      ticks: { color: c.text, callback: (v) => `${v}%` },
    }),
  };
  options.plugins.tooltip = {
    callbacks: {
      label: (ctx) => (ctx.parsed.y == null ? null
        : ctx.dataset.yAxisID === "y1" ? `${ctx.dataset.label}: ${percent(ctx.parsed.y / 100)}`
        : `${ctx.dataset.label}: ${num(ctx.parsed.y)} kWh`),
    },
  };
  if (onBarClick) {
    options.onClick = (_event, elements) => elements.length && onBarClick(rows[elements[0].index]);
    options.onHover = (event, elements) => { event.native.target.style.cursor = elements.length ? "pointer" : ""; };
  }
  return new window.Chart(canvas, {
    data: {
      labels: rows.map((r) => r.label),
      datasets: [
        { type: "bar", label: t("common.cheap"), data: rows.map((r) => r.cheap), backgroundColor: c.cheap, stack: "kwh", order: 2 },
        { type: "bar", label: t("common.expensive"), data: rows.map((r) => r.expensive), backgroundColor: c.expensive, stack: "kwh", order: 2 },
        {
          type: "line", label: t("common.cheapShare"), data: rows.map((r) => (r.share == null ? null : r.share * 100)),
          yAxisID: "y1", borderColor: c.line, backgroundColor: c.line, borderWidth: 2, pointRadius: rows.length > 40 ? 0 : 3,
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
 * One bar per 2h block. `bars`: [{label, value, kind: cheap|expensive|mixed|missing, tooltip: [lines]}].
 * Missing blocks get a small placeholder bar of `placeholder` kWh.
 */
export function blocksChart(canvas, bars) {
  const c = colors();
  const palette = blockColors();
  const options = baseOptions(c);
  options.interaction = { mode: "nearest", intersect: true };
  options.plugins.legend = { display: false };
  options.plugins.tooltip = {
    callbacks: { title: (items) => bars[items[0].dataIndex].label, label: (item) => bars[item.dataIndex].tooltip },
  };
  options.scales = {
    x: axis(c, { grid: { display: false }, ticks: { color: c.text, maxRotation: 60 } }),
    y: axis(c, { beginAtZero: true, suggestedMax: 1, title: { display: true, text: t("common.kwh"), color: c.text } }),
  };
  return new window.Chart(canvas, {
    type: "bar",
    data: {
      labels: bars.map((b) => b.label),
      datasets: [{
        data: bars.map((b) => b.value),
        backgroundColor: bars.map((b) => palette[b.kind]),
        borderColor: bars.map((b) => (b.kind === "mixed" ? c.text : "transparent")),
        borderWidth: bars.map((b) => (b.kind === "mixed" ? 1 : 0)),
      }],
    },
    options,
  });
}
