import test from "node:test";
import assert from "node:assert/strict";
import {
  clearAccessToken,
  createAccessRefresher,
  createTicketFetcher,
  getAccessToken,
  resolveApiBaseURL,
  setAccessToken,
} from "../src/services/apiConfig.js";
import { startVisibilityPoll } from "../src/utils/visibilityPoll.js";

test("API base preserves production protocol/port, supports relative config and dev/preview ports", () => {
  for (const [configured, page, expected] of [
    [
      undefined,
      "https://example.test:8443/customers/42",
      "https://example.test:8443/api/",
    ],
    [undefined, "http://192.0.2.1:5173/login", "http://192.0.2.1:8000/api/"],
    [undefined, "https://example.test:4173/", "https://example.test:8000/api/"],
    [
      "/api",
      "https://example.test:8443/login",
      "https://example.test:8443/api/",
    ],
    [
      "../gateway/api/",
      "https://example.test/app/login",
      "https://example.test/gateway/api/",
    ],
    [
      "https://api.example.test/v1/api",
      "https://example.test/",
      "https://api.example.test/v1/api/",
    ],
  ])
    assert.equal(resolveApiBaseURL(configured, new URL(page)), expected);
});

test("parallel 401s rotate once and late failures reuse the already refreshed access", async () => {
  let access = "old";
  let calls = 0;
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const refresh = createAccessRefresher({
    getAccess: () => access,
    refresh: async () => {
      calls++;
      await gate;
      return { access: "rotated" };
    },
    saveAccess: (value) => {
      access = value;
    },
  });
  const requests = Array.from({ length: 8 }, () => refresh("old"));
  await Promise.resolve();
  assert.equal(calls, 1);
  release();
  assert.deepEqual(await Promise.all(requests), Array(8).fill("rotated"));
  assert.equal(await refresh("old"), "rotated");
  assert.equal(calls, 1);
});

test("access token store is memory-only: set, read, overwrite and clear", () => {
  clearAccessToken();
  assert.equal(getAccessToken(), undefined);
  setAccessToken("token-1");
  assert.equal(getAccessToken(), "token-1");
  setAccessToken("token-2");
  assert.equal(getAccessToken(), "token-2");
  setAccessToken("");
  assert.equal(getAccessToken(), undefined);
  setAccessToken("token-3");
  clearAccessToken();
  assert.equal(getAccessToken(), undefined);
});

test("ticket fetcher returns the minted ticket without renewing", async () => {
  let renewals = 0;
  const fetchTicket = createTicketFetcher({
    mint: async () => "ticket-1",
    renew: async () => {
      renewals++;
    },
  });
  assert.equal(await fetchTicket(), "ticket-1");
  assert.equal(renewals, 0);
});

test("ticket fetcher renews the access token once when the first mint fails", async () => {
  let mints = 0;
  let renewals = 0;
  const fetchTicket = createTicketFetcher({
    mint: async () => {
      mints++;
      if (mints === 1) throw new Error("401: access expired");
      return "ticket-2";
    },
    renew: async () => {
      renewals++;
    },
  });
  assert.equal(await fetchTicket(), "ticket-2");
  assert.equal(mints, 2);
  assert.equal(renewals, 1);
});

test("ticket fetcher propagates failure when renewal or the retry fails", async () => {
  const renewFails = createTicketFetcher({
    mint: async () => {
      throw new Error("401");
    },
    renew: async () => {
      throw new Error("refresh cookie gone");
    },
  });
  await assert.rejects(renewFails(), /refresh cookie gone/);

  const retryFails = createTicketFetcher({
    mint: async () => {
      throw new Error("401 again");
    },
    renew: async () => {},
  });
  await assert.rejects(retryFails(), /401 again/);
});

test("malformed refresh responses never save access and a failed flight can retry", async () => {
  let calls = 0;
  const saved = [];
  const refresh = createAccessRefresher({
    getAccess: () => "old",
    refresh: async () =>
      ++calls === 1 ? { detail: "invalid" } : { access: "new" },
    saveAccess: (value) => saved.push(value),
  });
  await assert.rejects(refresh("old"), /Invalid token refresh/);
  assert.deepEqual(saved, []);
  assert.equal(await refresh("old"), "new");
});

test("visibility polling uses 15s/60s intervals, never overlaps, aborts and suppresses rescheduling on teardown", async () => {
  let visibility;
  let pending;
  let calls = 0;
  let signal;
  const timers = new Map();
  let sequence = 0;
  const document = {
    hidden: false,
    addEventListener: (_, callback) => {
      visibility = callback;
    },
    removeEventListener: () => {
      visibility = undefined;
    },
  };
  const stop = startVisibilityPoll(
    async (value) => {
      signal = value;
      calls++;
      await new Promise((resolve) => {
        pending = resolve;
      });
    },
    {
      document,
      setTimeout: (callback, delay) => {
        const id = ++sequence;
        timers.set(id, { callback, delay });
        return id;
      },
      clearTimeout: (id) => timers.delete(id),
    },
  );
  visibility();
  visibility();
  assert.equal(calls, 1);
  pending();
  await new Promise(setImmediate);
  assert.equal([...timers.values()][0].delay, 15000);
  document.hidden = true;
  visibility();
  assert.equal([...timers.values()][0].delay, 60000);
  document.hidden = false;
  visibility();
  assert.equal(calls, 2);
  stop();
  assert.equal(signal.aborted, true);
  pending();
  await new Promise(setImmediate);
  assert.equal(timers.size, 0);
  assert.equal(visibility, undefined);
});
