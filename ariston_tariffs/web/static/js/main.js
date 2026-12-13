// Entry point: hash router, header, status banner and status polling.
import { h, clear, messageBox } from "./dom.js";
import { t, getLang, setLang, LANGS } from "./i18n.js";
import { setTimeZone, dateTime, isDate } from "./format.js";
import { fetchConfig, fetchStatus } from "./api.js";
import { NARROW } from "./charts.js";
import * as overview from "./views/overview.js";
import * as day from "./views/day.js";
import * as statusView from "./views/status.js";

const POLL_MS = 5 * 60 * 1000;

const els = {
  view: document.getElementById("view"),
  banner: document.getElementById("banner"),
  nav: document.getElementById("nav"),
  brand: document.getElementById("brand"),
  lang: document.getElementById("lang"),
};

const state = { config: null, status: null, lastSuccess: undefined, cleanup: null, token: 0, hash: null };

// ---- routing ----
function parseHash() {
  const [path, query = ""] = location.hash.replace(/^#/, "").split("?");
  const params = new URLSearchParams(query);
  const dayMatch = path.match(/^\/day\/(\d{4}-\d{2}-\d{2})$/);
  if (dayMatch && isDate(dayMatch[1])) return { name: "day", day: dayMatch[1], params };
  if (path === "/status") return { name: "status", params };
  return { name: "overview", params };
}

const navigate = (hash) => { location.hash = hash; };

async function renderRoute() {
  const route = parseHash();
  const token = ++state.token;
  // Re-renders of the same address (status poll, language, theme, phone rotation) keep the scroll position.
  const sameRoute = state.hash === location.hash;
  const scrollY = sameRoute ? window.scrollY : 0;
  state.hash = location.hash;
  state.cleanup?.();
  state.cleanup = null;
  clear(els.view);
  renderChrome(route.name);
  if (!state.config) return;
  if (!sameRoute) window.scrollTo(0, 0);

  const ctx = {
    config: state.config, params: route.params, day: route.day, navigate,
    cancelled: () => token !== state.token,
    setStatus: updateStatus,
  };
  const view = { overview, day, status: statusView }[route.name];
  try {
    const cleanup = await view.render(els.view, ctx);
    if (token === state.token) {
      state.cleanup = cleanup || null;
      if (sameRoute) window.scrollTo(0, scrollY);
    } else cleanup?.();
  } catch (err) {
    console.error(err);
    if (token === state.token) els.view.append(messageBox("error", t("error.load", { message: err.message })));
  }
}

// ---- header and banner ----
function renderChrome(active) {
  document.title = t("app.title");
  els.brand.textContent = t("app.title");
  els.nav.replaceChildren(
    h("a", { href: "#/", class: active !== "status" ? "active" : null }, t("nav.overview")),
    h("a", { href: "#/status", class: active === "status" ? "active" : null }, t("nav.status")));
  els.lang.replaceChildren(...Object.entries(LANGS).map(([code, { label }]) =>
    h("button", { type: "button", class: code === getLang() ? "active" : null, "aria-pressed": String(code === getLang()), onclick: () => switchLang(code) }, label)));
  renderBanner();
}

function renderBanner() {
  clear(els.banner);
  const status = state.status;
  if (!status) return;
  const failed = status.last_fetch && !status.last_fetch.ok;
  const stale = status.health.status === "stale";
  if (!failed && !stale) return;
  const text = failed
    ? t("banner.failed", { when: dateTime(status.last_fetch.finished_at), error: status.last_fetch.error || "?" })
    : t("banner.stale", { when: status.health.last_success ? dateTime(status.health.last_success) : t("common.never") });
  els.banner.append(h("div", { class: "banner warn", role: "alert" },
    h("span", {}, text), " ", h("a", { href: "#/status" }, t("banner.details"))));
}

function switchLang(code) {
  if (code === getLang()) return;
  setLang(code);
  renderRoute();
}

// ---- status polling ----
// Returns true when last_success changed since the previous status we saw.
function updateStatus(status) {
  const changed = state.lastSuccess !== undefined && state.lastSuccess !== status.health.last_success;
  state.status = status;
  state.lastSuccess = status.health.last_success;
  renderBanner();
  return changed;
}

async function poll() {
  try {
    const today = state.config.today;
    state.config = await fetchConfig(); // keeps "today" right if the page stays open past midnight
    const dayChanged = state.config.today !== today;
    if (updateStatus(await fetchStatus()) || dayChanged) renderRoute();
  } catch (err) {
    console.warn("status poll failed", err);
  }
}

// ---- start ----
async function start() {
  renderChrome("overview");
  els.view.append(messageBox("info", t("common.loading")));
  try {
    state.config = await fetchConfig();
  } catch (err) {
    clear(els.view).append(messageBox("error", t("error.config", { message: err.message })),
      h("button", { type: "button", onclick: () => location.reload() }, t("common.retry")));
    return;
  }
  setTimeZone(state.config.timezone);
  try { updateStatus(await fetchStatus()); } catch (err) { console.warn(err); }
  window.addEventListener("hashchange", renderRoute);
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", renderRoute);
  window.matchMedia(NARROW).addEventListener("change", renderRoute); // charts switch labels on phones
  setInterval(poll, POLL_MS);
  renderRoute();
}

start();
