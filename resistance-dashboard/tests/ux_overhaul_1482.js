#!/usr/bin/env node
/** FitDash UX overhaul (#1482) JS tests */
"use strict";
const fs = require("fs");
const path = require("path");
const ROOT = path.join(__dirname, "..");
const SRC = fs.readFileSync(path.join(ROOT, "static", "app.js"), "utf8");

function assert(cond, msg) {
  if (!cond) { console.error("FAIL:", msg); process.exit(1); }
}

function extractFn(name) {
  const start = SRC.indexOf("function " + name);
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

// 1. Target-shift badge test
const badgeEl = { hidden: true, innerHTML: "" };
const env1 = new Function("$", "escQuest", [
  extractFn("formatShortMonthDay"),
  extractFn("formatSignedDelta"),
  extractFn("renderTargetShiftBadge"),
  "return { renderTargetShiftBadge };",
].join("\n"))((id) => (id === "today-target-shift-badge" ? badgeEl : null), (s) => String(s == null ? "" : s));

env1.renderTargetShiftBadge({ nutrition_store: { targets: { calories: 2650 } } });
assert(badgeEl.hidden === true, "badge hidden when no prior_targets");

env1.renderTargetShiftBadge({
  nutrition_store: {
    targets: {
      calories: 2650, protein_g: 200, carbs_g: 280, fat_g: 81, phase: "slow_bulk",
      prior_targets: { calories: 2400, protein_g: 190, carbs_g: 240, fat_g: 75, phase: "maintain", changed_at: "2026-12-14T15:00:00Z" },
    },
  },
});
assert(badgeEl.hidden === false, "badge visible when prior_targets present");
assert(badgeEl.innerHTML.includes("Target updated 12/14: 2,650 kcal (+250)"), "badge summary exact: " + badgeEl.innerHTML);
assert(badgeEl.innerHTML.includes("maintain") && badgeEl.innerHTML.includes("slow_bulk"), "phase shift present");
assert(badgeEl.innerHTML.includes("Nourish"), "Nourish rule note present");

// 2. Muscle sets Rolling-7d vs Mon-Sun + zero-set Under chip + Show X zero-set muscles toggle
const listEl = { innerHTML: "" };
const sumEl = { innerHTML: "" };
const subEl = { textContent: "" };
const zeroBarEl = { innerHTML: "" };
const env2 = new Function("$", "phaseBaroEsc", [
  extractFn("muscleMapColor"),
  extractFn("muscleWindowReport"),
  extractFn("paintMuscleBodyMap"),
  extractFn("renderMuscleSets"),
  "return { paintMuscleBodyMap, renderMuscleSets };",
].join("\n"))(
  (id) => (id === "muscle-sets-list" ? listEl : id === "muscle-sets-summary" ? sumEl : id === "muscle-sets-sub" ? subEl : id === "muscle-sets-zero-bar" ? zeroBarEl : null),
  (s) => String(s == null ? "" : s)
);

const sampleData = {
  muscle_sets: {
    window: { start: "2026-12-15", end: "2026-12-21" },
    week_window: { start: "2026-12-21", end: "2026-12-27" },
    budget: { cap: 60 },
    muscle_sets: {
      chest: { proper_sets: 9, monday_to_date: 3, target: "8–10" },
      lats: { proper_sets: 0, monday_to_date: 0, target: "8–10" },
      abs: { proper_sets: 0, monday_to_date: 0, target: "4+" },
    },
    body_map: [
      { id: "chest", state: "on", sets: 9, target_min: 8, target_max: 10 },
      { id: "lats", state: "under", sets: 0, target_min: 8, target_max: 10 },
      { id: "abs", state: "under", sets: 0, target_min: 4, target_max: 10 },
    ],
    body_map_week: [
      { id: "chest", state: "under", sets: 3, target_min: 8, target_max: 10 },
      { id: "lats", state: "under", sets: 0, target_min: 8, target_max: 10 },
      { id: "abs", state: "under", sets: 0, target_min: 4, target_max: 10 },
    ],
  },
};

env2.renderMuscleSets(sampleData);
assert(sumEl.innerHTML.includes("<strong>2</strong> under"), "zero-set muscles counted in Under chip: " + sumEl.innerHTML);
assert(zeroBarEl.innerHTML.includes("Show 2 zero-set muscles"), "zero-set toggle rendered: " + zeroBarEl.innerHTML);
assert(subEl.textContent.includes("Last 7 days"), "default window is Rolling 7d");

env2.paintMuscleBodyMap.ui.window = "week";
env2.renderMuscleSets(sampleData);
assert(sumEl.innerHTML.includes("<strong>3</strong> under"), "Mon-Sun window updates Under chip: " + sumEl.innerHTML);
assert(sumEl.innerHTML.includes("<strong>3</strong> total sets"), "Mon-Sun total sets = 3: " + sumEl.innerHTML);
assert(subEl.textContent.includes("This week (Mon–Sun)"), "Mon-Sun subtitle updated: " + subEl.textContent);

// 3. Catalog unit hint helper
const env3 = new Function([extractFn("catalogUnitHint"), "return { catalogUnitHint };"].join("\n"))();
assert(env3.catalogUnitHint("DB Flat Press", { workout_store: { catalog: { exercises: [{ name: "DB Flat Press", equipment: ["dumbbells"] }] } } }) === "lbs per dumbbell", "dumbbell unit hint");
assert(env3.catalogUnitHint("Lat Pulldown", { workout_store: { catalog: { exercises: [{ name: "Lat Pulldown", equipment: ["cable"] }] } } }) === "lbs (pin stack)", "cable unit hint");

console.log("ok ux_overhaul_1482");
