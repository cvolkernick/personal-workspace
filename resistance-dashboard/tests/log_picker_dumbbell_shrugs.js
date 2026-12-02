#!/usr/bin/env node
/**
 * Dumbbell Shrugs are the programmed shrug in the Log picker
 * (spec fitdash-shrug-swap-wrist-2026-12-02). Smith and Barbell Shrugs are
 * credit-only: still selectable when they have history, still canonical.
 * Pure render: no POST, no writes.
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
function render(state, selected) {
  global.state = state;
  const sel = new El("select");
  api.fillExerciseNameSelect(sel, selected || "");
  return { sel, g: groups(sel) };
}
const seed = JSON.parse(
  fs.readFileSync(path.join(ROOT, "..", "fitness", "exercises", "catalog.json"), "utf8")
);
const clone = (o) => JSON.parse(JSON.stringify(o));

// 1) No history: Dumbbell Shrugs under Pull only; bar shrugs are not listed.
let { g } = render({ workout_store: { catalog: clone(seed) } });
assert((g.Pull || []).includes("Dumbbell Shrugs"), "Pull lists Dumbbell Shrugs");
assert(!(g.Push || []).includes("Dumbbell Shrugs"), "Dumbbell Shrugs is not a Push lift");
for (const bar of ["Smith Shrugs", "Barbell Shrugs"]) {
  assert(!Object.values(g).some((v) => v.includes(bar)), bar + " is credit-only, not listed without history");
}

// 2) History for both bar shrugs still renders (raw names kept, under their groups).
const sessions = [
  { date: "2026-11-10", session_type: "push", exercises: [{ name: "Smith Shrugs", sets: [{ weight_lbs: 110, sets: 1, reps: 13 }] }] },
  { date: "2026-11-22", session_type: "pull", exercises: [{ name: "Barbell Shrugs", sets: [{ weight_lbs: 95, sets: 2, reps: 15 }] }] },
];
({ g } = render({ workout_store: { catalog: clone(seed) }, sessions }));
for (const bar of ["Smith Shrugs", "Barbell Shrugs"]) {
  const n = Object.values(g).reduce((c, v) => c + v.filter((x) => x === bar).length, 0);
  assert(n >= 1, bar + " still selectable from history");
}
assert((g.Pull || []).includes("Dumbbell Shrugs"), "Dumbbell Shrugs listed alongside shrug history");
assert(!Object.values(g).some((v) => v.includes("DB Shrugs")), "no raw 'DB Shrugs' option; the label is Dumbbell Shrugs");

// 3) Chart list (top_exercises) carrying both bar names still lists them.
({ g } = render({ workout_store: { catalog: clone(seed) }, sessions, top_exercises: ["Smith Shrugs", "Barbell Shrugs"] }));
const listed = [].concat(...Object.values(g));
assert(listed.includes("Smith Shrugs") && listed.includes("Barbell Shrugs"), "chart shrug lifts are in the Log picker");

// 4) Aliases: DB spellings resolve to db-shrugs; bar names keep their own ids.
for (const alias of ["Dumbbell Shrugs", "DB Shrugs", "DB Shrug", "Dumbbell Shrug", "Neutral Shrug", "Neutral DB Shrugs"]) {
  assert(api.canonicalExerciseId(alias, seed) === "db-shrugs", alias + " -> db-shrugs");
  assert(api.canonicalLogPickerName(alias, seed) === "Dumbbell Shrugs", alias + " shows Dumbbell Shrugs");
}
assert(api.canonicalExerciseId("Smith Shrugs", seed) === "smith-shrugs", "Smith Shrugs keeps its id");
assert(api.canonicalExerciseId("Barbell Shrugs", seed) === "barbell-shrugs", "Barbell Shrugs keeps its id");
assert(api.canonicalLogPickerName("Smith Shrugs", seed) === "Smith Shrugs", "Smith Shrugs name is not rewritten");
assert(api.canonicalLogPickerName("Barbell Shrugs", seed) === "Barbell Shrugs", "Barbell Shrugs name is not rewritten");
const r = render({ workout_store: { catalog: clone(seed) } }, "DB Shrugs");
assert(r.sel.value === "Dumbbell Shrugs", "selected 'DB Shrugs' shows the canonical label, got " + r.sel.value);

console.log("ok log-picker-dumbbell-shrugs");
