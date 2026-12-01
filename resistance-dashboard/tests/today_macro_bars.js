#!/usr/bin/env node
/**
 * Today #nutrition-stats tiles: daily-target bar width, leftover copy, over hatch.
 * Extracts fillMacroSplit from app.js. Does not write logs, targets, or phase.
 */
"use strict";

const fs = require("fs");
const path = require("path");

const SRC = fs.readFileSync(
  path.join(__dirname, "..", "static", "app.js"),
  "utf8"
);

function extractFn(name) {
  let start = SRC.indexOf(`function ${name}`);
  if (start < 0) throw new Error("missing function " + name);
  const brace = SRC.indexOf("{", start);
  let depth = 0;
  for (let i = brace; i < SRC.length; i++) {
    const ch = SRC[i];
    if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) return SRC.slice(start, i + 1);
    }
  }
  throw new Error("unclosed function " + name);
}

function loadFn(name, prelude) {
  return new Function(`${prelude || ""}; ${extractFn(name)}; return ${name};`)();
}

function assert(cond, msg) {
  if (!cond) {
    console.error("FAIL:", msg);
    process.exit(1);
  }
}

const fillMacroSplit = loadFn("fillMacroSplit", extractFn("fmtNum"));

function el(id) {
  return { id, innerHTML: "" };
}

function widthOf(html) {
  const m = html.match(/style="width:([0-9.]+)%"/);
  return m ? Number(m[1]) : null;
}

function assertWidthAtMost100(html, label) {
  const widths = [...html.matchAll(/style="width:([0-9.]+)%"/g)].map((m) => Number(m[1]));
  assert(widths.length > 0, label + " has a fill width");
  widths.forEach((w) => {
    assert(w <= 100, label + " width " + w + " exceeds 100");
  });
  assert(!/style="width:(?:10[1-9]|1[1-9]\d|[2-9]\d{2,})(?:\.\d+)?%"/.test(html), label + " wrote a width over 100");
}

const zero = el("stat-protein");
fillMacroSplit(zero, 0, 170, "g", null, null);
assert(widthOf(zero.innerHTML) === 0, "zero fill is 0%, got " + widthOf(zero.innerHTML));
assert(zero.innerHTML.includes(">0<") || zero.innerHTML.includes(">0</span>"), "zero logged figure");
assert(zero.innerHTML.includes("/ 170 g"), "zero shows target grams: " + zero.innerHTML);
assert(zero.innerHTML.includes("170 g left"), "zero leftover: " + zero.innerHTML);
assert(!zero.innerHTML.includes("is-over"), "zero has no over hatch");
assert(!zero.innerHTML.includes("over-pill"), "zero has no Over pill");
assert(zero.innerHTML.includes('aria-valuenow="0"'), "zero aria now");
assert(zero.innerHTML.includes('aria-valuemax="170"'), "zero aria max stays the target");

const partial = el("stat-protein");
fillMacroSplit(partial, 129, 170, "g", 25.8, 27.6);
assert(widthOf(partial.innerHTML) === 75.9, "partial fill ~75.9%, got " + widthOf(partial.innerHTML));
assert(partial.innerHTML.includes("41 g left"), "partial leftover: " + partial.innerHTML);
assert(partial.innerHTML.includes("25.8% vs 27.6% kcal"), "partial kcal share");
assert(!partial.innerHTML.includes("is-over"), "partial has no over hatch");
assert(!partial.innerHTML.includes("over-pill"), "partial has no Over pill");
assertWidthAtMost100(partial.innerHTML, "partial");

const exact = el("stat-fat");
fillMacroSplit(exact, 65, 65, "g", 23.8, 23.8);
assert(widthOf(exact.innerHTML) === 100, "exact fill is 100%, got " + widthOf(exact.innerHTML));
assert(exact.innerHTML.includes(">on target<"), "exact leftover: " + exact.innerHTML);
assert(!exact.innerHTML.includes("is-over"), "exact has no over hatch");
assert(!exact.innerHTML.includes("over-pill"), "exact has no Over pill");
assert(!exact.innerHTML.includes("macro-split-delta over"), "exact is not the over text class");

const over = el("stat-fat");
fillMacroSplit(over, 72, 65, "g", 31.3, 23.8);
assert(widthOf(over.innerHTML) === 100, "over fill clamps at 100%, got " + widthOf(over.innerHTML));
assert(!over.innerHTML.includes("110"), "over does not write 110.8%: " + over.innerHTML);
assert(over.innerHTML.includes("+7 g over"), "over leftover: " + over.innerHTML);
assert(over.innerHTML.includes("macro-progress-track is-over"), "over track hatch class");
assert(over.innerHTML.includes("macro-progress-fill macro-fat is-over"), "over fill hatch class");
assert(over.innerHTML.includes('class="over-pill">Over<'), "over pill");
assert(over.innerHTML.includes('aria-valuenow="72"'), "over aria now is logged");
assert(over.innerHTML.includes('aria-valuemax="65"'), "over aria max stays the target");
assert(over.innerHTML.includes('role="progressbar"'), "over is a progressbar");
assertWidthAtMost100(over.innerHTML, "over");

const cals = el("stat-calories");
fillMacroSplit(cals, 0, 500, "", 0, null, { pctSuffix: " target hit" });
assert(widthOf(cals.innerHTML) === 0, "calorie zero fill");
assert(cals.innerHTML.includes("0% target hit"), "calorie zero target hit: " + cals.innerHTML);
assert(cals.innerHTML.includes("500 left"), "calorie leftover has no gram unit: " + cals.innerHTML);
assert(cals.innerHTML.includes("macro-progress-fill macro-cals"), "calorie fill class");
assert(!cals.innerHTML.includes("is-over"), "calorie zero is not over");

const missingLogged = el("stat-carbs");
fillMacroSplit(missingLogged, null, 170, "g", null, null);
assert(missingLogged.innerHTML.includes("—"), "missing logged keeps an em dash");
assert(!missingLogged.innerHTML.includes('role="progressbar"'), "missing logged has no bar values");
assert(!missingLogged.innerHTML.includes("style=\"width:"), "missing logged has no fill");
assert(!missingLogged.innerHTML.includes(" g left"), "missing logged invents no leftover");

const missingTarget = el("stat-carbs");
fillMacroSplit(missingTarget, 12, null, "g", null, null);
assert(missingTarget.innerHTML.includes("—"), "missing target keeps an em dash");
assert(!missingTarget.innerHTML.includes('role="progressbar"'), "missing target has no bar");
assert(!missingTarget.innerHTML.includes("style=\"width:"), "missing target has no fill");

function between(source, startMark, endMark) {
  const start = source.indexOf(startMark);
  const end = source.indexOf(endMark, start + startMark.length);
  if (start < 0 || end < 0) throw new Error("missing slice " + startMark + " .. " + endMark);
  return source.slice(start, end);
}

const render = between(SRC, "function renderNutritionStatTiles", "function renderNutritionMicros");
const at = (id) => render.indexOf('$("' + id + '")');
assert(at("stat-calories") >= 0 && at("stat-calories") < at("stat-carbs"), "fill calories before carbs");
assert(at("stat-carbs") < at("stat-protein"), "fill carbs before protein");
assert(at("stat-protein") < at("stat-fat"), "fill protein before fat");

const pace = between(SRC, "function progressRow", "function fillMacroSplit");
assert(pace.includes("macro-pace-track"), "kitchen pace still uses the pace track");
assert(!pace.includes("is-over"), "kitchen pace does not use the today over hatch");
assert(!pace.includes("over-pill"), "kitchen pace does not use the Over pill");

const micros = between(SRC, "function renderNutritionMicros", "function fmtNumShort");
assert(micros.includes("Fiber · Sodium · Sugar"), "micros heading unchanged");
assert(micros.includes("microChipHtml"), "micros still use split chips");
assert(!micros.includes("macro-progress-fill"), "micros are not daily bars");
assert(!micros.includes("over-pill"), "micros do not gain an Over pill");

console.log("ok today-macro-bars");
