// This module stays plain JavaScript because the node --test suites import
// it (and the other src/utils helpers) by their ".js" path; the JSDoc types
// below are what TypeScript consumers (services/api.ts) check against.

/**
 * Keep the browser's scheme and production port (including HTTPS proxies).
 * @param {string | undefined} configured
 * @param {{ href: string, port: string }} location
 * @returns {string}
 */
export function resolveApiBaseURL(configured, location) {
  const url = configured
    ? new URL(configured, location.href)
    : new URL("/api/", location.href);
  if (!configured && ["5173", "4173"].includes(location.port))
    url.port = "8000";
  url.pathname = `${url.pathname.replace(/\/+$/, "")}/`;
  url.search = "";
  url.hash = "";
  return url.toString();
}

/**
 * In-memory access-token store (issue #38). The access token used to
 * live in a JavaScript-readable cookie, where any XSS could steal and
 * replay it for its full lifetime. It now exists only in this module
 * variable: gone when the tab closes, never written to persistent
 * storage, and re-minted on every page load from the httpOnly refresh
 * cookie via the session bootstrap (see restoreSession in api.ts).
 */
let currentAccessToken;

/** @returns {string | undefined} */
export function getAccessToken() {
  return currentAccessToken;
}

/** @param {string | undefined | null} token */
export function setAccessToken(token) {
  currentAccessToken = token || undefined;
}

export function clearAccessToken() {
  currentAccessToken = undefined;
}

/**
 * Mint a WebSocket ticket, renewing the access token once if the first
 * mint fails (the in-memory token may have expired since page load).
 * @param {{
 *   mint: () => Promise<string>,
 *   renew: () => Promise<unknown>,
 * }} deps
 * @returns {() => Promise<string>}
 */
export function createTicketFetcher({ mint, renew }) {
  return async () => {
    try {
      return await mint();
    } catch {
      await renew();
      return mint();
    }
  };
}

/**
 * A failed request can arrive after another request already rotated the cookie.
 * @param {{
 *   getAccess: () => string | undefined,
 *   refresh: () => Promise<{ access: string }>,
 *   saveAccess: (access: string) => void,
 * }} deps
 * @returns {(failedAccess: string | undefined) => Promise<string>}
 */
export function createAccessRefresher({ getAccess, refresh, saveAccess }) {
  let pending;
  return async (failedAccess) => {
    const current = getAccess();
    if (current && current !== failedAccess) return current;
    if (!pending) {
      pending = Promise.resolve()
        .then(refresh)
        .then((data) => {
          if (typeof data?.access !== "string" || !data.access.trim()) {
            throw new Error("Invalid token refresh response");
          }
          saveAccess(data.access);
          return data.access;
        })
        .finally(() => {
          pending = undefined;
        });
    }
    return pending;
  };
}
