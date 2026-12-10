#!/usr/bin/env node
/**
 * Recovery Status training-days bar: counting rules, colour map, label, aria.
 * Spec fitdash-recovery-training-days-bar-2026-12-07. Fixtures only, no network.
 */
"use strict";

const fs = require("fs");
const path = require("path");
const td = require("../static/training-days.js");

let checks = 0;
function assert(cond, msg) {
  checks += 1;
  if (!cond) {
    console.error("FAIL:", msg);
    process.exit(1);
  }
}
function eq(a, b, msg) {
  assert(JSON.stringify(a) === JSON.stringify(b), `${msg}: got ${JSON.stringify(a)} want ${JSON.stringify(b)}`);
}

const closed = (date, type, closed_at) => ({
  date,
  session_type: type || "pull",
  closed_at: closed_at || `${date}T20:00:00-05:00`,
  exercises: [{ name: "Row", sets: [{ weight_lbs: 100, reps: 10, sets: 3 }] }],
});
const openWithSets = (date) => ({
  date,
  session_type: "push",
  closed_at: null,
  exercises: [{ name: "Press", sets: [{ weight_lbs: 50, reps: 8, sets: 2 }] }],
});
const emptyDraft = (date) => ({
  date,
  session_type: "push",
  closed_at: null,
  exercises: [{ name: "Press", sets: [] }],
});
const TODAY = "2026-12-07";

// 1. Window on 2026-12-07 is [2026-11-30, 2026-12-06]; today excluded.
eq(td.windowFor(TODAY), { start: "2026-11-30", end: "2026-12-06" }, "window on 12/07");
eq(td.windowFor("2026-03-02"), { start: "2026-02-23", end: "2026-03-01" }, "window across Feb/Mar");
eq(td.windowFor("2027-01-03"), { start: "2026-12-27", end: "2027-01-02" }, "window across year end");
eq(td.windowFor("2026-11-02"), { start: "2026-10-26", end: "2026-11-01" }, "window across DST end");
eq(td.countTrainingDays([closed("2026-11-30"), closed("2026-12-06")], TODAY).count, 2, "both window edges count");
eq(td.countTrainingDays([closed("2026-11-29")], TODAY).count, 0, "day before window excluded");

// 2. A session dated today (even closed today) never fills a segment.
eq(td.countTrainingDays([closed("2026-12-07")], TODAY).count, 0, "today excluded when closed");
eq(td.countTrainingDays([openWithSets("2026-12-07")], TODAY).count, 0, "today excluded when open");

// 3. Two sessions on the same date count once.
eq(td.countTrainingDays([closed("2026-12-03", "legs"), closed("2026-12-03", "cardio")], TODAY).count, 1, "split day counts once");
const split = td.countTrainingDays([closed("2026-12-03", "legs"), closed("2026-12-03", "pull")], TODAY);
eq(split.days[0].types, ["Legs", "Pull"], "split day keeps both types");

// 4. Unclosed with logged sets counts; empty draft does not.
eq(td.countTrainingDays([openWithSets("2026-12-02")], TODAY).count, 1, "unclosed with sets counts");
eq(td.countTrainingDays([emptyDraft("2026-12-02")], TODAY).count, 0, "empty draft does not count");
eq(td.countTrainingDays([{ date: "2026-12-02", session_type: "push", exercises: [] }], TODAY).count, 0, "no exercises does not count");
eq(td.countTrainingDays([{ date: "2026-12-02", session_type: "push", closed_at: "2026-12-02T20:00:00-05:00", exercises: [] }], TODAY).count, 1, "closed session counts");
eq(td.countTrainingDays([{ date: "2026-12-02", exercises: [{ name: "Row", sets: 3 }] }], TODAY).count, 1, "numeric sets > 0 counts as logged");

// 5. date=yesterday closed after midnight still counts as yesterday.
const late = td.countTrainingDays([closed("2026-12-06", "legs", "2026-12-07T02:45:19-05:00")], TODAY);
eq(late.count, 1, "late-night close stays on its date");
eq(late.days[0].date, "2026-12-06", "late-night close day is the session date");

// 6. closed_at inside the window but date before it does not count (11/29 Push).
eq(td.countTrainingDays([closed("2026-11-29", "push", "2026-11-30T06:40:19Z")], TODAY).count, 0, "closed_at must not assign the day");

// Tolerant of junk rows.
eq(td.countTrainingDays(null, TODAY).count, 0, "null sessions");
eq(td.countTrainingDays([null, 5, {}, { date: "nope", closed_at: "x" }], TODAY).count, 0, "junk rows ignored");

// Fixture = live 12/07 shape: 2/7 (12/01 Pull, 12/06 Legs).
const fx = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "training_days_sessions.json"), "utf8"));
const live = td.countTrainingDays(fx.sessions, fx.today);
eq(live.count, fx.expected_count, "fixture count");
eq(live.days.map((d) => d.date), fx.expected_days, "fixture days");
eq(live.days.map((d) => d.types[0]), ["Pull", "Legs"], "fixture session types");

// 8. Colour map: 0 has no fill, 1..7 follow the table, empties are #2A3546.
eq(td.colorFor(0), null, "0 has no fill");
const HEX = ["#F07178", "#F08C3A", "#F0C44A", "#2DB866", "#2DB866", "#F0C44A", "#F08C3A"];
HEX.forEach((hex, i) => eq(td.colorFor(i + 1), hex, `colour for ${i + 1}`));
eq(td.EMPTY_COLOR, "#2A3546", "empty colour");
eq(td.colorFor(9), "#F08C3A", "clamped to 7");
for (let n = 0; n <= 7; n += 1) {
  const result = { count: n, days: [], start: "", end: "" };
  const html = td.barHtml(result);
  eq((html.match(/class="td-seg/g) || []).length, 7, `seven segments at ${n}`);
  eq((html.match(/class="td-seg filled"/g) || []).length, n, `filled segments at ${n}`);
  assert(html.includes(`data-count="${n}"`), `data-count ${n}`);
  // filled segments are always the leftmost n (left to right)
  const order = (html.match(/class="td-seg( filled)?"/g) || []).map((m) => m.includes("filled"));
  eq(order, [0, 1, 2, 3, 4, 5, 6].map((i) => i < n), `left-to-right fill at ${n}`);
  assert(!/style=/.test(html.replace(/aria-label="[^"]*"/, "")), "colours come from CSS, not inline");
}

// Label.
eq(td.labelFor(2), "Training days (last 7): 2/7", "label 2");
eq(td.labelFor(0), "Training days (last 7): 0/7", "label 0");
eq(td.labelFor(7), "Training days (last 7): 7/7", "label 7");
assert(td.barHtml(live).includes("Training days (last 7): 2/7"), "label in markup");

// 9. aria-label names the count and, when N > 0, the counted dates.
eq(
  td.ariaLabelFor(live),
  "Training days (last 7): 2 of 7. Trained on December 1, Pull, and December 6, Legs.",
  "aria label for the live count"
);
eq(
  td.ariaLabelFor({ count: 0, days: [] }),
  "Training days (last 7): 0 of 7. No training days logged.",
  "aria label for zero"
);
assert(
  td.ariaLabelFor(td.countTrainingDays([closed("2026-12-01"), closed("2026-12-02"), closed("2026-12-04")], TODAY)).includes("3 of 7"),
  "aria label has N of 7"
);
assert(td.barHtml(live).includes('role="img"'), "role img");
assert(td.barHtml(live).includes('class="td-track" aria-hidden="true"'), "track hidden from screen readers");

// Caption (matches the approved mockup wording).
eq(td.captionFor(live), "Pull Dec 1 · Legs Dec 6 · rest the other five days. Today is not in this window.", "caption live");
eq(td.captionFor({ count: 0, days: [] }), "No training days logged. Today is not in this window.", "caption zero");

// render(): paints into #training-days-slot, today from meta.local_today.
const slot = { innerHTML: "" };
global.document = { getElementById: (id) => (id === "training-days-slot" ? slot : null) };
td.render({ sessions: fx.sessions, meta: { local_today: fx.today } });
assert(slot.innerHTML.includes('data-count="2"'), "render paints 2/7");
td.render({ sessions: fx.sessions, meta: { local_today: "2026-12-08" } });
assert(slot.innerHTML.includes('data-count="3"'), "next day the window is 12/01..12/07, so the 12/07 Push now counts: 3/7");
td.render({ meta: {} });
eq(slot.innerHTML, "", "no session list shows nothing, not a false 0/7");
assert(/^\d{4}-\d{2}-\d{2}$/.test(td.nyToday(new Date("2026-12-07T04:30:00Z"))), "nyToday is an ISO day");
eq(td.nyToday(new Date("2026-12-07T04:30:00Z")), "2026-12-06", "04:30Z is still 12/06 in New York");
eq(td.nyToday(new Date("2026-12-07T05:30:00Z")), "2026-12-07", "05:30Z is 12/07 in New York");

console.log(`ok training-days (${checks} checks)`);
