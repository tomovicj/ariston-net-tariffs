// Number, percent, money and date helpers built on the active locale.
// Calendar dates are plain "YYYY-MM-DD" strings; date math is done in UTC so the
// browser's own time zone can never shift a day.
import { getLocale, t } from "./i18n.js";

let zone = undefined; // IANA zone of the installation, set from /api/config
export const setTimeZone = (tz) => { zone = tz; };

const nf = (digits) => new Intl.NumberFormat(getLocale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });

export const num = (n, digits = 2) => (n == null ? "–" : nf(digits).format(n));
export const kwh = (n, digits = 2) => (n == null ? "–" : `${num(n, digits)} kWh`);
export const percent = (share) => (share == null ? "–" : new Intl.NumberFormat(getLocale(), { style: "percent", maximumFractionDigits: 0 }).format(share));
export const money = (n) => (n == null ? "–" : num(n, 2));

// ---- plain-date helpers ----
const toUTC = (iso) => {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d));
};
const fromUTC = (date) => date.toISOString().slice(0, 10);

export const isDate = (s) => /^\d{4}-\d{2}-\d{2}$/.test(s || "") && fromUTC(toUTC(s)) === s;
export const addDays = (iso, n) => fromUTC(new Date(toUTC(iso).getTime() + n * 86400000));
export const diffDays = (a, b) => Math.round((toUTC(b) - toUTC(a)) / 86400000);
export const firstOfMonth = (iso) => `${iso.slice(0, 7)}-01`;
export const lastOfMonth = (iso) => {
  const d = toUTC(iso);
  return fromUTC(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)));
};
export const addMonths = (iso, n) => {
  const d = toUTC(iso);
  return fromUTC(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + n, 1)));
};

export function dateRange(from, to) {
  const days = [];
  for (let d = from; d <= to; d = addDays(d, 1)) days.push(d);
  return days;
}

const dateFmt = (opts) => new Intl.DateTimeFormat(getLocale(), { timeZone: "UTC", ...opts });
export const shortDate = (iso) => dateFmt({ day: "2-digit", month: "2-digit" }).format(toUTC(iso));
export const weekdayDate = (iso) => dateFmt({ weekday: "short", day: "2-digit", month: "2-digit", year: "numeric" }).format(toUTC(iso));
export const longDate = (iso) => dateFmt({ weekday: "long", day: "numeric", month: "long", year: "numeric" }).format(toUTC(iso));
export const monthName = (iso) => dateFmt({ month: "long", year: "numeric" }).format(toUTC(iso));

// Chart/table label for a period returned by the API (group = day | week | month).
export function periodLabel(item, group) {
  if (group === "day") return weekdayDate(item.day);
  if (group === "month") {
    // A month cut by the range says which days it covers.
    return item.partial ? `${monthName(item.start)} (${shortDate(item.start)} – ${shortDate(item.end)})` : monthName(item.start);
  }
  const [year, week] = item.period.split("-W");
  return `${year} ${t("common.weekShort")}${week} (${shortDate(item.start)} – ${shortDate(item.end)})`;
}

// Two-line chart axis label for a period. `key` groups ticks whose second line is the same
// (month of a day, year of a month); `anchor` marks preferred ticks when not all fit (Mondays).
export function periodTick(item, group) {
  if (group === "day") {
    const d = toUTC(item.day);
    return { main: String(d.getUTCDate()), sub: dateFmt({ month: "short" }).format(d), key: item.day.slice(0, 7), anchor: d.getUTCDay() === 1 };
  }
  if (group === "month") {
    return { main: dateFmt({ month: "short" }).format(toUTC(item.start)), sub: item.start.slice(0, 4), key: item.start.slice(0, 4), anchor: true };
  }
  return { main: `${t("common.weekShort")}${item.period.split("-W")[1]}`, sub: shortDate(item.start), key: item.start, anchor: true };
}

// Shorter label for narrow screens.
export function periodShort(item, group) {
  if (group === "day") return dateFmt({ weekday: "short", day: "2-digit", month: "2-digit" }).format(toUTC(item.day));
  if (group === "month") return dateFmt({ month: "short", year: "numeric" }).format(toUTC(item.start));
  return `${t("common.weekShort")}${item.period.split("-W")[1]} (${shortDate(item.start)})`;
}

// ---- timestamps ----
export const clock = (isoWithOffset) => isoWithOffset.slice(11, 16); // local HH:MM as sent by the API

export const dateTime = (iso) =>
  new Intl.DateTimeFormat(getLocale(), { timeZone: zone, dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));

export function relativeTime(iso, now = Date.now()) {
  const seconds = Math.round((new Date(iso).getTime() - now) / 1000);
  const rtf = new Intl.RelativeTimeFormat(getLocale(), { numeric: "auto" });
  const units = [["day", 86400], ["hour", 3600], ["minute", 60]];
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size) return rtf.format(Math.trunc(seconds / size), unit);
  }
  return rtf.format(0, "second");
}
