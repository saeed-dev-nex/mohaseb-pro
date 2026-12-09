import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { build } from "esbuild";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// Load the real VinInput component with the existing build tool, with a
// minimal React stand-in whose useRef is inert: enough to invoke the
// component as a function and drive its input handlers directly.
async function loadVinInput() {
  const result = await build({
    entryPoints: [
      fileURLToPath(new URL("../src/components/VinInput.tsx", import.meta.url)),
    ],
    bundle: true,
    write: false,
    platform: "node",
    format: "cjs",
    packages: "external",
    logLevel: "silent",
  });
  const module = { exports: {} };
  const require = createRequire(new URL("../package.json", import.meta.url));
  const reactMock = {
    ...React,
    useRef: (initial) => ({ current: initial }),
  };
  vm.runInNewContext(result.outputFiles[0].text, {
    module,
    exports: module.exports,
    require: (name) => (name === "react" ? reactMock : require(name)),
  });
  return module.exports;
}

const { VinInput, normalizeVin, VIN_LENGTH } = await loadVinInput();

test("normalizeVin uppercases Latin and strips separators", () => {
  assert.equal(VIN_LENGTH, 17);
  assert.equal(normalizeVin("1hgcm82633a004352"), "1HGCM82633A004352");
  assert.equal(normalizeVin("1HG-CM82 633A004352"), "1HGCM82633A004352");
  assert.equal(normalizeVin(""), "");
});

test("normalizeVin maps Persian digits and keyboard letters to Latin", () => {
  assert.equal(normalizeVin("۱hgcm82633a004352"), "1HGCM82633A004352");
  // Same case the backend normaliser is tested with.
  assert.equal(normalizeVin("شسدبفhgcm82633a00"), "ASNFTHGCM82633A00");
});

test("VinInput renders 17 boxes and shows the current characters", () => {
  const html = renderToStaticMarkup(
    React.createElement(VinInput, {
      value: "1HGCM82633A004352",
      onChange: () => {},
    }),
  );
  assert.equal((html.match(/<input/g) || []).length, 17);
  assert.match(html, /value="1"/);
  assert.match(html, /value="G"/);
});

test("typing a Persian-keyboard character stores its Latin key", () => {
  const seen = [];
  const element = VinInput({ value: "", onChange: (v) => seen.push(v) });
  const boxes = element.props.children;
  assert.equal(boxes.length, 17);
  boxes[0].props.onChange({ target: { value: "ش" } });
  assert.deepEqual(seen, ["A"]);
});

test("pasting a full VIN fills the boxes from the focused one", () => {
  const seen = [];
  const element = VinInput({ value: "", onChange: (v) => seen.push(v) });
  const boxes = element.props.children;
  boxes[0].props.onPaste({
    preventDefault: () => {},
    clipboardData: { getData: () => "1hg-cm82633a004352" },
  });
  assert.deepEqual(seen, ["1HGCM82633A004352"]);
});

test("pasting over existing characters replaces them in place", () => {
  const seen = [];
  const element = VinInput({
    value: "1HGCM82633A004352",
    onChange: (v) => seen.push(v),
  });
  const boxes = element.props.children;
  boxes[3].props.onPaste({
    preventDefault: () => {},
    clipboardData: { getData: () => "zz" },
  });
  assert.deepEqual(seen, ["1HGZZ82633A004352"]);
});
