// Formatting (P13). Numbers the app produces use ASCII digits (project rule); stored values
// are shown exactly as stored. Dates are Jalali by default, with Gregorian on demand.

/** @param {number|null|undefined} n */
export function num(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return 'نامشخص';
  return Number(n).toLocaleString('en-US', { maximumFractionDigits: 0 });
}

/** Estimated USD cost, always labelled by the caller as an estimate. */
/** @param {number|null|undefined} usd */
export function usd(usd) {
  if (usd === null || usd === undefined) return 'نامشخص';
  const digits = usd !== 0 && Math.abs(usd) < 0.01 ? 4 : 2;
  return `$${Number(usd).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: Math.max(digits, 4) })}`;
}

/** @param {number|null|undefined} n */
export function bytes(n) {
  if (n === null || n === undefined) return 'نامشخص';
  const units = ['B', 'KB', 'MB', 'GB'];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toLocaleString('en-US', { maximumFractionDigits: i ? 1 : 0 })} ${units[i]}`;
}

/** @param {number} a @param {number} b */
const div = (a, b) => Math.floor(a / b);

/**
 * Gregorian to Jalali (the standard 33-year arithmetic algorithm).
 * @param {number} gy @param {number} gm 1-12 @param {number} gd
 * @returns {[number, number, number]}
 */
export function toJalali(gy, gm, gd) {
  const gdm = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
  const gy2 = gm > 2 ? gy + 1 : gy;
  let days = 355666 + 365 * gy + div(gy2 + 3, 4) - div(gy2 + 99, 100) + div(gy2 + 399, 400) + gd + gdm[gm - 1];
  let jy = -1595 + 33 * div(days, 12053);
  days %= 12053;
  jy += 4 * div(days, 1461);
  days %= 1461;
  if (days > 365) {
    jy += div(days - 1, 365);
    days = (days - 1) % 365;
  }
  const jm = days < 186 ? 1 + div(days, 31) : 7 + div(days - 186, 30);
  const jd = 1 + (days < 186 ? days % 31 : (days - 186) % 30);
  return [jy, jm, jd];
}

const pad = (/** @type {number} */ n) => String(n).padStart(2, '0');

/**
 * Local date and time of an ISO timestamp, Jalali or Gregorian.
 * @param {string|null|undefined} iso @param {{gregorian?: boolean, time?: boolean}} [opt]
 */
export function date(iso, opt = {}) {
  if (!iso) return 'نامشخص';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'نامشخص';
  const time = opt.time === false ? '' : ` ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (opt.gregorian) return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}${time}`;
  const [y, m, day] = toJalali(d.getFullYear(), d.getMonth() + 1, d.getDate());
  return `${y}/${pad(m)}/${pad(day)}${time}`;
}

/** Days left of the 30-day Recently Deleted window. */
/** @param {string|null|undefined} deletedAt @param {number} [now] */
export function daysLeft(deletedAt, now = Date.now()) {
  if (!deletedAt) return null;
  const left = 30 - (now - new Date(deletedAt).getTime()) / 86400000;
  return Math.max(0, Math.ceil(left));
}

/** Masked display of a card, account or IBAN value: every digit but the last four. */
/** @param {string|null|undefined} value */
export function mask(value) {
  if (!value) return value || '';
  const digits = [...value].map((c, i) => (/\p{Nd}/u.test(c) ? i : -1)).filter((i) => i >= 0);
  const hide = new Set(digits.length > 4 ? digits.slice(0, -4) : digits);
  return [...value].map((c, i) => (hide.has(i) ? '•' : c)).join('');
}

/**
 * Mask identifier-like digit runs inside free text (card, account and sheba numbers: 10 or
 * more digits, optionally grouped by spaces or dashes); shorter numbers such as amounts
 * are left as they are. Display only: the stored text is unchanged.
 * @param {string} text
 */
export function maskText(text) {
  return (text || '').replace(/\p{Nd}(?:[ \-]?\p{Nd}){9,}/gu, (run) => mask(run));
}

/** YYYY-MM-DD in local time (for date inputs and API filters). */
/** @param {Date} d */
export function day(d) {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
