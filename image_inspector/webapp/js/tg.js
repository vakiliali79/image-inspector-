// Minimal bridge to the Telegram Mini App host (P13, Q7 fallback).
//
// Telegram's own `telegram-web-app.js` carries no licence statement, so it is not vendored
// (Plan §14.2, Q7: no redistribution without a confirmed licence) and nothing is loaded
// from telegram.org. This file is our own code. It speaks the documented Mini App event
// protocol (core.telegram.org/api/web-events) and implements only the events we use.
//
// - Launch parameters come from the URL fragment (`tgWebAppData`, `tgWebAppVersion`,
//   `tgWebAppThemeParams`, `tgWebAppPlatform`).
// - Outgoing events: `window.TelegramWebviewProxy.postEvent` (mobile and desktop), else
//   `postMessage` to the parent (web clients, iframe).
// - Incoming events: the host calls `window.Telegram.WebView.receiveEvent(type, data)`
//   (mobile and desktop) or posts `{eventType, eventData}` from https://web.telegram.org.
//   Messages from any other origin are ignored.
// - No eval and no dynamic code: event data is plain JSON.

const WEB_ORIGIN = 'https://web.telegram.org';
/** @type {Map<string, Set<(data: any) => void>>} */
const handlers = new Map();

/** @param {string} hash */
function parseHash(hash) {
  /** @type {Record<string, string>} */
  const out = {};
  const text = hash.replace(/^#/, '');
  if (!text) return out;
  for (const part of text.split('&')) {
    const i = part.indexOf('=');
    const key = decodeURIComponent(i < 0 ? part : part.slice(0, i));
    const value = i < 0 ? '' : decodeURIComponent(part.slice(i + 1).replace(/\+/g, '%20'));
    out[key] = value;
  }
  return out;
}

const params = parseHash(location.hash);
// The launch data can mint a session, so it is kept in memory only (never in storage).
// The app never changes the URL fragment, so a reload inside Telegram keeps it.

/** @returns {Record<string, string>} */
function themeParams() {
  try {
    return params.tgWebAppThemeParams ? JSON.parse(params.tgWebAppThemeParams) : {};
  } catch (_) {
    return {};
  }
}

/** @param {string} a @param {string} b */
function versionAtLeast(a, b) {
  const x = a.split('.').map(Number);
  const y = b.split('.').map(Number);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (x[i] || 0) - (y[i] || 0);
    if (d) return d > 0;
  }
  return true;
}

/** @param {string} type @param {unknown} [data] */
function postEvent(type, data) {
  const payload = data === undefined ? '' : JSON.stringify(data);
  const proxy = /** @type {any} */ (window).TelegramWebviewProxy;
  if (proxy && typeof proxy.postEvent === 'function') {
    proxy.postEvent(type, payload);
    return true;
  }
  if (window.parent && window.parent !== window) {
    window.parent.postMessage(JSON.stringify({ eventType: type, eventData: data }), WEB_ORIGIN);
    return true;
  }
  return false;
}

/** @param {string} type @param {any} data */
function receive(type, data) {
  const set = handlers.get(type);
  if (set) for (const fn of [...set]) fn(data);
}

const w = /** @type {any} */ (window);
w.Telegram = w.Telegram || {};
w.Telegram.WebView = { receiveEvent: receive };
window.addEventListener('message', (event) => {
  if (event.origin !== WEB_ORIGIN || typeof event.data !== 'string') return;
  try {
    const msg = JSON.parse(event.data);
    if (msg && typeof msg.eventType === 'string') receive(msg.eventType, msg.eventData);
  } catch (_) { /* not ours */ }
});

export const tg = {
  initData: params.tgWebAppData || '',
  version: params.tgWebAppVersion || '6.0',
  platform: params.tgWebAppPlatform || 'unknown',
  theme: themeParams(),
  /** Inside a Telegram client (host bridge present). */
  get inTelegram() {
    return Boolean(w.TelegramWebviewProxy) || (window.parent !== window && Boolean(params.tgWebAppData));
  },
  /** @param {string} v */
  supports(v) {
    return this.inTelegram && versionAtLeast(this.version, v);
  },
  /** @param {string} type @param {(data: any) => void} fn */
  on(type, fn) {
    if (!handlers.has(type)) handlers.set(type, new Set());
    handlers.get(type)?.add(fn);
    return () => handlers.get(type)?.delete(fn);
  },
  ready() {
    postEvent('web_app_ready');
    postEvent('web_app_expand');
    if (this.supports('8.0')) {
      postEvent('web_app_request_safe_area');
      postEvent('web_app_request_content_safe_area');
    }
    postEvent('web_app_request_theme');
  },
  /** @param {boolean} visible */
  backButton(visible) {
    if (this.supports('6.1')) postEvent('web_app_setup_back_button', { is_visible: visible });
  },
  /** @param {'light'|'medium'|'heavy'|'success'|'warning'|'error'|'selection'} kind */
  haptic(kind) {
    if (!this.supports('6.1')) return;
    if (kind === 'selection') postEvent('web_app_trigger_haptic_feedback', { type: 'selection_change' });
    else if (kind === 'success' || kind === 'warning' || kind === 'error') {
      postEvent('web_app_trigger_haptic_feedback', { type: 'notification', notification_type: kind });
    } else postEvent('web_app_trigger_haptic_feedback', { type: 'impact', impact_style: kind });
  },
  /**
   * Native confirmation popup (Bot API 6.2). Resolves with the pressed button ID, or
   * null when the popup is unavailable (the caller then shows its own dialog).
   * @param {{title?: string, message: string, ok: string, cancel: string, destructive?: boolean}} p
   * @returns {Promise<boolean|null>}
   */
  confirm(p) {
    if (!this.supports('6.2')) return Promise.resolve(null);
    return new Promise((resolve) => {
      const off = this.on('popup_closed', (data) => {
        off();
        resolve(Boolean(data && data.button_id === 'ok'));
      });
      postEvent('web_app_open_popup', {
        title: (p.title || '').slice(0, 64),
        message: p.message.slice(0, 256),
        buttons: [
          { id: 'ok', type: p.destructive ? 'destructive' : 'default', text: p.ok },
          { id: 'cancel', type: 'cancel' },
        ],
      });
    });
  },
  /**
   * Download a file through the client (Bot API 8.0); false when unsupported.
   * @param {string} url absolute https URL @param {string} fileName
   */
  download(url, fileName) {
    if (!this.supports('8.0')) return false;
    return postEvent('web_app_request_file_download', { url, file_name: fileName });
  },
  /** @param {string} color */
  setHeaderColor(color) {
    if (this.supports('6.1')) postEvent('web_app_set_header_color', { color });
  },
  /** Client background behind the Mini App (no seam while it loads or overscrolls). @param {string} color */
  setBackgroundColor(color) {
    if (this.supports('6.1')) postEvent('web_app_set_background_color', { color });
  },
  /** @param {string} color */
  setBottomBarColor(color) {
    if (this.supports('7.10')) postEvent('web_app_set_bottom_bar_color', { color });
  },
};
