#!/usr/bin/env node
/**
 * Log picker unions history (spec fitdash-log-picker-history-mismatch-2026-11-30 §1.5).
 * Catalog is the name source of truth. A lift with history is selectable under
 * its canonical catalog name even when available=false. Dual-tagged rows show in
 * each tagged group. There is no "Smith Flat Press" option.
 */
"use strict";

const fs = require("fs");
const path = require("path");

const ROOT = path.join(__dirname, "..");
const SRC = fs.readFileSync(path.join(ROOT, "static", "app.js"), "utf8");

function extractFn(name) {
  const start = SRC.indexOf(`function ${name}(`);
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

function assert(cond, msg) {
  if (!cond) {
    console.error("FAIL:", msg);
    process.exit(1);
  }
}

const aliasStart = SRC.indexOf("const LOG_NAME_ALIASES = ");
const aliasEnd = SRC.indexOf("const TREND_GROUP_BY_ID", aliasStart);
const orderStart = SRC.indexOf("const LIBRARY_SESSION_ORDER = ");
const labelStart = SRC.indexOf("const LIBRARY_GROUP_LABEL = ");
const labelEnd = SRC.indexOf(";", labelStart);
if (aliasStart < 0 || aliasEnd < 0 || orderStart < 0 || labelEnd < 0) throw new Error("missing constants");

class El {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.label = "";
    this.value = "";
    this.textContent = "";
    this.required = false;
    this.disabled = false;
  }
  appendChild(child) {
    this.children.push(child);
    return child;
  }
  set innerHTML(value) {
    if (value === "") this.children = [];
  }
}

const api = new Function(
  "document",
  `${SRC.slice(aliasStart, aliasEnd)}
${SRC.slice(orderStart, labelEnd + 1)}
${extractFn("normExerciseName")}
${extractFn("slugExerciseName")}
${extractFn("catalogById")}
${extractFn("canonicalExerciseId")}
${extractFn("catalogHomeSession")}
${extractFn("catalogLogSessions")}
${extractFn("catalogRowForLogName")}
${extractFn("canonicalLogPickerName")}
${extractFn("historyLogLifts")}
${extractFn("libraryLogExercises")}
${extractFn("fillExerciseNameSelect")}
return { libraryLogExercises, fillExerciseNameSelect, canonicalLogPickerName, canonicalExerciseId };`
)({ createElement: (tag) => new El(tag) });

function groups(sel) {
  const out = {};
  for (const node of sel.children) {
    if (node.tag !== "optgroup") continue;
    out[node.label] = node.children.map((o) => o.value);
  }
  return out;
}
function render(state) {
  global.state = state;
  const sel = new El("select");
  api.fillExerciseNameSelect(sel, "");
  return groups(sel);
}

const seed = JSON.parse(
  fs.readFileSync(path.join(ROOT, "..", "fitness", "exercises", "catalog.json"), "utf8")
);
const clone = (o) => JSON.parse(JSON.stringify(o));

// 1) Seed catalog alone: Push has Smith Flat Bench + Smith Incline Bench, no Press/bare Bench.
let g = render({ workout_store: { catalog: clone(seed) } });
assert(g.Push.includes("Smith Flat Bench"), "seed Push has Smith Flat Bench");
assert(g.Push.includes("Smith Incline Bench"), "seed Push has Smith Incline Bench");
for (const bad of ["Smith Flat Press", "Smith Bench"]) {
  assert(!Object.values(g).some((v) => v.includes(bad)), "no " + bad + " option");
}
assert(g.Pull.includes("Dumbbell Shrugs") && !(g.Push || []).includes("Dumbbell Shrugs"), "Dumbbell Shrugs is the Pull shrug");
assert(!Object.values(g).some((v) => v.includes("Smith Shrugs")), "credit-only Smith Shrugs only appears with history");
assert(!Object.values(g).some((v) => v.includes("Calf Raises")), "seed shows Calf Extensions, not Calf Raises");
assert(g.Legs.includes("Calf Extensions"), "Calf Extensions under Legs");

// 2) Fixture sessions with the 92-day history spellings (raw sessions, no top_exercises).
const sessions = [
  { date: "2026-11-17", session_type: "push", exercises: [{ name: "Smith Flat Bench", sets: [{ weight_lbs: 70, sets: 1, reps: 10 }] }] },
  { date: "2026-11-22", session_type: "pull", exercises: [
    { name: "Smith Barbell Row", sets: [{ weight_lbs: 95, sets: 3, reps: 8 }] },
    { name: "Barbell Shrugs", sets: [{ weight_lbs: 135, sets: 3, reps: 12 }] },
  ] },
  { date: "2026-11-05", session_type: "push", exercises: [{ name: "Barbell Flat Bench Press", sets: [{ weight_lbs: 135, sets: 3, reps: 6 }] }] },
  { date: "2026-11-29", session_type: "push", exercises: [{ name: "Tricep Pushdowns", sets: [{ weight_lbs: 47.5, sets: 3, reps: 12 }] }] },
  { date: "2026-09-05", session_type: "push", exercises: [{ name: "Tricep Pushdown", sets: [{ weight_lbs: 40, sets: 3, reps: 12 }] }] },
  { date: "2026-11-24", session_type: "legs", exercises: [
    { name: "Calf Raises", sets: [{ weight_lbs: 110, sets: 4, reps: 8 }] },
    { name: "Canary e2e test press", sets: [{ weight_lbs: 1, sets: 1, reps: 1 }] },
  ] },
  { date: "2026-11-25", session_type: "pull", exercises: [{ name: "Already trained today", sets: [] }] },
  { date: "2026-11-26", session_type: "push", exercises: [{ name: "Landmine Press", sets: [{ weight_lbs: 45, sets: 3, reps: 10 }] }] },
];
const expectGroups = {
  "Smith Flat Bench": ["Push"],
  "Smith Row": ["Pull"],
  "Barbell Flat Bench Press": ["Push"],
  "Barbell Shrugs": ["Push", "Pull"],
  "Tricep Pushdowns": ["Push"],
  "Calf Extensions": ["Legs"],
  "Landmine Press": ["Push"],
};
function checkUnion(g, label) {
  for (const [name, want] of Object.entries(expectGroups)) {
    for (const lab of want) {
      assert((g[lab] || []).includes(name), label + ": " + name + " under " + lab + " " + JSON.stringify(g[lab]));
    }
    const count = Object.values(g).reduce((n, v) => n + v.filter((x) => x === name).length, 0);
    assert(count === want.length, label + ": " + name + " listed " + count + "x, want " + want.length);
  }
  for (const raw of ["Smith Barbell Row", "Tricep Pushdown", "Calf Raises", "Smith Flat Press", "Smith Bench"]) {
    assert(!Object.values(g).some((v) => v.includes(raw)), label + ": raw spelling " + raw + " must canonicalize");
  }
  assert(!Object.values(g).some((v) => v.some((x) => /canary|already trained/i.test(x))), label + ": test/status rows skipped");
  assert(!g["Not in library"], label + ": no Not-in-library group without a selection");
}
const cat = clone(seed);
g = render({ workout_store: { catalog: cat }, sessions });
checkUnion(g, "sessions");

// 3) Same via the chart's canonical list (top_exercises from ordered_lift_names).
const top = ["DB Flat Press", "Tricep Pushdowns", "Smith Shrugs", "Calf Extensions", "Smith Row",
  "Smith Flat Bench", "Barbell Shrugs", "Barbell Flat Bench Press", "Landmine Press"];
g = render({ workout_store: { catalog: clone(seed) }, sessions, top_exercises: top });
checkUnion(g, "top_exercises");
const listed = [].concat(...Object.values(g));
for (const name of top) assert(listed.includes(name), "chart lift " + name + " is in the Log picker");

// 4) Off-library rows are not flipped on (planner pool untouched).
for (const id of ["barbell-flat-bench", "smith-row", "tricep-pushdowns"]) {
  const row = cat.exercises.find((e) => e.id === id);
  assert(row && row.available === false, id + " stays available=false");
}

// 5) Overlay case: smith-flat-bench disabled live but has history -> still under Push.
const disabled = clone(seed);
disabled.exercises.find((e) => e.id === "smith-flat-bench").available = false;
g = render({ workout_store: { catalog: disabled }, sessions });
assert(g.Push.includes("Smith Flat Bench"), "disabled smith-flat-bench with history stays in Push");
g = render({ workout_store: { catalog: disabled }, sessions: [] });
assert(!(g.Push || []).includes("Smith Flat Bench"), "disabled without history follows the library");

// 6) A selected alias canonicalizes to the catalog name (save posts that name).
global.state = { workout_store: { catalog: clone(seed) }, sessions };
assert(api.canonicalLogPickerName("Calf Raises", seed) === "Calf Extensions", "Calf Raises -> Calf Extensions");
assert(api.canonicalLogPickerName("Smith Barbell Row", seed) === "Smith Row", "Smith Barbell Row -> Smith Row");
assert(api.canonicalLogPickerName("Tricep Pushdown", seed) === "Tricep Pushdowns", "Tricep Pushdown -> Tricep Pushdowns");
assert(api.canonicalLogPickerName("Smith Bench", seed) === "Smith Flat Bench", "Smith Bench -> Smith Flat Bench");
assert(api.canonicalLogPickerName("Smith Flat Press", seed) === "Smith Flat Press", "no invented alias for Smith Flat Press");
const guarded = clone(seed);
guarded.exercises.find((e) => e.id === "smith-flat-bench").aliases = ["Smith bench", "Smith flat bench press", "Smith bench press"];
assert(api.canonicalLogPickerName("Smith flat bench press", guarded) === "Smith Flat Bench", "catalog_guard alias honored");
let sel = new El("select");
api.fillExerciseNameSelect(sel, "Calf Raises");
assert(sel.value === "Calf Extensions", "selected Calf Raises shows Calf Extensions " + sel.value);
assert(!groups(sel)["Not in library"], "canonical selection is not 'Not in library'");
sel = new El("select");
api.fillExerciseNameSelect(sel, "Mystery Lift");
assert(sel.value === "Mystery Lift" && (groups(sel)["Not in library"] || []).includes("Mystery Lift"), "unknown selection still kept");

console.log("ok log-picker-history-union");
