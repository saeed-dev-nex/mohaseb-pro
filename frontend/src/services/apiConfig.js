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
