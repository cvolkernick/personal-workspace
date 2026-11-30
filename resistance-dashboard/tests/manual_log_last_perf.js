#!/usr/bin/env node
/**
 * Manual log numbers start empty (#949). Last-performance matching from
 * #920 still finds the right lift, but that load is reference text only.
 * Opening from a plan leaves weight, sets, and reps blank. Changing the
 * exercise select clears the boxes and does not carry the previous numbers.
 * A later refresh keeps an edited weight and does not inject a prescription.
 * Save keeps a filled row and drops an empty one.
 */
"use strict";

const fs = require("fs");
const path = require("path");

const ROOT = path.join(__dirname, "..");
const SRC = fs.readFileSync(path.join(ROOT, "static", "app.js"), "utf8");

function extractFn(name) {
  let start = SRC.indexOf(`function ${name}`);
  if (start < 0) throw new Error("missing function " + name);
  if (start >= 6 && SRC.slice(start - 6, start) === "async ") start -= 6;
  let i = SRC.indexOf("(", start);
  let depth = 0;
  for (; i < SRC.length; i++) {
    const ch = SRC[i];
    if (ch === "(") depth += 1;
    else if (ch === ")") {
      depth -= 1;
      if (depth === 0) {
        i += 1;
        break;
      }
    }
  }
  const brace = SRC.indexOf("{", i);
  depth = 0;
  for (let j = brace; j < SRC.length; j++) {
    const ch = SRC[j];
    if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) return SRC.slice(start, j + 1);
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
const aliasEnd = SRC.indexOf("function normExerciseName", aliasStart);
if (aliasStart < 0 || aliasEnd < 0) throw new Error("missing LOG_NAME_ALIASES");

const orderStart = SRC.indexOf("const LIBRARY_SESSION_ORDER = ");
const labelStart = SRC.indexOf("const LIBRARY_GROUP_LABEL = ");
const labelEnd = SRC.indexOf(";", labelStart);
if (orderStart < 0 || labelEnd < 0) throw new Error("missing library labels");

class El {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.className = "";
    this.id = "";
    this.value = "";
    this.textContent = "";
    this.required = false;
    this.disabled = false;
    this.dataset = {};
    this.listeners = {};
    this._html = "";
    this.parent = null;
  }
  appendChild(child) {
    child.parent = this;
    this.children.push(child);
    return child;
  }
  remove() {
    if (!this.parent) return;
    this.parent.children = this.parent.children.filter((c) => c !== this);
    this.parent = null;
  }
  addEventListener(type, fn) {
    (this.listeners[type] || (this.listeners[type] = [])).push(fn);
  }
  set innerHTML(html) {
    this._html = String(html);
    this.children = [];
    const re = /<(select|div|button|input|label|span)\b([^>]*)>/g;
    let m;
    while ((m = re.exec(this._html))) {
      const el = new El(m[1]);
      const attrs = m[2];
      const cls = attrs.match(/class="([^"]*)"/);
      if (cls) el.className = cls[1];
      const val = attrs.match(/\bvalue="([^"]*)"/);
      if (val) el.value = val[1];
      el.parent = this;
      this.children.push(el);
    }
  }
  get innerHTML() {
    return this._html;
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
  querySelectorAll(sel) {
    const want = parseSel(sel);
    const out = [];
    const walk = (node) => {
      for (const child of node.children || []) {
        if (matches(child, want)) out.push(child);
        walk(child);
      }
    };
    walk(this);
    if (want.last && out.length) return [out[out.length - 1]];
    return out;
  }
}

function parseSel(sel) {
  const last = sel.endsWith(":last-child");
  const base = last ? sel.slice(0, -":last-child".length) : sel;
  let tag = "";
  let cls = "";
  if (base.startsWith(".")) cls = base.slice(1);
  else if (base.includes(".")) {
    const parts = base.split(".");
    tag = parts[0];
    cls = parts[1];
  } else {
    tag = base;
  }
  return { tag, cls, last };
}

function matches(el, want) {
  if (want.tag && el.tag !== want.tag) return false;
  if (!want.cls) return true;
  return String(el.className || "")
    .split(/\s+/)
    .includes(want.cls);
}

const byId = {};
const document = {
  createElement(tag) {
    return new El(tag);
  },
  getElementById(id) {
    return byId[id] || null;
  },
  querySelectorAll(sel) {
    if (sel === "#exercise-rows select.ex-name") {
      const rows = byId["exercise-rows"];
      return rows ? rows.querySelectorAll("select.ex-name") : [];
    }
    return [];
  },
};

const api = new Function(
  "document",
  `const $ = (id) => document.getElementById(id);
${SRC.slice(aliasStart, aliasEnd)}
${SRC.slice(orderStart, labelEnd + 1)}
${extractFn("normExerciseName")}
${extractFn("slugExerciseName")}
${extractFn("catalogById")}
${extractFn("canonicalExerciseId")}
${extractFn("lastPerformanceForLog")}
${extractFn("catalogForLogMatch")}
${extractFn("performanceSetPrefill")}
${extractFn("fmtLogLoad")}
${extractFn("planPrescriptionForName")}
${extractFn("logReferenceText")}
${extractFn("paintLogReference")}
${extractFn("clearCardSetInputs")}
${extractFn("fillCardFromLastPerformance")}
${extractFn("markManualLogUserTouched")}
${extractFn("onManualLogExerciseChange")}
${extractFn("eventTargetIsSetWeight")}
${extractFn("manualLogNumberAttr")}
${extractFn("addSetRow")}
${extractFn("catalogHomeSession")}
${extractFn("catalogLogSessions")}
${extractFn("catalogRowForLogName")}
${extractFn("canonicalLogPickerName")}
${extractFn("historyLogLifts")}
${extractFn("libraryLogExercises")}
${extractFn("fillExerciseNameSelect")}
${extractFn("addExerciseRow")}
${extractFn("manualLogFormTouched")}
${extractFn("manualLogPlanPrefills")}
${extractFn("applyManualLogPlanPrefill")}
${extractFn("prefillsFromWorkoutPlan")}
${extractFn("typedSetFromRow")}
${extractFn("manualLogDraftState")}
${extractFn("collectExercises")}
${extractFn("refreshExerciseNameSelects")}
return {
  lastPerformanceForLog,
  performanceSetPrefill,
  canonicalExerciseId,
  addExerciseRow,
  onManualLogExerciseChange,
  applyManualLogPlanPrefill,
  manualLogPlanPrefills,
  collectExercises,
  refreshExerciseNameSelects,
  manualLogFormTouched,
};`
)(document);

const catalogPath = path.join(ROOT, "..", "fitness", "exercises", "catalog.json");
const catalog = JSON.parse(fs.readFileSync(catalogPath, "utf8"));

const sessions = [
  {
    date: "2026-09-01",
    session_type: "legs",
    exercises: [
      { name: "Calf Raises", sets: [{ weight_lbs: 105, sets: 3, reps: 10 }] },
    ],
  },
  {
    date: "2026-09-08",
    session_type: "legs",
    exercises: [
      { name: "DB Calf Raises", sets: [{ weight_lbs: 40, sets: 3, reps: 12 }] },
    ],
  },
  {
    date: "2026-09-15",
    session_type: "legs",
    exercises: [
      { name: "Calf Raises", sets: [{ weight_lbs: 110, sets: 4, reps: 8 }] },
    ],
  },
];

global.state = { workout_store: { catalog }, sessions };

assert(
  api.canonicalExerciseId("Calf Extensions", catalog) === "calf-raises",
  "catalog name alias"
);
assert(
  api.canonicalExerciseId("Calf Raises", catalog) === "calf-raises",
  "historic name alias"
);
assert(
  api.canonicalExerciseId("DB Calf Raises", catalog) === "db-calf-raises",
  "db calf id"
);
assert(
  api.canonicalExerciseId("standing calf raises", catalog) === "db-calf-raises",
  "standing calf is the dumbbell id"
);

const machine = api.lastPerformanceForLog(sessions, "Calf Extensions", catalog);
const historic = api.lastPerformanceForLog(sessions, "Calf Raises", catalog);
const db = api.lastPerformanceForLog(sessions, "DB Calf Raises", catalog);
const standing = api.lastPerformanceForLog(sessions, "standing calf raises", catalog);
const none = api.lastPerformanceForLog(sessions, "Lying Leg Curl", catalog);

assert(machine && machine.date === "2026-09-15", "latest calf extensions " + JSON.stringify(machine));
assert(machine.weight_lbs === 110 && machine.sets === 4 && machine.reps === 8, "latest calf load");
assert(historic.weight_lbs === 110 && historic.date === "2026-09-15", "historic name matches machine");
assert(db.date === "2026-09-08" && db.weight_lbs === 40 && db.sets === 3 && db.reps === 12, "db calf own log");
assert(standing.weight_lbs === 40, "standing alias uses db log");
assert(none == null, "lying leg curl has no log");

const onlyMachine = [sessions[0]];
assert(
  api.lastPerformanceForLog(onlyMachine, "DB Calf Raises", catalog) == null,
  "db name must not take Calf Raises"
);
assert(
  api.lastPerformanceForLog(onlyMachine, "standing calf raises", catalog) == null,
  "standing alias must not take Calf Raises"
);
assert(
  api.lastPerformanceForLog(onlyMachine, "Calf Extensions", catalog).weight_lbs === 105,
  "extensions still match Calf Raises"
);

assert(
  api.canonicalExerciseId("tricep pushdowns", catalog) === "tricep-pushdowns",
  "bare pushdowns stay on the trend group"
);
assert(
  api.canonicalExerciseId("Tricep Pushdowns (Rope)", catalog) === "tricep-pushdowns-rope",
  "rope is its own catalog id"
);
assert(
  api.canonicalExerciseId("tricep pulldowns t bar", catalog) === "tricep-pushdowns-t-bar",
  "chairman t-bar wording resolves"
);
const pushdowns = [
  {
    date: "2026-08-01",
    exercises: [{ name: "Tricep Pushdowns", sets: [{ weight_lbs: 47.5, sets: 3, reps: 12 }] }],
  },
  {
    date: "2026-08-08",
    exercises: [{ name: "Tricep Pushdowns (T-Bar)", sets: [{ weight_lbs: 30, sets: 2, reps: 10 }] }],
  },
];
const ropeSeed = api.lastPerformanceForLog(pushdowns, "Tricep Pushdowns (Rope)", catalog);
assert(
  ropeSeed && ropeSeed.date === "2026-08-01" && ropeSeed.weight_lbs === 47.5,
  "rope seeds from historical pushdowns, not the t-bar log " + JSON.stringify(ropeSeed)
);
const ropeOwn = api.lastPerformanceForLog(
  pushdowns.concat([
    {
      date: "2026-08-15",
      exercises: [{ name: "Tricep Pushdowns (Rope)", sets: [{ weight_lbs: 40, sets: 3, reps: 12 }] }],
    },
  ]),
  "Tricep Pushdowns (Rope)",
  catalog
);
assert(ropeOwn && ropeOwn.weight_lbs === 40, "rope's own log wins");

const rows = new El("div");
rows.id = "exercise-rows";
byId["exercise-rows"] = rows;

const plan = {
  is_rest_day: false,
  session_type: "legs",
  exercises: [
    {
      name: "Calf Extensions",
      prescription: { weight_lbs: 80, sets: 2, reps: 8 },
    },
  ],
};
const data = {
  workout_store: { plan, catalog },
  sessions,
};

api.addExerciseRow();
api.applyManualLogPlanPrefill(data);

function card() {
  return rows.querySelector(".exercise-card");
}
function readSet(node) {
  return {
    name: (node.querySelector(".ex-name") || {}).value,
    weight: (node.querySelector(".set-weight") || {}).value,
    sets: (node.querySelector(".set-sets") || {}).value,
    reps: (node.querySelector(".set-reps") || {}).value,
  };
}

function refText(node) {
  return ((node.querySelector(".log-rx") || {}).textContent) || "";
}

let row = readSet(card());
assert(row.name === "Calf Extensions", "plan name " + row.name);
assert(row.weight === "", "plan open leaves weight empty, got " + JSON.stringify(row.weight));
assert(row.sets === "" && row.reps === "", "plan open leaves sets/reps empty " + row.sets + "x" + row.reps);
assert(
  refText(card()) === "Plan 80 for 8 × 2 · Last 110 for 8 × 4",
  "reference outside the inputs " + refText(card())
);
assert(rows.dataset.planSeeded === "1", "seeded once");

api.applyManualLogPlanPrefill({
  workout_store: {
    plan: {
      is_rest_day: false,
      exercises: [
        { name: "Calf Extensions", prescription: { weight_lbs: 999, sets: 9, reps: 9 } },
      ],
    },
    catalog,
  },
  sessions,
});
row = readSet(card());
assert(row.weight === "" && row.sets === "" && row.reps === "", "refresh does not inject 999");
assert(row.name === "Calf Extensions", "refresh keeps the plan lift " + row.name);
assert(refText(card()).indexOf("999") === -1, "refresh does not paint the replacement prescription");

function changeTo(name) {
  const sel = card().querySelector(".ex-name");
  sel.value = name;
  (sel.listeners.change || []).forEach((fn) => fn());
}

global.state = data;

changeTo("DB Calf Raises");
row = readSet(card());
assert(row.name === "DB Calf Raises", "select swap name");
assert(row.weight === "" && row.sets === "" && row.reps === "", "swap leaves inputs empty " + JSON.stringify(row));
assert(refText(card()) === "Last 40 for 12 × 3", "db last is reference only " + refText(card()));
assert(card().dataset.userSelect === "1", "select marked changed");

changeTo("Calf Extensions");
row = readSet(card());
assert(row.weight === "" && row.sets === "" && row.reps === "", "swap back does not fill " + JSON.stringify(row));
assert(
  refText(card()) === "Plan 80 for 8 × 2 · Last 110 for 8 × 4",
  "extensions reference is plan plus calf log " + refText(card())
);

const weightInput = card().querySelector(".set-weight");
weightInput.value = "55";
(card().listeners.input || []).forEach((fn) => fn({ target: weightInput }));
assert(card().dataset.userWeight === "1", "weight edit marked");

api.applyManualLogPlanPrefill(data);
api.refreshExerciseNameSelects();
row = readSet(card());
assert(row.name === "Calf Extensions", "refresh keeps the changed select " + row.name);
assert(row.weight === "55", "refresh keeps the edited weight " + row.weight);
assert(row.sets === "" && row.reps === "", "refresh does not fill the boxes left empty");

changeTo("Lying Leg Curl");
row = readSet(card());
assert(row.name === "Lying Leg Curl", "no-log select");
assert(row.weight === "", "no log leaves weight empty, got " + JSON.stringify(row.weight));
assert(row.sets === "" && row.reps === "", "swap does not keep 55 or default 1x10 " + row.sets + "x" + row.reps);
assert(refText(card()) === "", "no plan and no log means no reference line");

const refreshSrc = extractFn("refreshExerciseNameSelects");
assert(!refreshSrc.includes("fillCardFromLastPerformance"), "option refresh does not reload last performance");
assert(!refreshSrc.includes("performanceSetPrefill"), "option refresh does not build a prefill");

const applySrc = extractFn("applyManualLogPlanPrefill");
assert(applySrc.indexOf("manualLogFormTouched") < applySrc.indexOf("addExerciseRow"), "touched check before rewrite");
assert(applySrc.indexOf("planSeeded") < applySrc.indexOf("addExerciseRow"), "seeded check before rewrite");
assert(!applySrc.includes("fillCardFromLastPerformance"), "plan open does not apply last performance");
assert(!applySrc.includes("lastPerformanceForLog"), "plan open does not read last performance");

const addSrc = extractFn("addExerciseRow");
assert(addSrc.includes('addEventListener("change"'), "select has a change handler");
assert(addSrc.includes("onManualLogExerciseChange"), "change handler clears numbers");
assert(!addSrc.includes("fillCardFromLastPerformance(card)"), "creating a row does not load last performance");
const setSrc = extractFn("addSetRow");
assert(!setSrc.includes("?? 10") && !setSrc.includes("?? 1"), "set row has no 1x10 default");
assert(!setSrc.includes("placeholder="), "numbers are not placeholders");
assert(!setSrc.includes("required"), "empty number inputs do not block save");
const blank = api.performanceSetPrefill();
assert(blank.weight_lbs === "" && blank.sets === "" && blank.reps === "", "prefill factory is empty");

api.addExerciseRow({ name: "DB Calf Raises" }, data);
const cards = rows.querySelectorAll(".exercise-card");
assert(cards.length === 2, "second row added");
const filled = cards[0];
const empty = cards[1];
filled.querySelector(".set-weight").value = "55";
filled.querySelector(".set-sets").value = "4";
filled.querySelector(".set-reps").value = "8";
const saved = api.collectExercises();
assert(saved.length === 1, "empty row is not saved " + JSON.stringify(saved));
assert(saved[0].name === "Lying Leg Curl", "filled row name " + saved[0].name);
assert(
  saved[0].sets.length === 1 &&
    saved[0].sets[0].weight_lbs === 55 &&
    saved[0].sets[0].sets === 4 &&
    saved[0].sets[0].reps === 8,
  "filled row persists exactly " + JSON.stringify(saved[0])
);
assert(empty.querySelector(".set-weight").value === "", "empty row stays empty");

assert(!SRC.includes("function logPlanToForm"), "log-this-plan button stays gone");

const pairSessions = [
  {
    date: "2026-09-20",
    session_type: "push",
    exercises: [
      {
        name: "DB Flat Press",
        sets: [
          { weight_lbs: 100, sets: 1, reps: 8 },
          { weight_lbs: 110, sets: 1, reps: 5 },
        ],
      },
    ],
  },
];
const pair = api.lastPerformanceForLog(pairSessions, "DB Flat Press", catalog);
assert(pair.weight_lbs === 100, "first working weight " + JSON.stringify(pair));
assert(pair.reps === 8, "first working reps " + JSON.stringify(pair));
assert(pair.sets === 2, "set count stays the total " + JSON.stringify(pair));
data.sessions = data.sessions.concat(pairSessions);
global.state = data;
changeTo("DB Flat Press");
assert(
  refText(card()) === "Last 100 for 8 × 2",
  "Last line uses the first working set " + refText(card())
);

const oneSet = api.lastPerformanceForLog(
  [
    {
      date: "2026-09-21",
      session_type: "push",
      exercises: [
        { name: "DB Flat Press", sets: [{ weight_lbs: 110, sets: 4, reps: 8 }] },
      ],
    },
  ],
  "DB Flat Press",
  catalog
);
assert(
  oneSet.weight_lbs === 110 && oneSet.sets === 4 && oneSet.reps === 8,
  "one-set log stays " + JSON.stringify(oneSet)
);

const loadSrc = extractFn("loadDashboard");
assert(loadSrc.includes("applyManualLogPlanPrefill(data)"), "dashboard open seeds the log");
assert(
  loadSrc.indexOf("applyManualLogSessionPrefill(data)") <
    loadSrc.indexOf("applyManualLogPlanPrefill(data)"),
  "session letter still applies"
);

// Item B (2026-11-30): the reference line reads weight, reps, sets like the
// boxes. The boxes themselves are unchanged: Weight (lbs) | Reps | Sets.
const refSrc = extractFn("logReferenceText");
assert(refSrc.includes("`Plan ${load} for ${plan.reps} × ${plan.sets}`"), "plan wording");
assert(refSrc.includes("`Last ${load} for ${last.reps} × ${last.sets}`"), "last wording");
assert(refSrc.includes('parts.join(" · ")'), "parts joined with a middle dot");
assert(!refSrc.includes("x${"), "old SetsxReps @ load wording is gone");
assert(refSrc.includes("fmtLogLoad(plan.weight_lbs)") && refSrc.includes("fmtLogLoad(last.weight_lbs)"), "fmtLogLoad kept");
assert((refSrc.match(/if \(load\) parts\.push/g) || []).length === 2, "load-present guards kept");
const labelOrder = ["Weight (lbs)", "Reps", "Sets"].map((l) => setSrc.indexOf(l));
assert(labelOrder.every((i) => i >= 0), "set row labels present");
assert(labelOrder[0] < labelOrder[1] && labelOrder[1] < labelOrder[2], "labels stay Weight (lbs), Reps, Sets");
const clsOrder = ["set-weight", "set-reps", "set-sets", "set-remove"].map((c) => setSrc.indexOf(c));
assert(clsOrder.every((i, k) => i >= 0 && (k === 0 || i > clsOrder[k - 1])), "inputs stay weight, reps, sets, then remove");

// Screenshot example (DB Flat Press plan 4x6 @ 50, last 2x5 @ 50).
const shotData = {
  workout_store: {
    catalog,
    plan: {
      is_rest_day: false,
      session_type: "push",
      exercises: [{ name: "DB Flat Press", prescription: { weight_lbs: 50, sets: 4, reps: 6 } }],
    },
  },
  sessions: [
    {
      date: "2026-11-27",
      session_type: "push",
      exercises: [{ name: "DB Flat Press", sets: [{ weight_lbs: 50, sets: 2, reps: 5 }] }],
    },
  ],
};
global.state = shotData;
changeTo("DB Flat Press");
assert(
  refText(card()) === "Plan 50 for 6 × 4 · Last 50 for 5 × 2",
  "screenshot example " + refText(card())
);

// typedSetFromRow still maps by class: complete row, partial row, + Set / ✕.
while (rows.querySelectorAll(".exercise-card").length) {
  const c = rows.querySelector(".exercise-card");
  rows.children.splice(rows.children.indexOf(c), 1);
}
api.addExerciseRow({ name: "Barbell Flat Bench Press" }, shotData);
const bb = rows.querySelector(".exercise-card");
assert(bb.querySelector(".ex-name").value === "Barbell Flat Bench Press", "off-library history lift selectable");
bb.querySelector(".set-weight").value = "135";
bb.querySelector(".set-reps").value = "6";
bb.querySelector(".set-sets").value = "3";
let posted = api.collectExercises();
assert(posted.length === 1 && posted[0].name === "Barbell Flat Bench Press", "posts name as today " + JSON.stringify(posted));
assert(
  posted[0].sets[0].weight_lbs === 135 && posted[0].sets[0].reps === 6 && posted[0].sets[0].sets === 3,
  "complete row maps weight/reps/sets by class " + JSON.stringify(posted[0])
);
console.log("ok manual-log-last-perf-920");
