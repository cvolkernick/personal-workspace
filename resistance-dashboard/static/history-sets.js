/**
 * FitDash workout history. Name on line 1, explicit reps × sets on a muted line 2.
 * sets_label stays the stored log triple and is not shown here.
 */
(function (root) {
  "use strict";

  function fmtWeightLbs(w) {
    var n = Number(w);
    if (!isFinite(n)) return "";
    if (Math.abs(n - Math.round(n)) < 1e-9) return String(Math.round(n));
    return String(n);
  }

  function escHist(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function countWord(n, one, many) {
    var v = Number(n);
    if (!isFinite(v)) return "";
    return v + " " + (v === 1 ? one : many);
  }

  function formatSet(st) {
    if (!st || st.sets == null || st.reps == null) return "";
    var core = countWord(st.reps, "rep", "reps") + " \u00d7 " + countWord(st.sets, "set", "sets");
    var w = fmtWeightLbs(st.weight_lbs);
    if (!w || Number(st.weight_lbs) <= 0) return core;
    return w + " lb \u00d7 " + core;
  }

  function formatSets(ex) {
    if (ex && typeof ex.sets_display === "string" && ex.sets_display.trim()) {
      return ex.sets_display.trim();
    }
    var sets = (ex && ex.sets) || [];
    var parts = [];
    for (var i = 0; i < sets.length; i++) {
      var lab = formatSet(sets[i]);
      if (lab) parts.push(lab);
    }
    return parts.join(", ");
  }

  function formatVolume(vol) {
    var n = Math.round(Number(vol) || 0);
    try {
      return n.toLocaleString();
    } catch (err) {
      return String(n);
    }
  }

  function formatExerciseLine(ex) {
    var name = (ex && ex.name) || "Exercise";
    var pr = ex && ex.is_pr ? " (PR)" : "";
    var vol = formatVolume(ex && ex.volume);
    var setsLabel = formatSets(ex);
    var sub = setsLabel ? setsLabel + " \u00b7 " + vol + " lb tonnage" : vol + " lb tonnage";
    return (
      '<span class="quest-card-name">' + escHist(name + pr) + "</span>" +
      '<span class="quest-card-sub">' + escHist(sub) + "</span>"
    );
  }

  var api = {
    fmtWeightLbs: fmtWeightLbs,
    formatSet: formatSet,
    formatSets: formatSets,
    formatExerciseLine: formatExerciseLine,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) root.FitDashHistorySets = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
