// KPI cards shared by the overview and the day page.
import { h } from "./dom.js";
import { t } from "./i18n.js";
import * as fmt from "./format.js";

// `subs`: one line or a list of lines under the value (falsy lines are skipped).
export function kpi(label, value, subs) {
  const lines = [].concat(subs || []).filter(Boolean);
  return h("div", { class: "kpi" }, h("div", { class: "kpi-label" }, label), h("div", { class: "kpi-value" }, value),
    lines.map((line) => h("div", { class: "kpi-sub" }, line)));
}

// Cheap and expensive cards (kWh, share and their cost) plus the total cost card.
// `s`: {cheap, expensive, share, cost, costCheap, costExpensive} with kWh and money values.
export function tariffCards(s, config, extraCostLine) {
  const costOf = (value) => (config.has_price ? t("ov.kpi.costOf", { cost: fmt.money(value) }) : null);
  const cards = [
    kpi(t("ov.kpi.cheap"), fmt.kwh(s.cheap), [t("ov.kpi.shareOfTotal", { pct: fmt.percent(s.share) }), costOf(s.costCheap)]),
    kpi(t("ov.kpi.expensive"), fmt.kwh(s.expensive),
      [t("ov.kpi.shareOfTotal", { pct: fmt.percent(s.share == null ? null : 1 - s.share) }), costOf(s.costExpensive)]),
  ];
  if (config.has_price) {
    cards.push(kpi(t("ov.kpi.cost"), fmt.money(s.cost), extraCostLine));
  }
  return cards;
}
