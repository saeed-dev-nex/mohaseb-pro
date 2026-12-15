import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { build } from "esbuild";

// Load the real TypeScript date utilities with the existing build tool,
// the same way the VIN input test loads its component.
async function loadPersian() {
  const result = await build({
    entryPoints: [
      fileURLToPath(new URL("../src/utils/persian.ts", import.meta.url)),
    ],
    bundle: true,
    write: false,
    platform: "node",
    format: "cjs",
    logLevel: "silent",
  });
  const module = { exports: {} };
  const require = createRequire(new URL("../package.json", import.meta.url));
  vm.runInNewContext(result.outputFiles[0].text, {
    module,
    exports: module.exports,
    require,
  });
  return module.exports;
}

const { jalaliMonthRangeISO, jalaliPrevMonthRangeISO } = await loadPersian();

test("current Jalali month range covers آذر ۱۴۰۵ end to end", () => {
  // 15 Dec 2026 is 24 آذر ۱۴۰۵; آذر runs 22 Nov – 21 Dec 2026.
  assert.deepEqual(
    { ...jalaliMonthRangeISO(new Date(2026, 11, 15)) },
    {
      from: "2026-11-22",
      to: "2026-12-21",
    },
  );
  // The month's own first and last days map to the same range.
  assert.deepEqual(
    { ...jalaliMonthRangeISO(new Date(2026, 10, 22)) },
    {
      from: "2026-11-22",
      to: "2026-12-21",
    },
  );
  assert.deepEqual(
    { ...jalaliMonthRangeISO(new Date(2026, 11, 21)) },
    {
      from: "2026-11-22",
      to: "2026-12-21",
    },
  );
});

test("month range rolls over the Jalali year boundary", () => {
  // 20 Mar 2027 is 29 اسفند ۱۴۰۵; اسفند ۱۴۰۵ runs 20 Feb – 20 Mar 2027
  // and فروردین ۱۴۰۶ starts 21 Mar 2027.
  assert.deepEqual(
    { ...jalaliMonthRangeISO(new Date(2027, 2, 20)) },
    {
      from: "2027-02-20",
      to: "2027-03-20",
    },
  );
  assert.deepEqual(
    { ...jalaliMonthRangeISO(new Date(2027, 2, 21)) },
    {
      from: "2027-03-21",
      to: "2027-04-20",
    },
  );
});

test("previous month range ends the day before this month starts", () => {
  const prev = jalaliPrevMonthRangeISO(new Date(2026, 11, 15));
  const current = jalaliMonthRangeISO(new Date(2026, 11, 15));
  assert.deepEqual({ ...prev }, { from: "2026-10-23", to: "2026-11-21" });
  assert.ok(prev.to < current.from);
});
