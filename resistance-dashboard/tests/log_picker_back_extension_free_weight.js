#!/usr/bin/env node
/**
 * Free-weight back extension + Preacher Curl Machine reach the Log picker
 * (spec fitdash-back-extension-free-weight-2026-12-02). A bound catalog lists
 * every available row with no history; a catalog that failed to load must not
 * pass history off as the full library. Pure render: no POST, no writes.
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
const appSeed = JSON.parse(
  fs.readFileSync(path.join(ROOT, "fitness", "exercises", "catalog.json"), "utf8")
);
const clone = (o) => JSON.parse(JSON.stringify(o));
assert(JSON.stringify(seed) === JSON.stringify(appSeed), "both catalog.json copies match");

const NAME = "Back Extension (Free Weight)";
const ID = "back-extension-45";

// 1) Catalog bound, no history at all: listed under Pull and Legs, once each.
let { g } = render({ workout_store: { catalog: clone(seed) } });
assert((g.Pull || []).includes(NAME), "Pull lists " + NAME);
assert((g.Legs || []).includes(NAME), "Legs lists " + NAME);
assert(!(g.Push || []).includes(NAME), NAME + " is not a Push lift");
const count = Object.values(g).reduce((n, v) => n + v.filter((x) => x === NAME).length, 0);
assert(count === 2, NAME + " listed " + count + "x, want 2 (Pull + Legs)");
assert(!Object.values(g).some((v) => v.includes("45-Degree Back Extension")), "old label is gone");
assert((g.Pull || []).includes("Back Extension Machine") || (g.Legs || []).includes("Back Extension Machine"),
  "Back Extension Machine row stays selectable");
assert(!g["Recent lifts (library not loaded)"], "no library-not-loaded group when the catalog is bound");

// 2) Preacher Curl Machine: available catalog row, no history, under Pull.
const preacher = seed.exercises.find((e) => e.id === "preacher-curl-machine");
assert(preacher && preacher.available === true, "preacher-curl-machine is an available catalog row");
assert((g.Pull || []).includes("Preacher Curl Machine"), "Pull lists Preacher Curl Machine with no history");

// 3) History still present but unrelated: both rows still listed, raw spellings canonicalized.
const sessions = [
  { date: "2026-11-22", session_type: "pull", exercises: [
    { name: "Smith Barbell Row", sets: [{ weight_lbs: 95, sets: 3, reps: 8 }] },
    { name: "Back Extension Machine", sets: [{ weight_lbs: 80, sets: 2, reps: 12 }] },
  ] },
];
({ g } = render({ workout_store: { catalog: clone(seed) }, sessions }));
assert((g.Pull || []).includes(NAME) && (g.Legs || []).includes(NAME), NAME + " listed alongside history");
assert((g.Pull || []).includes("Preacher Curl Machine"), "Preacher Curl Machine listed alongside history");
assert((g.Pull || []).includes("Smith Row") && !Object.values(g).some((v) => v.includes("Smith Barbell Row")),
  "Smith Barbell Row canonicalizes to Smith Row once the catalog is bound");

// 4) Aliases resolve to the one id; the picker shows the canonical label.
for (const alias of [NAME, "45-Degree Back Extension", "45 Degree Back Extension", "Free Weight Back Extension",
  "Free-Weight Back Extension", "Back Extension Freeweight", "45-Degree Hyperextension", "Hyperextension", "hyperextension bench"]) {
  assert(api.canonicalExerciseId(alias, seed) === ID, alias + " -> " + ID);
}
assert(api.canonicalExerciseId("Back Extension Machine", seed) === "back-extension", "machine keeps its own id");
assert(api.canonicalLogPickerName(NAME, seed) === NAME, "canonical name is stable");
assert(api.canonicalLogPickerName("45-Degree Back Extension", seed) === NAME, "old name maps to the new label");
let r = render({ workout_store: { catalog: clone(seed) } }, "45-Degree Back Extension");
assert(r.sel.value === NAME, "selected alias shows the canonical label, got " + r.sel.value);
assert(!r.g["Not in library"], "alias selection is not 'Not in library'");

// 5) Catalog failed to load (empty / macro-targets-shaped): history is not passed off
// as the library. It is grouped apart under an explicit label, never Push/Pull/Legs.
for (const bad of [{}, { calories: 2100, protein_g: 210 }, { exercises: [] }]) {
  ({ g } = render({ workout_store: { catalog: bad }, sessions }));
  const label = "Recent lifts (library not loaded)";
  assert(Array.isArray(g[label]) && g[label].length > 0, "history lives under '" + label + "' " + JSON.stringify(g));
  for (const k of ["Push", "Pull", "Legs", "Other"]) {
    assert(!g[k], "no full-looking " + k + " group when the catalog is missing");
  }
  assert(g[label].includes("Smith Barbell Row"), "raw history name kept (nothing to canonicalize against)");
}
({ g } = render({ workout_store: { catalog: seed } }));
assert(!g["Recent lifts (library not loaded)"], "bound catalog never shows the not-loaded group");

console.log("ok log-picker-back-extension-free-weight");
