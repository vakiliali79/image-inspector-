// API client (P13). The session token lives in this module's memory only: never in
// localStorage, sessionStorage, cookies or the URL.

const BASE = '/api/v1';
const TIMEOUT_MS = 20000;

export class ApiError extends Error {
  /** @param {number} status @param {string} code */
  constructor(status, code) {
    super(code);
    this.status = status;
    this.code = code;
  }
}

/** @type {string|null} */
let token = null;
let initData = '';
/** @type {Promise<void>|null} */
let starting = null;

/** @param {string} data */
export function setInitData(data) {
  initData = data;
}

export function signedIn() {
  return token !== null;
}

async function startSession() {
  if (!initData) throw new ApiError(401, 'no_init_data');
  const resp = await send('POST', '/session', { init_data: initData }, false);
  const body = await resp.json();
  token = String(body.token);
}

/** Ensure a session; concurrent callers share one start. */
export function ensureSession() {
  if (token) return Promise.resolve();
  if (!starting) {
    starting = startSession().finally(() => {
      starting = null;
    });
  }
  return starting;
}

/**
 * @param {string} method @param {string} path @param {unknown} body
 * @param {boolean} auth
 */
async function send(method, path, body, auth) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  /** @type {Record<string, string>} */
  const headers = {};
  if (auth && token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let resp;
  try {
    resp = await fetch(BASE + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
      credentials: 'omit',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
    });
  } catch (err) {
    const aborted = err instanceof DOMException && err.name === 'AbortError';
    throw new ApiError(0, aborted ? 'timeout' : navigator.onLine === false ? 'offline' : 'network');
  } finally {
    clearTimeout(timer);
  }
  if (!resp.ok) {
    let code = 'http_error';
    try {
      const data = await resp.json();
      if (data && typeof data.error === 'string') code = data.error;
    } catch (_) { /* not JSON */ }
    throw new ApiError(resp.status, code);
  }
  return resp;
}

/**
 * Authenticated request; on 401 a new session is started once from the launch data
 * (its own one-hour validity still applies) and the request is repeated.
 * @param {string} method @param {string} path @param {unknown} [body]
 */
async function authed(method, path, body) {
  await ensureSession();
  try {
    return await send(method, path, body, true);
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      token = null;
      await ensureSession();
      return send(method, path, body, true);
    }
    throw err;
  }
}

export const api = {
  /** @param {string} path */
  async get(path) {
    return (await authed('GET', path)).json();
  },
  /** @param {string} path @param {unknown} [body] */
  async post(path, body) {
    return (await authed('POST', path, body === undefined ? {} : body)).json();
  },
  /** @param {string} path @param {unknown} body */
  async patch(path, body) {
    return (await authed('PATCH', path, body)).json();
  },
  /** An authorised image fetch, returned as an object URL (revoke when done). */
  /** @param {string} path */
  async objectUrl(path) {
    const resp = await authed('GET', path);
    return URL.createObjectURL(await resp.blob());
  },
  async signOut() {
    if (!token) return;
    try {
      await send('DELETE', '/session', undefined, true);
    } catch (_) { /* best effort */ }
    token = null;
  },
  /** Forget the session (used after delete-all). */
  forget() {
    token = null;
  },
};

/** @param {string} path query helper @param {Record<string, unknown>} q */
export function withQuery(path, q) {
  const parts = [];
  for (const [k, v] of Object.entries(q)) {
    if (v === undefined || v === null || v === '') continue;
    parts.push(`${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`);
  }
  return parts.length ? `${path}?${parts.join('&')}` : path;
}
