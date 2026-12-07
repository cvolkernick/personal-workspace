/**
 * FitDash Today → Recovery Status: 7-segment "Training days (last 7)" bar.
 * Spec: fitdash-recovery-training-days-bar-2026-12-07 (Chris approved the mockup).
 *
 * N = distinct America/New_York calendar days, over [today-7, today-1] (today
 * excluded), that have a logged session. The day comes from the session `date`,
 * never from `closed_at` (a late-night close lands on the next day).
 *   - two sessions on one date count once (split home + gym day)
 *   - a closed session counts; an unclosed one counts only if it has logged sets
 *   - an empty unclosed draft does not count
 * Source: `data.sessions` from /api/dashboard. That is the same list
 * GET /api/agent/logs filters by `from`; the browser has the full list, so
 * nothing is range-limited here.
 * Display only. No writes, no recovery-score changes.
 */
(function (root) {
  "use strict";

  var WINDOW_DAYS = 7;
  var EMPTY_COLOR = "#2A3546";
  // Index = total count. 0 has no fill. Every filled segment uses the colour for N.
  var COLORS = [
    null,
    "#0F7A3E",
    "#1B9550",
    "#2DB866",
    "#5CD48C",
    "#F0C44A",
    "#F08C3A",
    "#F07178",
  ];
  var NUM_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven"];
  var MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
  ];

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isIsoDay(s) {
    return /^\d{4}-\d{2}-\d{2}$/.test(String(s || ""));
  }

  function shiftDay(iso, delta) {
    var y = Number(iso.slice(0, 4));
    var m = Number(iso.slice(5, 7));
    var d = Number(iso.slice(8, 10));
    var t = new Date(Date.UTC(y, m - 1, d + delta));
    return t.toISOString().slice(0, 10);
  }

  /** Today's America/New_York calendar date (YYYY-MM-DD). */
  function nyToday(now) {
    var parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "America/New_York",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(now || new Date());
    return parts.slice(0, 10);
  }

  /** [today-7, today-1], inclusive. Today is excluded. */
  function windowFor(today) {
    return { start: shiftDay(today, -WINDOW_DAYS), end: shiftDay(today, -1) };
  }

  function hasLoggedSets(session) {
    var exs = (session && session.exercises) || [];
    for (var i = 0; i < exs.length; i += 1) {
      var sets = exs[i] && exs[i].sets;
      if (Array.isArray(sets) ? sets.length > 0 : Number(sets) > 0) return true;
    }
    return false;
  }

  function sessionCounts(session) {
    if (!session || typeof session !== "object") return false;
    if (session.closed_at) return true;
    return hasLoggedSets(session);
  }

  function typeLabel(t) {
    var s = String(t || "").trim();
    if (!s) return "Session";
    return s.charAt(0).toUpperCase() + s.slice(1).toLowerCase();
  }

  /**
   * @param {Array} sessions data.sessions rows ({date, session_type, closed_at, exercises})
   * @param {string} today   America/New_York YYYY-MM-DD
   * @returns {{count:number,start:string,end:string,days:Array<{date:string,types:string[]}>}}
   */
  function countTrainingDays(sessions, today) {
    var win = windowFor(today);
    var byDay = {};
    (Array.isArray(sessions) ? sessions : []).forEach(function (s) {
      if (!sessionCounts(s)) return;
      var day = String((s && s.date) || "").slice(0, 10);
      if (!isIsoDay(day) || day < win.start || day > win.end) return;
      var types = byDay[day] || (byDay[day] = []);
      var label = typeLabel(s.session_type);
      if (types.indexOf(label) === -1) types.push(label);
    });
    var days = Object.keys(byDay)
      .sort()
      .map(function (d) {
        return { date: d, types: byDay[d] };
      });
    return { count: days.length, start: win.start, end: win.end, days: days };
  }

  function colorFor(count) {
    var n = Math.max(0, Math.min(WINDOW_DAYS, Math.floor(Number(count) || 0)));
    return COLORS[n];
  }

  function labelFor(count) {
    var n = Math.max(0, Math.min(WINDOW_DAYS, Math.floor(Number(count) || 0)));
    return "Training days (last 7): " + n + "/7";
  }

  function longDate(iso) {
    return MONTHS[Number(iso.slice(5, 7)) - 1] + " " + Number(iso.slice(8, 10));
  }

  function shortDate(iso) {
    return MONTHS[Number(iso.slice(5, 7)) - 1].slice(0, 3) + " " + Number(iso.slice(8, 10));
  }

  function joinAnd(items) {
    if (items.length <= 1) return items.join("");
    if (items.length === 2) return items[0] + ", and " + items[1];
    return items.slice(0, -1).join(", ") + ", and " + items[items.length - 1];
  }

  function joinTypes(types) {
    if (types.length <= 1) return types.join("");
    if (types.length === 2) return types[0] + " and " + types[1];
    return types.slice(0, -1).join(", ") + " and " + types[types.length - 1];
  }

  function ariaLabelFor(result) {
    var n = result.count;
    var base = "Training days (last 7): " + n + " of 7.";
    if (!n) return base + " No training days logged.";
    var parts = result.days.map(function (d) {
      return longDate(d.date) + ", " + joinTypes(d.types);
    });
    return base + " Trained on " + joinAnd(parts) + ".";
  }

  function captionFor(result) {
    var n = result.count;
    var tail = "Today is not in this window.";
    if (!n) return "No training days logged. " + tail;
    var parts = result.days.map(function (d) {
      return d.types.join(" + ") + " " + shortDate(d.date);
    });
    var rest = WINDOW_DAYS - n;
    var restBit = "";
    if (rest === 1) restBit = " · rest the other day.";
    else if (rest > 1) restBit = " · rest the other " + NUM_WORDS[rest] + " days.";
    else restBit = ".";
    return parts.join(" · ") + restBit + " " + tail;
  }

  function barHtml(result) {
    var n = result.count;
    var segs = "";
    for (var i = 0; i < WINDOW_DAYS; i += 1) {
      segs += '<span class="td-seg' + (i < n ? " filled" : "") + '"></span>';
    }
    return (
      '<div class="training-days" id="training-days" data-count="' + n + '" role="img" aria-label="' +
      esc(ariaLabelFor(result)) + '">' +
      '<div class="td-head"><span class="td-label">' + esc(labelFor(n)) + "</span></div>" +
      '<div class="td-track" aria-hidden="true">' + segs + "</div>" +
      '<p class="td-caption">' + esc(captionFor(result)) + "</p>" +
      "</div>"
    );
  }

  /** Paint the bar into #training-days-slot from a /api/dashboard payload. */
  function render(data, now) {
    var doc = root.document;
    var slot = doc && doc.getElementById("training-days-slot");
    if (!slot) return null;
    if (!data || !Array.isArray(data.sessions)) {
      slot.innerHTML = ""; // no session list: show nothing rather than a false 0/7
      return null;
    }
    var meta = data.meta || {};
    var today = isIsoDay(meta.local_today) ? String(meta.local_today) : nyToday(now);
    var result = countTrainingDays(data.sessions, today);
    slot.innerHTML = barHtml(result);
    return result;
  }

  var api = {
    WINDOW_DAYS: WINDOW_DAYS,
    COLORS: COLORS,
    EMPTY_COLOR: EMPTY_COLOR,
    windowFor: windowFor,
    nyToday: nyToday,
    countTrainingDays: countTrainingDays,
    colorFor: colorFor,
    labelFor: labelFor,
    ariaLabelFor: ariaLabelFor,
    captionFor: captionFor,
    barHtml: barHtml,
    render: render,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.FitDashTrainingDays = api;
})(typeof window !== "undefined" ? window : globalThis);
