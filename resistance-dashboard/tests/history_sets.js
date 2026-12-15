#!/usr/bin/env node
/**
 * Workout history lines must include weight × sets × reps next to tonnage.
 */
"use strict";

const hist = require("../static/history-sets.js");

function assert(cond, msg) {
  if (!cond) {
    console.error("FAIL:", msg);
    process.exit(1);
  }
}

assert(hist.fmtWeightLbs(225) === "225", "integer weight has no decimal");
assert(hist.fmtWeightLbs(47.5) === "47.5", "plate increment keeps decimal");
assert(hist.formatSet({ weight_lbs: 50, sets: 3, reps: 10 }) === "50 lb \u00d7 10 reps \u00d7 3 sets", "triple");

const multi = hist.formatExerciseLine({
  name: "DB Flat Press",
  volume: 1620,
  sets: [
    { weight_lbs: 50, sets: 1, reps: 12 },
    { weight_lbs: 45, sets: 1, reps: 12 },
    { weight_lbs: 40, sets: 1, reps: 12 },
  ],
});
assert(multi.indexOf("DB Flat Press") !== -1, "name on line 1, got: " + multi);
assert(multi.indexOf("quest-card-name") !== -1 && multi.indexOf("quest-card-sub") !== -1, "two lines");
assert(
  multi.indexOf("50 lb \u00d7 12 reps \u00d7 1 set, 45 lb \u00d7 12 reps \u00d7 1 set, 40 lb \u00d7 12 reps \u00d7 1 set") !== -1,
  "explicit groups, got: " + multi
);
assert(multi.indexOf("lb tonnage") !== -1, "tonnage on the subline");

const pr = hist.formatExerciseLine({
  name: "Tricep Pushdowns",
  is_pr: true,
  volume: 1710,
  sets_label: "47.5 lbs x 3 x 12",
  sets_display: "47.5 lb \u00d7 12 reps \u00d7 3 sets",
});
assert(pr.indexOf("Tricep Pushdowns (PR)") !== -1, "PR suffix on name");
assert(pr.indexOf("47.5 lb \u00d7 12 reps \u00d7 3 sets") !== -1, "uses sets_display from API");
assert(pr.indexOf("47.5 lbs x 3 x 12") === -1, "does not prefer the log-shaped sets_label");
assert(pr.indexOf("lb tonnage") !== -1, "labels the pound total as tonnage");
assert(pr.indexOf(" vol)") === -1, "drops the vol suffix");

const volOnly = hist.formatExerciseLine({ name: "Unknown", volume: 100 });
assert(volOnly.indexOf("Unknown") !== -1, "name, got: " + volOnly);
assert(volOnly.indexOf("100 lb tonnage") !== -1, "tonnage fallback, got: " + volOnly);
assert(volOnly.indexOf("quest-card-sub") !== -1, "tonnage is the muted line");

console.log("ok history-sets");
