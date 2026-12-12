import { h, messageBox } from "../dom.js";
import { t, kindLabel } from "../i18n.js";
import * as fmt from "../format.js";
import { fetchStatus } from "../api.js";

function row(label, value) {
  return [h("dt", {}, label), h("dd", {}, value)];
}

const when = (iso) => (iso ? `${fmt.dateTime(iso)} (${fmt.relativeTime(iso)})` : t("common.never"));

function savedText(saved) {
  const parts = Object.entries(saved || {}).map(([kind, n]) => `${kindLabel(kind)}: ${n}`);
  return parts.length ? parts.join(", ") : t("common.none");
}

function healthCard(status) {
  const { health } = status;
  return h("section", { class: "card" },
    h("h2", {}, t("st.health")),
    h("p", {}, h("span", { class: `badge big health-${health.status}` }, t(`st.health.${health.status}`, {}))),
    h("dl", { class: "facts" },
      row(t("st.lastSuccess"), when(health.last_success)),
      row(t("st.lastError"), health.last_error || t("common.none"))));
}

function configCard(config) {
  const windows = config.cheap_windows.map(([a, b]) => `${a} – ${b}`).join(", ");
  const prices = config.has_price
    ? t("st.priceValue", { cheap: fmt.money(config.price_cheap), expensive: fmt.money(config.price_expensive) })
    : t("st.pricesUnset");
  return h("section", { class: "card" },
    h("h2", {}, t("st.config")),
    h("dl", { class: "facts" },
      row(t("st.timezone"), config.timezone),
      row(t("st.cheapWindows"), windows || t("common.none")),
      row(t("st.prices"), prices),
      row(t("st.kinds"), config.kinds.map(kindLabel).join(", ")),
      row(t("st.fetchMinute"), t("st.fetchMinuteValue", { n: config.fetch_minute }))));
}

function logTable(fetches) {
  if (!fetches.length) return messageBox("info", t("st.log.empty"));
  // The API already returns the log newest first.
  // On phones only time and result show; the error moves under the result badge.
  const rows = fetches.map((f) => h("tr", {},
    h("td", { class: "nowrap" }, fmt.dateTime(f.started_at)),
    h("td", {}, h("span", { class: `badge ${f.ok ? "ok" : "danger"}` }, f.ok ? t("st.ok") : t("st.failed")),
      f.error ? h("div", { class: "error-text short" }, f.error) : null),
    h("td", { class: "num opt" }, f.duration_s == null ? "–" : t("unit.s", { n: fmt.num(f.duration_s, 1) })),
    h("td", { class: "nowrap opt" }, savedText(f.saved)),
    h("td", { class: "error-text opt" }, f.error || "")));
  return h("div", { class: "table-wrap" }, h("table", { class: "compact" },
    h("thead", {}, h("tr", {},
      h("th", {}, t("st.log.time")), h("th", {}, t("st.log.result")), h("th", { class: "num opt" }, t("st.log.duration")),
      h("th", { class: "opt" }, t("st.log.saved")), h("th", { class: "opt" }, t("st.log.error")))),
    h("tbody", {}, rows)));
}

export async function render(root, ctx) {
  const body = h("div", {}, messageBox("info", t("common.loading")));
  root.append(h("h1", {}, t("st.title")), body);
  let status;
  try {
    status = await fetchStatus();
  } catch (err) {
    body.replaceChildren(messageBox("error", t("error.load", { message: err.message })));
    return;
  }
  if (ctx.cancelled()) return;
  ctx.setStatus(status);
  body.replaceChildren(
    h("div", { class: "grid-2" }, healthCard(status), configCard(ctx.config)),
    h("section", { class: "card" }, h("h2", {}, t("st.log")), logTable(status.fetches)));
}
