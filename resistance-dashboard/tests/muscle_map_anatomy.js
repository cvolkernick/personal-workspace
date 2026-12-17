#!/usr/bin/env node
/** Anatomical muscle map: curved regions for every group, toggle/filter
 * markup, and list progress bars with target zone + 4w tick. */
"use strict";
const fs = require("fs");
const path = require("path");
const ROOT = path.join(__dirname, "..");
const HTML = fs.readFileSync(path.join(ROOT, "static", "index.html"), "utf8");
const SRC = fs.readFileSync(path.join(ROOT, "static", "app.js"), "utf8");

function assert(cond, message) {
  if (!cond) {
    console.error("FAIL:", message);
    process.exit(1);
  }
}

const card = HTML.slice(HTML.indexOf('id="muscle-sets-card"'), HTML.indexOf('id="steps-row"'));
assert(card.length > 1000, "muscle sets card present");

// Every volume group has at least one curved (bezier) region; the old
// blocky polygon paths (straight H/V segments only) are gone.
const GROUPS = [
  "chest", "front_delts", "side_delts", "rear_delts", "lats",
  "mid_upper_back", "traps", "biceps", "triceps", "quads", "hamstrings",
  "glutes", "calves", "abs", "lower_back", "adductors", "abductors",
];
for (const id of GROUPS) {
  const re = new RegExp(`class="body-region" data-muscle="${id}" d="([^"]+)"`, "g");
  const paths = [...card.matchAll(re)].map((m) => m[1]);
  assert(paths.length >= 1, id + " region present");
  for (const d of paths) {
    assert(d.includes("C"), id + " region is curved: " + d);
    assert(!/H\d|V\d/.test(d), id + " region has no blocky H/V segments: " + d);
  }
}
assert(card.includes('viewBox="0 0 240 512"'), "anatomical viewBox");
assert(card.includes("body-silhouette"), "neutral silhouette under regions");
assert(card.includes('id="muscle-sets-summary"'), "summary chips container");
for (const view of ["both", "front", "back"]) {
  assert(card.includes(`data-muscle-view="${view}"`), view + " toggle");
}
for (const state of ["under", "on", "over"]) {
  assert(card.includes(`data-muscle-filter="${state}"`), state + " legend filter");
}

// List rows render a progress bar (zone + fill + 4w tick) from body_map
// target bounds, and summary chips count states.
function extractFn(name) {
  const start = SRC.indexOf(`function ${name}`);
  assert(start >= 0, "missing function " + name);
  const brace = SRC.indexOf("{", start);
  let depth = 0;
  for (let i = brace; i < SRC.length; i++) {
    if (SRC[i] === "{") depth += 1;
    else if (SRC[i] === "}") {
      depth -= 1;
      if (depth === 0) return SRC.slice(start, i + 1);
    }
  }
  throw new Error("unclosed " + name);
}

const list = { innerHTML: "" };
const summary = { innerHTML: "" };
const ids = {
  "muscle-sets-list": list,
  "muscle-sets-sub": { textContent: "" },
  "muscle-sets-warning": { textContent: "" },
  "muscle-sets-summary": summary,
  "muscle-map-detail": { textContent: "" },
  "muscle-body-map": { dataset: {}, querySelectorAll() { return []; } },
};
const document = { getElementById(id) { return ids[id] || null; } };
const api = new Function(
  "document",
  `${extractFn("phaseBaroEsc")}
   ${extractFn("muscleMapColor")}
   ${extractFn("paintMuscleBodyMap")}
   ${extractFn("renderMuscleSets")}
   const $ = (id) => document.getElementById(id);
   return { renderMuscleSets };`
)(document);

api.renderMuscleSets({
  muscle_sets: {
    muscle_sets: {
      chest: { proper_sets: 5, target: "8–10+", trend_4w: 1.5 },
      glutes: { proper_sets: 5.5, target: "4", trend_4w: 4.88 },
      abs: { proper_sets: 0, target: "", trend_4w: null },
    },
    body_map: [
      { id: "chest", state: "under", sets: 5, target_min: 8, target_max: 10, detail: "chest 5 / 10" },
      { id: "glutes", state: "over", sets: 5.5, target_min: 4, target_max: 4, detail: "glutes 5.5 / 4" },
      { id: "abs", state: "gap", sets: 0, target_min: null, target_max: null, detail: "abs · no programmed lift" },
    ],
    budget: { cap: 21 },
    window: { start: "2026-12-11", end: "2026-12-17" },
  },
});
assert(list.innerHTML.includes('class="muscle-bar"'), "progress bar rendered");
assert(list.innerHTML.includes("muscle-bar-zone is-plus"), "plus target zone fades");
assert(list.innerHTML.includes("muscle-bar-avg"), "4w tick rendered");
assert((list.innerHTML.match(/muscle-bar"/g) || []).length === 2, "gap muscle has no bar");
assert(summary.innerHTML.includes("<strong>1</strong> under"), "summary under count");
assert(summary.innerHTML.includes("<strong>1</strong> over"), "summary over count");
assert(summary.innerHTML.includes("<strong>10.5</strong> total sets"), "summary total");

console.log("ok muscle_map_anatomy");
