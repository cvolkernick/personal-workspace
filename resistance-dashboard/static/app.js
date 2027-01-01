/* Resistance training dashboard front-end */
(() => {
  const $ = (id) => document.getElementById(id);

  let state = null;
  /** Inventory row currently in inline edit. Null means display-only (no write). */
  let inventoryEditId = null;
  let volumeChart = null;
  let strengthChart = null;
  let weightChart = null;
  let sleepChart = null;
  let rhrChart = null;
  let caloriesChart = null;
  let macrosChart = null;
  let hydrationChart = null;
  let selectedExercise = null;
  /** Collapse open/closed — memory + sessionStorage so GT re-renders / soft reloads keep preference. */
  // v5: reset sticky open from v4 so Training stays default-collapsed on Lift
  // (same as Meal/Targets). User toggle still wins for the rest of the session.
  const COLLAPSE_STORAGE_KEY = "fitdash-collapse-v5";
  const COLLAPSE_DEFAULTS = {
    quests: false,
    targets: false,
    "meal-sum": false,
    lift: false,
    recipes: false,
    inventory: false,
  };
  function readCollapseOpen() {
    try {
      const raw = sessionStorage.getItem(COLLAPSE_STORAGE_KEY);
      if (!raw) return { ...COLLAPSE_DEFAULTS };
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return { ...COLLAPSE_DEFAULTS };
      return { ...COLLAPSE_DEFAULTS, ...parsed };
    } catch (_) {
      return { ...COLLAPSE_DEFAULTS };
    }
  }
  const collapseOpen = readCollapseOpen();
  function persistCollapseOpen() {
    try {
      sessionStorage.setItem(COLLAPSE_STORAGE_KEY, JSON.stringify(collapseOpen));
    } catch (_) {
      /* private mode / quota — in-memory still works this session */
    }
  }
  /**
   * More tab (#955). Device localStorage, not the Today/Kitchen session map.
   * Missing or bad storage means every section starts collapsed (#986).
   * A saved boolean still wins for that section.
   */
  const MORE_COLLAPSE_STORAGE_KEY = "fitdash-more-collapse-v1";
  function moreCollapseKeys() {
    return [
      "more-ask",
      "more-targets",
      "more-hsa",
      "more-coach",
      "more-labs",
      "more-training",
      "more-suggestions",
      "more-equipment",
      "more-catalog",
      "more-mcp",
      "more-connections",
    ];
  }
  function readMoreCollapse(raw) {
    const open = {};
    moreCollapseKeys().forEach((key) => {
      open[key] = false;
    });
    if (raw == null || raw === "") return open;
    let parsed = raw;
    if (typeof raw === "string") {
      try {
        parsed = JSON.parse(raw);
      } catch (_) {
        return open;
      }
    }
    if (!parsed || typeof parsed !== "object") return open;
    moreCollapseKeys().forEach((key) => {
      if (typeof parsed[key] === "boolean") open[key] = parsed[key];
    });
    return open;
  }
  function applyMoreSection(head, body, open) {
    const next = open !== false;
    head.setAttribute("aria-expanded", next ? "true" : "false");
    if (head.classList && head.classList.toggle) {
      head.classList.toggle("is-collapsed", !next);
    }
    body.hidden = !next;
    return next;
  }
  function toggleMoreSection(head, body) {
    const open = head.getAttribute("aria-expanded") !== "false";
    return applyMoreSection(head, body, !open);
  }
  function commitMoreToggle(head, body, state) {
    const nextOpen = toggleMoreSection(head, body);
    const key = head.getAttribute("data-collapse");
    const next = readMoreCollapse(JSON.stringify(state || {}));
    if (key && Object.prototype.hasOwnProperty.call(next, key)) next[key] = nextOpen;
    return { open: nextOpen, state: next };
  }
  function loadMoreCollapseFromStorage() {
    let raw = null;
    try {
      raw = localStorage.getItem(MORE_COLLAPSE_STORAGE_KEY);
    } catch (_) {
      raw = null;
    }
    return readMoreCollapse(raw);
  }
  let moreCollapseOpen = loadMoreCollapseFromStorage();
  function persistMoreCollapse() {
    try {
      localStorage.setItem(MORE_COLLAPSE_STORAGE_KEY, JSON.stringify(moreCollapseOpen));
    } catch (_) {
      /* private mode — in-memory still works this view */
    }
  }
  function applyMoreCollapseState() {
    moreCollapseKeys().forEach((key) => {
      const head = document.querySelector(`[data-collapse="${key}"]`);
      const body = document.getElementById(`${key}-body`);
      if (!head || !body) return;
      applyMoreSection(head, body, moreCollapseOpen[key] === true);
    });
  }
  function openMoreTarget(el) {
    if (!el) return;
    const scope = (el.closest && el.closest("[data-m-panel='more']")) || el;
    const head = scope.querySelector && scope.querySelector("[data-collapse]");
    const key = head && head.getAttribute("data-collapse");
    if (
      head &&
      key &&
      key.indexOf("more-") === 0 &&
      head.getAttribute("aria-expanded") === "false"
    ) {
      const body =
        document.getElementById(head.getAttribute("aria-controls") || "") ||
        document.querySelector(`[data-collapse-body="${key}"]`);
      if (body) {
        const committed = commitMoreToggle(head, body, moreCollapseOpen);
        moreCollapseOpen = committed.state;
        persistMoreCollapse();
      }
    }
    el.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  /** Intake vs burned chart + cumulative summary window (days). */
  const CAL_IN_OUT_SPAN_DAYS = 90;

  function todayISO() {
    // Browser local civil date (matches host TZ when you open dashboard on this Mac).
    const d = new Date();
    const z = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}`;
  }

  /** App training day in America/New_York with the 4 AM cutoff. Not UTC. */
  function logDayISO(now) {
    const clock = now instanceof Date ? now : new Date();
    const fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      hourCycle: "h23",
    });
    const parts = {};
    fmt.formatToParts(clock).forEach((p) => {
      parts[p.type] = p.value;
    });
    let y = Number(parts.year);
    let m = Number(parts.month);
    let d = Number(parts.day);
    const hour = Number(parts.hour);
    if (hour < 4) {
      const prev = new Date(Date.UTC(y, m - 1, d) - 86400000);
      y = prev.getUTCFullYear();
      m = prev.getUTCMonth() + 1;
      d = prev.getUTCDate();
    }
    const z = (n) => String(n).padStart(2, "0");
    return `${y}-${z(m)}-${z(d)}`;
  }

  function newSubmissionId() {
    if (window.crypto && typeof crypto.randomUUID === "function") return crypto.randomUUID();
    return "sub-" + Date.now().toString(16) + "-" + Math.random().toString(16).slice(2);
  }

  function trainingDayISO(data) {
    const metaDay = data && data.meta && data.meta.training_day;
    if (metaDay && /^\d{4}-\d{2}-\d{2}$/.test(String(metaDay))) {
      return String(metaDay).slice(0, 10);
    }
    const wake =
      (data &&
        data.today &&
        data.today.wake_window &&
        data.today.wake_window.last_wake_at) ||
      (data && data.sleep_battery && data.sleep_battery.last_wake_at) ||
      "";
    const m = String(wake).match(/^(\d{4}-\d{2}-\d{2})/);
    if (m) {
      const wakeMs = Date.parse(wake);
      if (!Number.isNaN(wakeMs) && wakeMs <= Date.now()) return m[1];
    }
    return todayISO();
  }

  function setLogDateFromTrainingDay(data) {
    const el = $("log-date");
    if (!el || (el.dataset && el.dataset.userPick === "1")) return;
    // 4 AM ET training day. A UTC clock at 23:36 ET must not land on tomorrow.
    // Do not use last-wake (that prefilled yesterday on the next morning, #771).
    const train = data && data.meta && data.meta.training_day;
    const day =
      train && /^\d{4}-\d{2}-\d{2}$/.test(String(train))
        ? String(train).slice(0, 10)
        : logDayISO();
    el.value = day;
  }

  /** Default log date for writes without a user-picked date (Quest, Today paint).
   * Same default the Log form prefills: meta.training_day, else logDayISO()
   * (4 AM ET cutoff). Never civil meta.local_today (2026-11-25). */
  function questLogDayISO(data) {
    const train = data && data.meta && data.meta.training_day;
    return train && /^\d{4}-\d{2}-\d{2}$/.test(String(train).slice(0, 10))
      ? String(train).slice(0, 10)
      : logDayISO();
  }

  /** Fill missing civil days with 0h sleep (sleep debt). End = today. */
  function fillSleepCalendarDays(points, windowDays = 90) {
    const by = {};
    (points || []).forEach((s) => {
      if (!s || !s.date) return;
      const d = String(s.date).slice(0, 10);
      by[d] = (by[d] || 0) + (Number(s.sleep_hours) || 0);
    });
    const end = new Date();
    end.setHours(0, 0, 0, 0);
    const z = (n) => String(n).padStart(2, "0");
    const iso = (dt) =>
      `${dt.getFullYear()}-${z(dt.getMonth() + 1)}-${z(dt.getDate())}`;
    const out = [];
    for (let i = windowDays - 1; i >= 0; i--) {
      const d = new Date(end);
      d.setDate(d.getDate() - i);
      const key = iso(d);
      out.push({
        date: key,
        sleep_hours: by[key] != null ? by[key] : 0,
        source: by[key] != null ? "logged" : "implied_zero",
      });
    }
    return out;
  }

  /**
   * Open GH-lag night: quest pending and no sample is a gap, not 0h debt.
   * A logged short night (hours > 0) stays. A real miss (pendingNight empty) stays 0.
   */
  function sleepTrendValue(hours, date, pendingNight) {
    const logged = Number(hours);
    const h = Number.isFinite(logged) ? logged : 0;
    const day = String(date || "").slice(0, 10);
    const openNight = String(pendingNight || "").slice(0, 10);
    if (openNight && day === openNight && h <= 0) return null;
    return h;
  }

  function pendingOvernightDate(data) {
    const rec = (data && data.recovery) || {};
    const inputs = rec.inputs || {};
    return String(inputs.pending_overnight_date || rec.pending_overnight_date || "").slice(0, 10);
  }

  function countZeroSleepNights(values) {
    return (values || []).filter((v) => v != null && v <= 0).length;
  }

  /** Fill missing civil days with 0 ml water so unlogged days appear on the chart. */
  function fillHydrationCalendarDays(points, windowDays = 90) {
    const by = {};
    (points || []).forEach((h) => {
      if (!h || !h.date) return;
      const d = String(h.date).slice(0, 10);
      by[d] = (by[d] || 0) + (Number(h.water_ml) || 0);
    });
    const end = new Date();
    end.setHours(0, 0, 0, 0);
    const z = (n) => String(n).padStart(2, "0");
    const iso = (dt) =>
      `${dt.getFullYear()}-${z(dt.getMonth() + 1)}-${z(dt.getDate())}`;
    const out = [];
    for (let i = windowDays - 1; i >= 0; i--) {
      const d = new Date(end);
      d.setDate(d.getDate() - i);
      const key = iso(d);
      out.push({
        date: key,
        water_ml: by[key] != null ? by[key] : 0,
        source: by[key] != null ? "logged" : "implied_zero",
      });
    }
    return out;
  }

  /**
   * Daily water target from body weight (heuristic).
   * 35 ml/kg ≈ common athletic baseline (roughly 0.5 oz/lb). Not individualized
   * for heat/sweat; good enough for a chart guide line.
   */
  function hydrationTargetMlFromLbs(weightLbs) {
    const lbs = Number(weightLbs);
    if (!Number.isFinite(lbs) || lbs <= 0) return null;
    const kg = lbs / 2.2046226218;
    return Math.round(kg * 35);
  }

  /** Forward-fill last known weight onto each calendar date (lbs). */
  function weightLbsSeriesForDates(weightPoints, dates) {
    const sorted = (weightPoints || [])
      .map((w) => ({
        date: String(w.date || "").slice(0, 10),
        lbs: Number(w.weight_lbs != null ? w.weight_lbs : w.lbs),
      }))
      .filter((w) => w.date && Number.isFinite(w.lbs) && w.lbs > 0)
      .sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
    let j = 0;
    let last = null;
    // seed last with any weight on or before first date
    if (sorted.length && dates.length) {
      const first = dates[0];
      for (const w of sorted) {
        if (w.date <= first) last = w.lbs;
        else break;
      }
    }
    const out = [];
    for (const d of dates) {
      while (j < sorted.length && sorted[j].date <= d) {
        last = sorted[j].lbs;
        j += 1;
      }
      out.push(last);
    }
    return out;
  }

  /** Keep charts snappy on long series (e.g. 90d). */
  function downsamplePoints(points, maxPoints = 45) {
    if (!Array.isArray(points) || points.length <= maxPoints) return points || [];
    const out = [];
    const n = points.length;
    const step = (n - 1) / (maxPoints - 1);
    for (let i = 0; i < maxPoints; i++) {
      out.push(points[Math.round(i * step)]);
    }
    // ensure last point is exact end
    out[out.length - 1] = points[n - 1];
    return out;
  }

  function fmtNum(n) {
    if (n == null || Number.isNaN(n)) return "—";
    return Math.round(n).toLocaleString();
  }

  /** Energy vs scale: overlay `energy-weight-align.js` (5 lb aligned cap). */
  function energyWeightAlignment(opts) {
    const api =
      typeof window !== "undefined" ? window.FitDashEnergyWeightAlign : null;
    return api && typeof api.energyWeightAlignment === "function"
      ? api.energyWeightAlignment(opts)
      : null;
  }

  /** #961 line, implied burn, weekly review. Does not recompute the chips. */
  function energyScaleExtension(opts) {
    const api =
      typeof window !== "undefined" ? window.FitDashEnergyWeightAlign : null;
    return api && typeof api.energyScaleExtension === "function"
      ? api.energyScaleExtension(opts)
      : null;
  }

  function energyScaleExtra(model) {
    const api =
      typeof window !== "undefined" ? window.FitDashEnergyWeightAlign : null;
    return api && model && typeof api.extensionHtml === "function"
      ? api.extensionHtml(model)
      : "";
  }

  function recoveryClass(label) {
    const l = (label || "").toLowerCase();
    if (l === "ready") return "ready";
    if (l === "moderate" || l === "unavailable") return "moderate";
    if (l === "caution") return "caution";
    return "needs-rest";
  }

  function recoveryBadgeInner(rec) {
    const r = rec || {};
    if (r.score == null) {
      return `<span class="badge moderate">${r.label || "Unavailable"} · —</span>`;
    }
    const partial = r.inputs && r.inputs.partial ? " · partial" : "";
    return `<span class="badge ${recoveryClass(r.label)}">${r.label || "—"} · ${Math.round(Number(r.score))}${partial}</span>`;
  }

  function recoveryMissingWhy(rec) {
    const r = rec || {};
    const reasons = r.reasons || [];
    if (r.score == null) {
      return reasons[0] || "No sleep or weight in the recovery window.";
    }
    if (r.inputs && r.inputs.partial) {
      const line = reasons.find((row) => String(row).indexOf("Partial score") === 0);
      return line || "";
    }
    return "";
  }

  /** Hide the Recovery notes row (why / reasons / Health note) when it has no text. */
  function syncRecoveryNotes() {
    const box = $("recovery-notes");
    if (!box) return;
    const any =
      ["recovery-why", "recovery-reasons", "health-note"].some((id) => {
        const el = $(id);
        return el && String(el.textContent || "").trim() !== "";
      });
    box.hidden = !any;
  }

  function fmtBatteryWhen(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16);
      return d.toLocaleString(undefined, {
        weekday: "short",
        hour: "numeric",
        minute: "2-digit",
      });
    } catch (_) {
      return "—";
    }
  }

  function isoIsFuture(iso) {
    if (!iso) return false;
    const t = new Date(iso).getTime();
    return Number.isFinite(t) && t > Date.now();
  }

  function sleepBatteryMetaLine(b, mode, sleepTgt) {
    if (mode === "no_data") return "No sleep cycle yet";
    const sleeping = mode === "sleeping";
    const around = Number(b.sleep_around_hours || sleepTgt + 1).toFixed(0);
    let bits = `~${sleepTgt}h sleep · ${around}h around sleep`;
    const planned = b.planned_wake_at;
    const woke = b.last_wake_at;
    if (sleeping && planned) {
      bits += ` · wake ~${fmtBatteryWhen(planned)}`;
    } else if (woke && !isoIsFuture(woke)) {
      bits += ` · woke ${fmtBatteryWhen(woke)}`;
    } else if (planned && isoIsFuture(planned)) {
      bits += ` · wake ~${fmtBatteryWhen(planned)}`;
    }
    if (b.last_sleep_hours != null) {
      const label = sleeping ? "this cycle" : "last cycle";
      bits += ` · ${label} ${Number(b.last_sleep_hours).toFixed(1)}h`;
    }
    const extra = Number(b.extra_hours);
    if (
      !sleeping &&
      extra > 0.05 &&
      b.last_night_hours != null &&
      b.charge_sleep_hours != null
    ) {
      bits +=
        ` · recovered ${Number(b.charge_sleep_hours).toFixed(1)}h ` +
        `(${Number(b.last_night_hours).toFixed(1)} last night + ${extra.toFixed(1)} nap)`;
    }
    return bits;
  }

  function renderSleepBatteryMini(battery) {
    const el = $("sleep-battery-panel");
    if (!el) return;
    const b = battery || {};
    const pct = Math.min(
      100,
      Math.max(0, Number(b.pct_charged ?? b.pct_of_target) || 0)
    );
    const level = String(b.level || "critical").toLowerCase();
    const mode = b.mode || "no_data";
    const awakeBudget = Number(b.awake_budget_hours) || 15;
    const hoursAwake = Number(b.hours_awake) || 0;
    const untilEmpty = Number(b.hours_until_empty) || 0;
    const sleepTgt = Number(b.sleep_target_hours || b.target_hours) || 8;

    let subLabel = "remaining";
    if (mode === "sleeping") subLabel = "charging";
    else if (mode === "no_data") subLabel = "no data";
    else if (pct <= 0) subLabel = "empty · sleep";

    const tip =
      b.summary ||
      "Charge at wake scales with last night vs 8h target (capped ≤2h earlier empty) · 9h around sleep (30m wind-down + 30m onset) · 15h awake · empty = start wind-down";
    el.title = tip;

    // Compact awake-window timeline (wake → bedtime empty)
    let timelineHtml = "";
    if (mode === "awake" && awakeBudget > 0) {
      const usedPct = Math.min(100, (hoursAwake / awakeBudget) * 100);
      timelineHtml = `
        <div class="sb-timeline" aria-hidden="true">
          <div class="sb-timeline-used" style="width:${usedPct.toFixed(1)}%"></div>
        </div>
        <div class="sb-timeline-labels">
          <span>wake</span>
          <span>bedtime</span>
        </div>`;
    }

    el.innerHTML = `
      <div class="sb-panel-head">
        <span class="sb-panel-title">Sleep battery</span>
        <span class="sb-panel-hint muted">full at wake · ${awakeBudget}h awake</span>
      </div>
      <div class="sb-panel-body">
        <div class="sb-shell" aria-label="Sleep battery ${pct.toFixed(0)} percent">
          <div class="sb-fill-wrap">
            <div class="sb-fill ${level}" style="width:${pct.toFixed(0)}%"></div>
            <div class="sb-label">
              <span class="sb-big">${mode === "no_data" ? "—" : `${pct.toFixed(0)}%`}</span>
              <span class="sb-sub">${subLabel}</span>
            </div>
          </div>
        </div>
        <div class="sb-side">
          <div class="sb-stats">
            <div class="sb-stat">
              <div class="sb-stat-label">Charge</div>
              <div class="sb-stat-value">${mode === "no_data" ? "—" : `${pct.toFixed(0)}%`}</div>
            </div>
            <div class="sb-stat">
              <div class="sb-stat-label">Awake</div>
              <div class="sb-stat-value">${hoursAwake.toFixed(1)}h / ${awakeBudget}h</div>
            </div>
            <div class="sb-stat">
              <div class="sb-stat-label">Until empty</div>
              <div class="sb-stat-value">${untilEmpty.toFixed(1)}h</div>
            </div>
            <div class="sb-stat">
              <div class="sb-stat-label">Bedtime</div>
              <div class="sb-stat-value">${fmtBatteryWhen(b.empty_at)}</div>
            </div>
          </div>
          ${timelineHtml}
        </div>
        <div class="sb-badge-slot"><div id="recovery-badge"></div></div>
      </div>
      <p class="sb-summary muted">${b.summary || "Sync Google Health sleep to charge the battery."}</p>
      <p class="sb-meta muted">${sleepBatteryMetaLine(b, mode, sleepTgt)}</p>`;
  }

  /** Auto-dismiss delays (ms). Errors stay longer; 0 = until dismissed. */
  const ALERT_TTL = { ok: 5000, warn: 8000, err: 12000 };

  function showAlert(msg, kind = "warn", opts) {
    const box = $("alerts");
    if (!box) return;
    const persist = !!(opts && opts.persist);
    const el = document.createElement("div");
    el.className = `alert ${kind}`;
    el.setAttribute("role", kind === "err" ? "alert" : "status");

    const text = document.createElement("span");
    text.className = "alert-text";
    text.textContent = msg;

    const dismiss = document.createElement("button");
    dismiss.type = "button";
    dismiss.className = "alert-dismiss";
    dismiss.setAttribute("aria-label", "Dismiss");
    dismiss.textContent = "✕";
    dismiss.addEventListener("click", () => {
      el.remove();
      if (el._ttlTimer) clearTimeout(el._ttlTimer);
    });

    el.appendChild(text);
    el.appendChild(dismiss);
    box.appendChild(el);

    // Cap stack so runaway actions don't bury the page
    while (box.children.length > 5) {
      const first = box.firstElementChild;
      if (first && first._ttlTimer) clearTimeout(first._ttlTimer);
      first.remove();
    }

    const ttl = persist ? 0 : (ALERT_TTL[kind] != null ? ALERT_TTL[kind] : ALERT_TTL.warn);
    if (persist) el.classList.add("alert-persist");
    if (ttl > 0) {
      el._ttlTimer = setTimeout(() => {
        el.classList.add("alert-fade");
        setTimeout(() => el.remove(), 320);
      }, ttl);
    }
  }

  function clearAlerts() {
    const box = $("alerts");
    if (!box) return;
    Array.from(box.children).forEach((el) => {
      if (el._ttlTimer) clearTimeout(el._ttlTimer);
    });
    box.innerHTML = "";
  }

  // Same keys as workout_planner.NAME_ALIASES. Exact name or alias, never substring.
  const LOG_NAME_ALIASES = {
    "db flat press": "db-flat-press",
    "db incline press": "db-incline-press",
    "db shoulder press": "db-shoulder-press",
    "lateral raises": "lateral-raises",
    "lateral raise": "lateral-raises",
    "side lateral raise": "lateral-raises",
    "side delt raise": "lateral-raises",
    "side laterals": "lateral-raises",
    "db lateral raise": "lateral-raises",
    "dumbbell lateral raise": "lateral-raises",
    "tricep pushdowns": "tricep-pushdowns",
    "tricep pushdown": "tricep-pushdowns",
    "smith barbell row": "smith-row",
    "smith-barbell-row": "smith-row",
    "smith barbell rows": "smith-row",
    "barbell flat bench press": "barbell-flat-bench",
    "barbell flat bench": "barbell-flat-bench",
    "barbell shrugs": "barbell-shrugs",
    "barbell shrug": "barbell-shrugs",
    "hack squat": "hack-squat",
    "hack squats": "hack-squat",
    "tricep pushdowns (rope)": "tricep-pushdowns-rope",
    "tricep pushdowns (t-bar)": "tricep-pushdowns-t-bar",
    "tricep pushdowns (t bar)": "tricep-pushdowns-t-bar",
    "tricep pulldowns rope": "tricep-pushdowns-rope",
    "tricep pulldowns (rope)": "tricep-pushdowns-rope",
    "tricep pulldown rope": "tricep-pushdowns-rope",
    "tricep pulldowns t bar": "tricep-pushdowns-t-bar",
    "tricep pulldowns (t-bar)": "tricep-pushdowns-t-bar",
    "tricep pulldowns (t bar)": "tricep-pushdowns-t-bar",
    "tricep pulldown t bar": "tricep-pushdowns-t-bar",
    "tricep pulldown t-bar": "tricep-pushdowns-t-bar",
    "seated cable row": "seated-cable-row",
    "pulldowns": "pulldowns",
    "pull downs": "pulldowns",
    "assisted pullups": "assisted-pullups",
    "assisted pull-ups": "assisted-pullups",
    "machine row": "machine-row",
    "face pulls": "face-pulls",
    "db curls": "db-curls",
    "hammer curls": "hammer-curls",
    "preacher curl machine": "preacher-curl-machine",
    "preacher curl": "preacher-curl-machine",
    "machine preacher curl": "preacher-curl-machine",
    "leg press": "leg-press",
    "rdl": "rdl",
    "rdls": "rdl",
    "seated leg curls": "seated-leg-curls",
    "seated leg curl": "seated-leg-curls",
    "lying leg curl": "lying-leg-curls",
    "lying leg curls": "lying-leg-curls",
    "laying leg curl": "lying-leg-curls",
    "laying leg curls": "lying-leg-curls",
    "prone leg curl": "lying-leg-curls",
    "prone leg curls": "lying-leg-curls",
    "calf raises": "calf-raises",
    "calf raise": "calf-raises",
    "calf extensions": "calf-raises",
    "calf extension": "calf-raises",
    "machine calf raise": "calf-raises",
    "machine calf raises": "calf-raises",
    "seated calf raise": "calf-raises",
    "seated calf raises": "calf-raises",
    "db calf raises": "db-calf-raises",
    "db calf raise": "db-calf-raises",
    "dumbbell calf raises": "db-calf-raises",
    "dumbbell calf raise": "db-calf-raises",
    "standing calf raises": "db-calf-raises",
    "standing calf raise": "db-calf-raises",
    "back extension machine": "back-extension",
    "45-degree back extension": "back-extension-45",
    "45 degree back extension": "back-extension-45",
    "back extension (free weight)": "back-extension-45",
    "free weight back extension": "back-extension-45",
    "free-weight back extension": "back-extension-45",
    "back extension freeweight": "back-extension-45",
    "45-degree hyperextension": "back-extension-45",
    "45 degree hyperextension": "back-extension-45",
    "hyperextension": "back-extension-45",
    "hyperextension bench": "back-extension-45",
    "leg extension": "leg-extension",
    "leg extensions": "leg-extension",
    "leg extension machine": "leg-extension",
    "ab crunch": "ab-crunch-machine",
    "ab crunch machine": "ab-crunch-machine",
    "machine crunch": "ab-crunch-machine",
    "cable crunch": "ab-crunch-machine",
    "cable crunches": "ab-crunch-machine",
    "roman chair leg raise": "roman-chair-raise",
    "captain's chair leg raise": "roman-chair-raise",
    "captains chair leg raise": "roman-chair-raise",
    "smith bench": "smith-flat-bench",
    "smith flat bench": "smith-flat-bench",
    "smith incline bench": "smith-incline-bench",
    "smith shrugs": "smith-shrugs",
    "dumbbell shrugs": "db-shrugs",
    "dumbbell shrug": "db-shrugs",
    "db shrugs": "db-shrugs",
    "db shrug": "db-shrugs",
    "neutral shrug": "db-shrugs",
    "neutral db shrugs": "db-shrugs",
    "db floor press": "db-floor-press",
    "dumbbell floor press": "db-floor-press",
    "floor press": "db-floor-press",
    "db row": "db-row",
    "dumbbell row": "db-row",
    "one arm row": "db-row",
    "goblet squat": "goblet-squat",
    "db goblet squat": "goblet-squat",
  };

  // Same groups as workout_planner.TREND_GROUP_BY_ID. Anchor id is the
  // historical bare name, not a sibling variant (#1134).
  const TREND_GROUP_BY_ID = {
    "tricep-pushdowns": "tricep-pushdowns",
    "tricep-pushdowns-rope": "tricep-pushdowns",
    "tricep-pushdowns-t-bar": "tricep-pushdowns",
  };

  function normExerciseName(name) {
    return String(name || "")
      .trim()
      .toLowerCase()
      .replace(/\s+/g, " ");
  }

  function slugExerciseName(name) {
    const s = String(name || "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "");
    return s || "exercise";
  }

  function catalogById(catalog) {
    const by = {};
    for (const ex of (catalog && catalog.exercises) || []) {
      if (ex && ex.id) by[String(ex.id)] = ex;
    }
    return by;
  }

  /**
   * Catalog id from exact name or alias. Never substring
   * (Calf Raises is not inside DB Calf Raises).
   */
  function exerciseRetired(ex) {
    return !!(ex && (ex.retired === true || ex.selectable === false));
  }

  function canonicalExerciseId(exerciseName, catalog) {
    const key = normExerciseName(exerciseName);
    if (!key) return null;
    const byId = catalog ? catalogById(catalog) : null;
    // #1444: the stored custom row must not shadow the catalog's Smith Row.
    if (key === "smith-barbell-row" || key === "smith barbell row" || key === "smith barbell rows") {
      if (!byId || byId["smith-row"]) return "smith-row";
    }
    // Exact name and the row's own aliases win over LOG_NAME_ALIASES so a
    // retired lift (Cable Crunch) still resolves after its selection alias
    // points at the replacement.
    if (byId) {
      for (const eid of Object.keys(byId)) {
        if (normExerciseName(byId[eid].name) === key) return eid;
      }
      for (const eid of Object.keys(byId)) {
        const aliases = Array.isArray(byId[eid].aliases) ? byId[eid].aliases : [];
        if (aliases.some((a) => normExerciseName(a) === key)) return eid;
      }
      const slug = slugExerciseName(exerciseName);
      if (byId[slug]) return slug;
    }
    const alias = LOG_NAME_ALIASES[key];
    if (alias && (!byId || byId[alias])) return alias;
    return null;
  }

  /**
   * Most recent logged sets. Same rule as planner last_performance:
   * weight and reps come from the first working set. A later heavier
   * set does not change the Last line (#977).
   */
  function lastPerformanceForLog(sessions, exerciseName, catalog) {
    const target = normExerciseName(exerciseName);
    if (!target) return null;
    const targetId = canonicalExerciseId(exerciseName, catalog);
    const ordered = (sessions || []).slice().sort((a, b) => {
      const da = String((a && a.date) || "");
      const db = String((b && b.date) || "");
      if (da === db) return 0;
      return da < db ? 1 : -1;
    });
    function scan(match) {
      for (const s of ordered) {
        for (const ex of (s && s.exercises) || []) {
          const logged = normExerciseName(ex && ex.name);
          if (!logged) continue;
          const loggedId = canonicalExerciseId(ex.name, catalog);
          if (!match(logged, loggedId)) continue;
          const sets = Array.isArray(ex.sets) ? ex.sets.filter((st) => st && st.weight_lbs != null && st.weight_lbs !== "") : [];
          if (!sets.length) continue;
          const first = sets[0];
          const totalSets = sets.reduce((sum, st) => sum + (Number(st.sets) || 0), 0);
          return {
            date: String(s.date || "").slice(0, 10),
            weight_lbs: Number(first.weight_lbs),
            sets: totalSets || Number(first.sets) || 1,
            reps: Number(first.reps) || 0,
          };
        }
      }
      return null;
    }
    const own = scan((logged, loggedId) => {
      if (logged === target) return true;
      return !!(targetId && loggedId && loggedId === targetId);
    });
    if (own) return own;
    const group = targetId && TREND_GROUP_BY_ID[targetId];
    if (!group || group === targetId) return null;
    return scan((_logged, loggedId) => loggedId === group);
  }

  function catalogForLogMatch() {
    const catalog = state && state.workout_store && state.workout_store.catalog;
    if (!catalog || !Array.isArray(catalog.exercises)) return null;
    return catalog;
  }

  /**
   * Empty number row. Last performance stays on the reference line (#949).
   * Never seed 1×10 or a logged load into the inputs.
   */
  function performanceSetPrefill() {
    return { weight_lbs: "", sets: "", reps: "" };
  }

  function fmtLogLoad(n) {
    const v = Number(n);
    if (!Number.isFinite(v)) return "";
    if (Math.abs(v - Math.round(v)) < 1e-9) return String(Math.round(v));
    return String(v);
  }

  function planPrescriptionForName(name, data) {
    const src = data || state || {};
    const wanted = normExerciseName(name);
    if (!wanted) return null;
    const wantedId = canonicalExerciseId(name, (src.workout_store && src.workout_store.catalog) || catalogForLogMatch());
    const pools = [];
    const full = src.workout_store && src.workout_store.plan;
    if (full && !full.is_rest_day) pools.push.apply(pools, full.exercises || []);
    const today =
      (src.coach && src.coach.today && src.coach.today.workout) || src.workout || null;
    if (today && !today.is_rest_day) pools.push.apply(pools, today.exercises || []);
    for (const ex of pools) {
      const exName = ex && ex.name;
      const same =
        normExerciseName(exName) === wanted ||
        (wantedId &&
          canonicalExerciseId(
            exName,
            (src.workout_store && src.workout_store.catalog) || catalogForLogMatch()
          ) === wantedId);
      if (!same) continue;
      const nested = ex && ex.prescription && typeof ex.prescription === "object" ? ex.prescription : {};
      const weight = nested.weight_lbs != null && nested.weight_lbs !== "" ? nested.weight_lbs : ex.weight_lbs;
      const sets = nested.sets != null ? nested.sets : ex.sets;
      const reps = nested.reps != null ? nested.reps : ex.reps;
      const unlogged = (nested.load_source === "unlogged" || ex.load_source === "unlogged") && (weight == null || weight === "");
      if (unlogged && sets != null && reps != null) return { weight_lbs: null, sets, reps, unlogged: true };
      if (weight == null || weight === "" || sets == null || reps == null) continue;
      return { weight_lbs: weight, sets, reps };
    }
    return null;
  }

  /**
   * Read-only card line. Not a placeholder and not an input value.
   * Reads weight, then reps, then sets, like the boxes under it:
   * "Plan 50 for 6 × 4 · Last 50 for 5 × 2".
   */
  function catalogUnitHint(name, data) {
    const src = data || (typeof state !== "undefined" ? state : null) || {};
    const cat = (src.workout_store && src.workout_store.catalog) || (typeof catalogForLogMatch === "function" ? catalogForLogMatch() : null) || {};
    const list = Array.isArray(cat.exercises) ? cat.exercises : [];
    const wanted = typeof normExerciseName === "function" ? normExerciseName(name) : String(name || "").trim().toLowerCase();
    let ex = null;
    if (wanted) {
      ex = list.find((e) => e && (
        (typeof normExerciseName === "function" ? normExerciseName(e.name) : String(e.name || "").trim().toLowerCase()) === wanted ||
        String(e.id || "").toLowerCase() === wanted
      )) || null;
    }
    if (ex && (ex.weight_unit_hint || ex.unit_hint)) {
      return String(ex.weight_unit_hint || ex.unit_hint).trim();
    }
    const nm = String((ex && ex.name) || name || "").toLowerCase();
    const equip = Array.isArray(ex && ex.equipment) ? ex.equipment.map((e) => String(e || "").toLowerCase()) : [];
    if (nm.includes("assisted") || equip.includes("assisted_bodyweight")) return "lbs counterbalance";
    if (equip.some((e) => e.includes("dumbbell")) || nm.startsWith("db ") || nm.includes("dumbbell")) return "lbs per dumbbell";
    if (equip.some((e) => e.includes("kettlebell")) || nm.startsWith("kb ") || nm.includes("kettlebell")) return "lbs per kettlebell";
    if (equip.some((e) => e.includes("smith")) || nm.includes("smith")) return "lbs (plates + bar)";
    if (equip.some((e) => e.includes("barbell") || e.includes("ez_bar") || e.includes("trap_bar"))) return "lbs total (bar + plates)";
    if (equip.some((e) => e.includes("plate_loaded") || e.includes("sled")) || nm.includes("leg press")) return "lbs (plates loaded)";
    if (equip.some((e) => e.includes("cable") || e.includes("machine") || e.includes("pulley") || e.includes("stack") || e.includes("pec_deck"))) return "lbs (pin stack)";
    if (equip.length && equip.every((e) => ["bodyweight", "pullup_bar", "dip_bars", "bench", "mat"].includes(e))) return "lbs added (or BW)";
    return "lbs";
  }

  function logReferenceText(name, data) {
    const src = data || state || {};
    const parts = [];
    const plan = planPrescriptionForName(name, src);
    if (plan) {
      const load = fmtLogLoad(plan.weight_lbs);
      if (load) parts.push(`Plan ${load} for ${plan.reps} × ${plan.sets}`);
    }
    const last = lastPerformanceForLog(
      src.sessions || [],
      name,
      (src.workout_store && src.workout_store.catalog) || catalogForLogMatch()
    );
    if (last && last.weight_lbs != null && last.sets != null && last.reps != null) {
      const load = fmtLogLoad(last.weight_lbs);
      if (load) parts.push(`Last ${load} for ${last.reps} × ${last.sets}`);
    }
    if (!parts.length && name && plan && plan.unlogged) {
      const hint = typeof catalogUnitHint === "function" ? catalogUnitHint(name, src) : "lbs";
      parts.push(`Enter starting weight (${hint})`);
    }
    return parts.join(" · ");
  }

  function paintLogReference(card, data) {
    if (!card || !card.querySelector) return "";
    const line = card.querySelector(".log-rx");
    if (!line) return "";
    const sel = card.querySelector(".ex-name");
    const name = sel ? String(sel.value || "").trim() : "";
    const text = name ? logReferenceText(name, data) : "";
    line.textContent = text;
    if (name && card.querySelectorAll) {
      const hint = typeof catalogUnitHint === "function" ? catalogUnitHint(name, data) : "lbs";
      const isUnlogged = !text || text.indexOf("Enter starting weight") !== -1;
      card.querySelectorAll(".set-weight").forEach((inp) => {
        if (!inp || typeof inp.setAttribute !== "function") return;
        if (isUnlogged) {
          inp.setAttribute("placeholder", `Enter starting weight (${hint})`);
        } else {
          inp.removeAttribute("placeholder");
        }
      });
    }
    return text;
  }

  function clearCardSetInputs(card) {
    const wrap = card && card.querySelector ? card.querySelector(".set-rows") : null;
    if (!wrap) return;
    wrap.innerHTML = "";
    addSetRow(wrap, performanceSetPrefill());
  }

  /** Exercise change clears numbers. It does not load last performance (#949). */
  function fillCardFromLastPerformance(card) {
    clearCardSetInputs(card);
    paintLogReference(card);
    return performanceSetPrefill();
  }

  function markManualLogUserTouched() {
    const rows = $("exercise-rows");
    if (rows && rows.dataset) rows.dataset.userTouched = "1";
  }

  function onManualLogExerciseChange(card) {
    if (card && card.dataset) card.dataset.userSelect = "1";
    markManualLogUserTouched();
    fillCardFromLastPerformance(card);
  }

  function eventTargetIsSetWeight(el) {
    if (!el) return false;
    if (el.classList && typeof el.classList.contains === "function") {
      return el.classList.contains("set-weight");
    }
    return String(el.className || "")
      .split(/\s+/)
      .includes("set-weight");
  }

  function manualLogNumberAttr(value) {
    if (value == null || value === "") return "";
    return ` value="${String(value)}"`;
  }

  function addSetRow(setsWrap, prefill = {}) {
    const row = document.createElement("div");
    row.className = "set-row";
    const src = prefill || {};
    row.innerHTML = `
      <label>Weight (lbs)
        <input type="number" class="set-weight" min="0" step="0.5" inputmode="decimal"${manualLogNumberAttr(src.weight_lbs)} />
      </label>
      <label>Reps
        <input type="number" class="set-reps" min="1" step="1" inputmode="numeric"${manualLogNumberAttr(src.reps)} />
      </label>
      <label>Sets
        <input type="number" class="set-sets" min="1" step="1" inputmode="numeric"${manualLogNumberAttr(src.sets)} />
      </label>
      <button type="button" class="set-remove" aria-label="Remove set">✕</button>
    `;
    row.querySelector(".set-remove").addEventListener("click", () => {
      if (setsWrap.querySelectorAll(".set-row").length > 1) row.remove();
    });
    setsWrap.appendChild(row);
  }

  const LIBRARY_SESSION_ORDER = ["push", "pull", "legs"];
  // Same filters as test_noise.is_test_exercise_name / planner status rows.
  const LIBRARY_HISTORY_SKIP_RE = /(skeptic|persist\s*probe|canary|e2e\s*test|probe\s*press|^already trained today)/i;
  const LIBRARY_GROUP_LABEL = {
    push: "Push",
    pull: "Pull",
    legs: "Legs",
    other: "Other",
    logged: "Not in library",
    history: "Recent lifts (library not loaded)",
  };

  /**
   * Optgroup key only: first push, pull, or legs tag in catalog order.
   * The Session type dropdown is the save key.
   */
  function catalogHomeSession(types) {
    const tags = (types || []).map((t) => String(t).toLowerCase());
    const home = tags.find((t) => LIBRARY_SESSION_ORDER.includes(t));
    return home || tags[0] || "other";
  }

  /**
   * Every push/pull/legs optgroup a catalog row belongs in. Dual-tagged rows
   * (Smith Shrugs: pull, push) show under each, so a Push day can find them.
   */
  function catalogLogSessions(types) {
    const tags = (types || []).map((t) => String(t).toLowerCase());
    const hits = LIBRARY_SESSION_ORDER.filter((s) => tags.includes(s));
    return hits.length ? hits : [catalogHomeSession(types)];
  }

  /**
   * Catalog row for a logged or typed name (id, exact name, NAME_ALIASES,
   * catalog_guard aliases). Never substring. Null when there is no row.
   */
  function catalogRowForLogName(name, catalog) {
    const cat = catalog || {};
    const id = canonicalExerciseId(name, cat);
    if (!id) return null;
    for (const ex of cat.exercises || []) {
      if (ex && String(ex.id || "") === id && String(ex.name || "").trim()) return ex;
    }
    return null;
  }

  /** Catalog display name when a row exists, else the name as given. */
  function canonicalLogPickerName(name, catalog) {
    const raw = String(name || "").trim();
    if (!raw) return "";
    const row = catalogRowForLogName(raw, catalog);
    return row ? String(row.name).trim() : raw;
  }

  /**
   * Lifts with history: the chart's canonical list (top_exercises), or every
   * logged name when that list is missing, each with its most recent session type. Test canaries and
   * "Already trained today" status rows are skipped. Stored logs are untouched.
   */
  function historyLogLifts(src) {
    const data = src || {};
    const sessions = (data.sessions || []).slice().sort((a, b) => {
      const da = String((a && a.date) || "");
      const db = String((b && b.date) || "");
      if (da === db) return 0;
      return da < db ? 1 : -1;
    });
    const out = [];
    const seen = new Set();
    const add = (name, session) => {
      const clean = String(name || "").trim();
      const key = normExerciseName(clean);
      if (!key || seen.has(key) || LIBRARY_HISTORY_SKIP_RE.test(clean)) return;
      seen.add(key);
      out.push({ name: clean, session: String(session || "").toLowerCase() });
    };
    const lastType = {};
    for (const s of sessions) {
      for (const ex of (s && s.exercises) || []) {
        const key = normExerciseName(ex && ex.name);
        if (key && !(key in lastType)) lastType[key] = (s && s.session_type) || "";
      }
    }
    const ranked = Array.isArray(data.top_exercises) ? data.top_exercises : [];
    if (ranked.length) {
      // Same canonical names as the history chart (#exercise-select).
      ranked.forEach((name) => add(name, lastType[normExerciseName(name)]));
      return out;
    }
    for (const s of sessions) {
      for (const ex of (s && s.exercises) || []) add(ex && ex.name, s && s.session_type);
    }
    return out;
  }

  /**
   * Log dropdown names. Catalog is the name source of truth:
   * `available=true` rows, plus any catalog row (even `available=false`) or
   * unmatched logged name that has history, under its canonical name.
   * Off-library rows stay off the auto-plan; they are only selectable here.
   */
  function libraryLogExercises(includeName) {
    const catalog =
      (state && state.workout_store && state.workout_store.catalog) || {};
    // No catalog rows means the library failed to load. History alone is not the
    // library, so it is listed apart and labelled, never as a full-looking list.
    const libraryLoaded =
      Array.isArray(catalog.exercises) && catalog.exercises.length > 0;
    const items = [];
    const seen = new Set();
    const named = new Set();
    const addItem = (name, session) => {
      const key = name.toLowerCase();
      const slot = `${session}|${key}`;
      if (seen.has(slot)) return;
      seen.add(slot);
      named.add(key);
      items.push({ name, session });
    };
    const addRow = (ex) => {
      const name = String(ex.name || "").trim();
      if (!name) return;
      catalogLogSessions(ex.session_types).forEach((session) => addItem(name, session));
    };
    for (const ex of catalog.exercises || []) {
      // Retired rows stay out of the picker even if a library overlay flips available.
      if (!ex || !ex.available || ex.retired === true || ex.selectable === false) continue;
      if (ex.id === "smith-barbell-row") {
        const canonical = (catalog.exercises || []).find((row) => row && row.id === "smith-row");
        if (canonical) {
          if (canonical.retired !== true && canonical.selectable !== false) addRow(canonical);
          continue;
        }
      }
      addRow(ex);
    }
    for (const lift of historyLogLifts(state)) {
      const row = catalogRowForLogName(lift.name, catalog);
      if (row) {
        // Retired rows stay in history charts. They are not selectable again.
        if (row.retired === true || row.selectable === false) continue;
        if (!named.has(String(row.name).trim().toLowerCase())) addRow(row);
        continue;
      }
      if (named.has(lift.name.toLowerCase())) continue;
      const session = !libraryLoaded
        ? "history"
        : LIBRARY_SESSION_ORDER.includes(lift.session)
          ? lift.session
          : "other";
      addItem(lift.name, session);
    }
    items.sort((a, b) => {
      const ao = LIBRARY_SESSION_ORDER.indexOf(a.session);
      const bo = LIBRARY_SESSION_ORDER.indexOf(b.session);
      const ag = ao === -1 ? 99 : ao;
      const bg = bo === -1 ? 99 : bo;
      if (ag !== bg) return ag - bg;
      return a.name.localeCompare(b.name);
    });
    const extra = String(includeName || "").trim();
    if (extra && !named.has(extra.toLowerCase())) {
      items.push({ name: extra, session: "logged" });
    }
    return items;
  }

  function fillExerciseNameSelect(sel, selectedName) {
    if (!sel) return;
    const loaded = !!(state && state.workout_store && state.workout_store.catalog);
    const wanted = canonicalLogPickerName(
      selectedName != null ? selectedName : sel.value || "",
      loaded ? state.workout_store.catalog : null
    );
    const items = libraryLogExercises(wanted);
    sel.innerHTML = "";
    if (!wanted) {
      const ph = document.createElement("option");
      ph.value = "";
      ph.textContent =
        loaded && !items.length ? "No exercises in library" : "Select exercise";
      sel.appendChild(ph);
    }
    const groups = new Map();
    items.forEach((it) => {
      if (!groups.has(it.session)) groups.set(it.session, []);
      groups.get(it.session).push(it);
    });
    ["push", "pull", "legs", "other", "history", "logged"].forEach((key) => {
      const rows = groups.get(key);
      if (!rows || !rows.length) return;
      const og = document.createElement("optgroup");
      og.label = LIBRARY_GROUP_LABEL[key] || key;
      rows.forEach((it) => {
        const opt = document.createElement("option");
        opt.value = it.name;
        opt.textContent = it.name;
        og.appendChild(opt);
      });
      sel.appendChild(og);
    });
    if (wanted) sel.value = wanted;
    sel.required = true;
    sel.disabled = loaded && items.length === 0 && !wanted;
  }

  function refreshExerciseNameSelects() {
    document.querySelectorAll("#exercise-rows select.ex-name").forEach((sel) => {
      fillExerciseNameSelect(sel, sel.value);
    });
  }

  /**
   * One exercise card with multiple set groups.
   * Saves as: Name: 50 lbs x 1 x 10, 45 lbs x 1 x 8  (matches existing logs)
   * prefill.name selects the lift. Numbers stay empty (#949).
   * source is the dashboard payload used for the read-only plan/last line.
   */
  function addExerciseRow(prefill = {}, source) {
    const wrap = $("exercise-rows");
    const card = document.createElement("div");
    card.className = "exercise-card";

    const setPrefills = [performanceSetPrefill()];

    card.innerHTML = `
      <div class="exercise-card-head">
        <label class="ex-name-label">Exercise
          <select class="ex-name" required aria-label="Exercise"></select>
        </label>
        <button type="button" class="ex-remove" aria-label="Remove exercise">Remove</button>
      </div>
      <div class="muted log-rx"></div>
      <div class="set-rows"></div>
      <div class="exercise-card-actions">
        <button type="button" class="btn-add-set">+ Set</button>
        <span class="muted set-hint">Different weights? Add a set per load. Same load ×3 → set Sets=3. Saving again adds a set and keeps the one already saved. PR is auto-tagged from history on save.</span>
      </div>
    `;
    fillExerciseNameSelect(card.querySelector(".ex-name"), prefill.name || "");
    const nameSel = card.querySelector(".ex-name");
    nameSel.addEventListener("change", () => onManualLogExerciseChange(card));
    card.addEventListener("input", (ev) => {
      markManualLogUserTouched();
      if (card.dataset) card.dataset.userEdited = "1";
      if (!eventTargetIsSetWeight(ev && ev.target)) return;
      if (card.dataset) card.dataset.userWeight = "1";
    });

    const setsWrap = card.querySelector(".set-rows");
    setPrefills.forEach((s) => addSetRow(setsWrap, s));
    paintLogReference(card, source);

    card.querySelector(".btn-add-set").addEventListener("click", () => {
      markManualLogUserTouched();
      const last = setsWrap.querySelector(".set-row:last-child");
      const pref = last
        ? {
            weight_lbs: last.querySelector(".set-weight").value,
            sets: last.querySelector(".set-sets").value,
            reps: last.querySelector(".set-reps").value,
          }
        : performanceSetPrefill();
      addSetRow(setsWrap, pref);
      setsWrap.querySelector(".set-row:last-child .set-weight")?.focus();
    });

    card.querySelector(".ex-remove").addEventListener("click", () => {
      markManualLogUserTouched();
      if ($("exercise-rows").children.length > 1) card.remove();
    });

    wrap.appendChild(card);
  }

  function manualLogFormTouched(wrap) {
    if (!wrap) return false;
    if (wrap.dataset && wrap.dataset.userTouched === "1") return true;
    const cards = wrap.querySelectorAll ? wrap.querySelectorAll(".exercise-card") : [];
    for (const card of cards) {
      if (
        card.dataset &&
        (card.dataset.userSelect === "1" ||
          card.dataset.userWeight === "1" ||
          card.dataset.userEdited === "1")
      ) {
        return true;
      }
    }
    return false;
  }

  /** Plan lift names for an untouched log. Numbers stay empty (#949). */
  function manualLogPlanPrefills(data) {
    const src = data || state || {};
    const full = src.workout_store && src.workout_store.plan;
    if (full && !full.is_rest_day && (full.exercises || []).length) {
      return prefillsFromWorkoutPlan(full);
    }
    const today =
      (src.coach && src.coach.today && src.coach.today.workout) ||
      src.workout ||
      null;
    if (!today || today.is_rest_day || !(today.exercises || []).length) return [];
    return today.exercises.map((ex) => ({
      name: ex.name,
      sets: [{ weight_lbs: "", sets: "", reps: "" }],
    }));
  }

  /**
   * Seed a still-blank log from today's plan once.
   * A later refresh leaves an edited weight or a changed exercise alone.
   */
  function applyManualLogPlanPrefill(data) {
    const wrap = $("exercise-rows");
    if (!wrap || manualLogFormTouched(wrap)) return;
    if (wrap.dataset && wrap.dataset.planSeeded === "1") return;
    const cards = [...wrap.querySelectorAll(".exercise-card")];
    if (cards.length > 1) return;
    if (cards.length === 1) {
      const name = String(
        (cards[0].querySelector(".ex-name") || {}).value || ""
      ).trim();
      const weight = String(
        (cards[0].querySelector(".set-weight") || {}).value || ""
      ).trim();
      if (name || weight) return;
    }
    const prefills = manualLogPlanPrefills(data);
    if (!prefills.length) return;
    wrap.innerHTML = "";
    prefills.forEach((p) => addExerciseRow(p, data));
    if (wrap.dataset) wrap.dataset.planSeeded = "1";
  }

  function typedSetFromRow(row) {
    const raw = (sel) => {
      const el = row.querySelector(sel);
      return String(el && el.value != null ? el.value : "").trim();
    };
    const weight = raw(".set-weight");
    const sets = raw(".set-sets");
    const reps = raw(".set-reps");
    if (weight === "" && sets === "" && reps === "") return null;
    if (weight === "" || sets === "" || reps === "") return { partial: true };
    const weight_lbs = Number(weight);
    const setN = Number(sets);
    const repN = Number(reps);
    if (!Number.isFinite(weight_lbs) || !Number.isFinite(setN) || !Number.isFinite(repN)) {
      return { partial: true };
    }
    return { weight_lbs, sets: setN, reps: repN };
  }

  /** Complete rows only. Empty rows are omitted. Partial rows set partial. */
  function manualLogDraftState() {
    const wrap = $("exercise-rows");
    const exercises = [];
    let partial = false;
    if (!wrap) return { exercises, partial };
    for (const card of wrap.querySelectorAll(".exercise-card")) {
      const name = card.querySelector(".ex-name").value.trim();
      const sets = [];
      for (const row of card.querySelectorAll(".set-row")) {
        const typed = typedSetFromRow(row);
        if (!typed) continue;
        if (typed.partial) {
          partial = true;
          continue;
        }
        sets.push({
          weight_lbs: typed.weight_lbs,
          sets: typed.sets,
          reps: typed.reps,
        });
      }
      if (!sets.length) continue;
      exercises.push({ name, sets });
    }
    return { exercises, partial };
  }

  function collectExercises() {
    return manualLogDraftState().exercises;
  }

  function destroyChart(c) {
    if (c) c.destroy();
  }

  /** Charts often measure wrong while their panel is display:none — fix on tab show. */
  function resizeAllCharts() {
    [
      volumeChart,
      strengthChart,
      weightChart,
      sleepChart,
      rhrChart,
      caloriesChart,
      macrosChart,
      hydrationChart,
    ].forEach((c) => {
      try {
        if (c && typeof c.resize === "function") c.resize();
      } catch (_) {
        /* ignore */
      }
    });
  }

  function prefersReducedMotion() {
    try {
      return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch (_) {
      return false;
    }
  }

  function chartDefaults() {
    return {
      responsive: true,
      maintainAspectRatio: false,
      animation: prefersReducedMotion() ? false : undefined,
      plugins: {
        legend: { labels: { color: "#8b9bb4" } },
      },
      scales: {
        x: {
          ticks: { color: "#8b9bb4", maxRotation: 0, autoSkip: true, maxTicksLimit: 8 },
          grid: { color: "rgba(45,58,79,0.6)" },
        },
        y: {
          ticks: { color: "#8b9bb4" },
          grid: { color: "rgba(45,58,79,0.6)" },
        },
      },
    };
  }

  /** Linear regression y = a + b*x over finite values; returns series aligned to values. */
  function linearTrend(values) {
    const pts = [];
    values.forEach((v, i) => {
      if (v != null && !Number.isNaN(Number(v))) pts.push({ x: i, y: Number(v) });
    });
    if (pts.length < 2) return values.map(() => null);
    const n = pts.length;
    const meanX = pts.reduce((s, p) => s + p.x, 0) / n;
    const meanY = pts.reduce((s, p) => s + p.y, 0) / n;
    let num = 0;
    let den = 0;
    pts.forEach((p) => {
      num += (p.x - meanX) * (p.y - meanY);
      den += (p.x - meanX) ** 2;
    });
    if (den === 0) return values.map(() => null);
    const b = num / den;
    const a = meanY - b * meanX;
    return values.map((_, i) => a + b * i);
  }

  /** Rolling mean over the last `window` finite points (trailing). */
  function rollingAverage(values, window) {
    const out = [];
    for (let i = 0; i < values.length; i++) {
      const slice = [];
      for (let j = Math.max(0, i - window + 1); j <= i; j++) {
        const v = values[j];
        if (v != null && !Number.isNaN(Number(v))) slice.push(Number(v));
      }
      out.push(slice.length ? slice.reduce((s, x) => s + x, 0) / slice.length : null);
    }
    return out;
  }

  /**
   * Trailing mean of daily calorie-share percents over `window` civil days.
   * Null and non-numeric days are skipped (not averaged in as 0).
   * A point stays null until the window holds at least `minLogged` finite days.
   * The health-goal judge calls this with window 30 and minLogged 21.
   */
  function macroRollingShare(values, window, minLogged) {
    const list = values || [];
    const w = Number(window);
    const need = Number(minLogged);
    const out = [];
    for (let i = 0; i < list.length; i++) {
      const start =
        Number.isFinite(w) && w > 0 ? Math.max(0, i - Math.floor(w) + 1) : 0;
      let n = 0;
      let sum = 0;
      for (let j = start; j <= i; j++) {
        const v = list[j];
        if (v == null || !Number.isFinite(Number(v))) continue;
        sum += Number(v);
        n += 1;
      }
      if (!Number.isFinite(need) || n < need) out.push(null);
      else out.push(Math.round((sum / n) * 10) / 10);
    }
    return out;
  }

  /** Finite points in the trailing `window` ending at the last index. */
  function macroTrailingLoggedCount(values, window) {
    const list = values || [];
    if (!list.length) return 0;
    const w = Number(window);
    const i = list.length - 1;
    const start =
      Number.isFinite(w) && w > 0 ? Math.max(0, i - Math.floor(w) + 1) : 0;
    let n = 0;
    for (let j = start; j <= i; j++) {
      const v = list[j];
      if (v != null && Number.isFinite(Number(v))) n += 1;
    }
    return n;
  }

  function rollingMedian(values, window) {
    const out = [];
    for (let i = 0; i < values.length; i++) {
      const slice = [];
      for (let j = Math.max(0, i - window + 1); j <= i; j++) {
        const v = values[j];
        if (v != null && !Number.isNaN(Number(v))) slice.push(Number(v));
      }
      if (!slice.length) {
        out.push(null);
        continue;
      }
      slice.sort((a, b) => a - b);
      const mid = Math.floor(slice.length / 2);
      out.push(
        slice.length % 2 ? slice[mid] : (slice[mid - 1] + slice[mid]) / 2
      );
    }
    return out;
  }

  /** Missing RHR days stay null (never 0 bpm). Silent skip when empty. */
  function fillRhrCalendarDays(points, windowDays = 90) {
    const by = {};
    (points || []).forEach((r) => {
      if (!r || !r.date) return;
      const bpm = Number(r.bpm);
      if (!Number.isFinite(bpm) || bpm <= 0) return;
      by[String(r.date).slice(0, 10)] = bpm;
    });
    const end = new Date();
    end.setHours(0, 0, 0, 0);
    const z = (n) => String(n).padStart(2, "0");
    const iso = (dt) =>
      `${dt.getFullYear()}-${z(dt.getMonth() + 1)}-${z(dt.getDate())}`;
    const out = [];
    for (let i = windowDays - 1; i >= 0; i--) {
      const d = new Date(end);
      d.setDate(d.getDate() - i);
      const key = iso(d);
      out.push({
        date: key,
        bpm: by[key] != null ? by[key] : null,
      });
    }
    return out;
  }

  /**
   * Points whose civil date is inside the last `windowDays` days ending on
   * `asOf` (local today when omitted), inclusive. Same span as the other 90d
   * charts: the end date and the previous windowDays-1 days.
   */
  function clipToRecentCalendarDays(points, windowDays, asOf) {
    const spanRaw = Number(windowDays);
    const span = Number.isFinite(spanRaw) && spanRaw > 0 ? Math.floor(spanRaw) : 90;
    const z = (n) => String(n).padStart(2, "0");
    let end = String(asOf || "").slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(end)) {
      const dt = new Date();
      end = `${dt.getFullYear()}-${z(dt.getMonth() + 1)}-${z(dt.getDate())}`;
    }
    const parts = end.split("-").map(Number);
    const startDt = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    startDt.setUTCDate(startDt.getUTCDate() - (span - 1));
    const start = `${startDt.getUTCFullYear()}-${z(startDt.getUTCMonth() + 1)}-${z(startDt.getUTCDate())}`;
    return (points || []).filter((p) => {
      const d = String((p && p.date) || "").slice(0, 10);
      return /^\d{4}-\d{2}-\d{2}$/.test(d) && d >= start && d <= end;
    });
  }

  /** Last weight minus goal. Positive: still above the goal. */
  function weightGoalGapLabel(lastLbs, goalLbs) {
    const last = Number(lastLbs);
    const goal = Number(goalLbs);
    if (!Number.isFinite(last) || !Number.isFinite(goal)) return "";
    const gap = last - goal;
    if (gap > 0) return `+${gap.toFixed(1)} lb above goal`;
    if (gap < 0) return `${Math.abs(gap).toFixed(1)} lb below goal`;
    return "0.0 lb above goal";
  }

  /**
   * OLS slope per array index. This is not a calendar-day rate.
   * One index equals one civil day only for a dense filled series
   * (daily tonnage, sleep, resting HR, hydration).
   */
  function trendSlopePerIndex(values) {
    const pts = [];
    values.forEach((v, i) => {
      if (v != null && !Number.isNaN(Number(v))) pts.push({ x: i, y: Number(v) });
    });
    if (pts.length < 2) return null;
    const n = pts.length;
    const meanX = pts.reduce((s, p) => s + p.x, 0) / n;
    const meanY = pts.reduce((s, p) => s + p.y, 0) / n;
    let num = 0;
    let den = 0;
    pts.forEach((p) => {
      num += (p.x - meanX) * (p.y - meanY);
      den += (p.x - meanX) ** 2;
    });
    if (den === 0) return null;
    return num / den;
  }

  /**
   * OLS slope in y per calendar day.
   * x is whole UTC days since the earliest finite point's date.
   * points: [{date, value}]. Null when fewer than 2 dated values,
   * or when every point falls on the same civil day.
   */
  function trendSlopePerDay(points) {
    const rows = [];
    (points || []).forEach((p) => {
      if (!p) return;
      const raw = p.value != null ? p.value : p.y;
      const y = Number(raw);
      if (!Number.isFinite(y)) return;
      const date = String(p.date || "").slice(0, 10);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return;
      const parts = date.split("-").map(Number);
      const utc = Date.UTC(parts[0], parts[1] - 1, parts[2]);
      if (!Number.isFinite(utc)) return;
      rows.push({ utc: utc, y: y });
    });
    if (rows.length < 2) return null;
    let origin = rows[0].utc;
    rows.forEach((r) => {
      if (r.utc < origin) origin = r.utc;
    });
    const pts = rows.map((r) => ({ x: (r.utc - origin) / 86400000, y: r.y }));
    const n = pts.length;
    const meanX = pts.reduce((s, p) => s + p.x, 0) / n;
    const meanY = pts.reduce((s, p) => s + p.y, 0) / n;
    let num = 0;
    let den = 0;
    pts.forEach((p) => {
      num += (p.x - meanX) * (p.y - meanY);
      den += (p.x - meanX) ** 2;
    });
    if (den === 0) return null;
    return num / den;
  }

  function renderCharts(data) {
    // Daily tonnage = last 90 calendar days, one bar per day (0 if no session).
    // 7d rolling = trailing weekly tonnage (day + previous 6; rest days stay 0).
    const vol = data.volume_by_day || [];
    const volLabels = vol.map((v) => v.date);
    const volVals = vol.map((v) => v.volume);
    const volTrend = linearTrend(volVals);
    const volRoll7 = rollingAverage(volVals, 7);
    const vSlope = trendSlopePerIndex(volVals);
    const lastVolRoll =
      [...volRoll7].reverse().find((v) => v != null && !Number.isNaN(v)) ?? null;
    destroyChart(volumeChart);
    volumeChart = new Chart($("chart-volume"), {
      data: {
        labels: volLabels,
        datasets: [
          {
            type: "bar",
            label: "Daily tonnage (lb)",
            data: volVals,
            backgroundColor: "rgba(61,156,240,0.55)",
            borderRadius: 4,
            order: 3,
          },
          {
            type: "line",
            label: "7d rolling avg",
            data: volRoll7,
            borderColor: "#f07178",
            backgroundColor: "#f07178",
            borderWidth: 2,
            pointRadius: 0,
            tension: 0.25,
            spanGaps: true,
            order: 1,
          },
          {
            type: "line",
            label: "Trend",
            data: volTrend,
            borderColor: "#f0b429",
            borderDash: [6, 4],
            borderWidth: 2.5,
            pointRadius: 0,
            tension: 0,
            order: 2,
          },
        ],
      },
      options: {
        ...chartDefaults(),
        scales: {
          ...chartDefaults().scales,
          x: {
            ...chartDefaults().scales.x,
            ticks: {
              ...chartDefaults().scales.x.ticks,
              maxTicksLimit: 12,
              maxRotation: 0,
            },
          },
        },
      },
    });
    if ($("volume-trend-note")) {
      const trained = volVals.filter((v) => v > 0).length;
      const total = volVals.reduce((s, v) => s + (Number(v) || 0), 0);
      const rollTxt =
        lastVolRoll == null
          ? ""
          : ` · 7d avg ${fmtNum(lastVolRoll)} lb`;
      if (vSlope == null || trained < 2) {
        $("volume-trend-note").textContent =
          `Last ${vol.length} days · ${trained} training days · total ${fmtNum(total)} lb${rollTxt}`;
      } else {
        const dir = vSlope > 0 ? "up" : vSlope < 0 ? "down" : "flat";
        $("volume-trend-note").textContent =
          `Last ${vol.length} days · ${trained} training days · total ${fmtNum(total)} lb${rollTxt} · ` +
          `trend ${dir} (~${vSlope >= 0 ? "+" : ""}${Math.round(vSlope * 7).toLocaleString()} lb/week)`;
      }
    }

    const pinned = (data.main_lifts || []).filter((name) => name);
    const ranked = data.top_exercises || [];
    const pinnedSet = new Set(pinned);
    const orderedPinned = pinned.filter(
      (name) =>
        ranked.includes(name) ||
        (data.strength_trends &&
          Object.prototype.hasOwnProperty.call(data.strength_trends, name))
    );
    const others = ranked.filter((name) => !pinnedSet.has(name));
    const exercises =
      orderedPinned.length || others.length ? [...orderedPinned, ...others] : ranked;
    if (!selectedExercise || !exercises.includes(selectedExercise)) {
      selectedExercise =
        (orderedPinned[0] && exercises.includes(orderedPinned[0])
          ? orderedPinned[0]
          : exercises[0]) || null;
    }
    // Compact picker (select + prev/next) keeps strength card height near volume chart
    const sel = $("exercise-select");
    const addLiftOption = (parent, name) => {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      if (name === selectedExercise) opt.selected = true;
      parent.appendChild(opt);
    };
    if (sel) {
      sel.innerHTML = "";
      if (orderedPinned.length) {
        const mainGroup = document.createElement("optgroup");
        mainGroup.label = "Main lifts";
        orderedPinned.forEach((name) => addLiftOption(mainGroup, name));
        sel.appendChild(mainGroup);
      }
      if (others.length) {
        const otherGroup = document.createElement("optgroup");
        otherGroup.label = "Other";
        others.forEach((name) => addLiftOption(otherGroup, name));
        sel.appendChild(otherGroup);
      }
      if (!orderedPinned.length && !others.length) {
        exercises.forEach((name) => addLiftOption(sel, name));
      }
      if (!sel.dataset.bound) {
        sel.dataset.bound = "1";
        sel.addEventListener("change", () => {
          selectedExercise = sel.value || null;
          if (state) renderStrength(state);
        });
      }
    }
    const stepExercise = (dir) => {
      if (!exercises.length) return;
      let i = exercises.indexOf(selectedExercise);
      if (i < 0) i = 0;
      i = (i + dir + exercises.length) % exercises.length;
      selectedExercise = exercises[i];
      if (sel) sel.value = selectedExercise;
      if (state) renderStrength(state);
    };
    const prev = $("exercise-prev");
    const next = $("exercise-next");
    if (prev && !prev.dataset.bound) {
      prev.dataset.bound = "1";
      prev.addEventListener("click", () => stepExercise(-1));
    }
    if (next && !next.dataset.bound) {
      next.dataset.bound = "1";
      next.addEventListener("click", () => stepExercise(1));
    }
    // Legacy tabs container kept hidden for any residual CSS
    const tabs = $("exercise-tabs");
    if (tabs) tabs.innerHTML = "";
    if ($("strength-trend-note") && !exercises.length) {
      $("strength-trend-note").textContent = "No exercises with strength history yet.";
    }
    renderStrength(data);

    const weightSorted = [...((data.health && data.health.weight) || [])].sort((a, b) =>
      String(a.date).localeCompare(String(b.date))
    );
    // "Body Weight · 90d" — drop older weigh-ins before the chart and the footer.
    // Under 2 points in the window: no trend (do not fit the unclipped history).
    const weightWindow = clipToRecentCalendarDays(weightSorted, 90);
    const weights = downsamplePoints(weightWindow, 45);
    const weightVals = weights.map((w) => w.weight_lbs);
    const wSlope = trendSlopePerDay(
      weights.map((w) => ({ date: w && w.date, value: w && w.weight_lbs }))
    );
    const weightTrend =
      wSlope == null ? weightVals.map(() => null) : linearTrend(weightVals);
    // Current body-weight goal from More → Daily targets (optional guide line)
    const weightGoalRaw =
      (data.nutrition_store &&
        data.nutrition_store.targets &&
        data.nutrition_store.targets.weight_goal_lbs) ??
      null;
    const weightGoal =
      weightGoalRaw != null &&
      Number.isFinite(Number(weightGoalRaw)) &&
      Number(weightGoalRaw) > 0
        ? Number(weightGoalRaw)
        : null;
    const bfApi = typeof FitDashBodyFat !== "undefined" ? FitDashBodyFat : null;
    const bodyFatSorted = [...((data.health && data.health.body_fat) || [])].sort((a, b) =>
      String(a.date).localeCompare(String(b.date))
    );
    // Display only (2026-11-25): the body-fat line on this chart is a trailing
    // 14-calendar-day mean, [D-13, D]. Sparse days are averaged as they come;
    // a window with no reading is a gap (null), never 0 or interpolated.
    // FitDashBodyFat.WINDOW_DAYS (7) and the phase / auto-flip math are not
    // touched. Weight on this chart is unchanged (raw weigh-ins + linear trend).
    const BF_CHART_AVG_DAYS = 14;
    // Raw points stay inside the 90-day chart. The mean also sees the 13 civil
    // days before that so a window ending on the first visible day is [D-13, D].
    const bodyFatWindow = clipToRecentCalendarDays(bodyFatSorted, 90);
    const avgLead = BF_CHART_AVG_DAYS - 1;
    const bodyFatForAvg = clipToRecentCalendarDays(bodyFatSorted, 90 + avgLead);
    const weightLabels = weights.map((w) => String(w && w.date).slice(0, 10));
    const axis = bfApi ? bfApi.axisDates(weightLabels, bodyFatWindow) : weightLabels.slice();
    const axisMatchesWeights =
      axis.length === weightLabels.length && axis.every((day, i) => day === weightLabels[i]);
    // Civil dates, so each raw point (x = YYYY-MM-DD) lands on a category.
    // Two readings on the same day share that category and both stay visible.
    const chartLabels = axis;
    const valueOnAxis = (days, values) =>
      axis.map((day) => {
        for (let i = days.length - 1; i >= 0; i--) {
          if (days[i] === day) return values[i];
        }
        return null;
      });
    const chartWeightVals = axisMatchesWeights ? weightVals : valueOnAxis(weightLabels, weightVals);
    const chartWeightTrend = axisMatchesWeights
      ? weightTrend
      : valueOnAxis(weightLabels, weightTrend);
    const weightGoalLine =
      weightGoal != null && weights.length ? chartLabels.map(() => weightGoal) : null;
    const rawPoints = bfApi ? bfApi.measurements(bodyFatWindow) : [];
    const bfAvg = bfApi
      ? bfApi.trailingAverage(bodyFatForAvg, chartLabels, BF_CHART_AVG_DAYS)
      : chartLabels.map(() => null);
    const latestBf = bfApi ? bfApi.latest(bodyFatWindow) : null;
    const avgAtLatest =
      bfApi && latestBf ? bfApi.trailingAverage(bodyFatForAvg, [latestBf.date], BF_CHART_AVG_DAYS)[0]
        : null;
    const hasRaw = rawPoints.length > 0;
    const hasAvg = bfAvg.some((v) => v != null && Number.isFinite(Number(v)));
    const hasBf = hasRaw || hasAvg;
    const weightDatasets = [
      {
        label: "Weight (lb)",
        data: chartWeightVals,
        borderColor: "#5ce1a8",
        backgroundColor: "rgba(92,225,168,0.12)",
        tension: 0.25,
        fill: true,
        pointRadius: 2,
        order: 2,
        ...(axisMatchesWeights ? {} : { spanGaps: true }),
      },
      {
        label: "Trend",
        data: chartWeightTrend,
        borderColor: "#3d9cf0",
        borderDash: [6, 4],
        borderWidth: 2,
        pointRadius: 0,
        fill: false,
        tension: 0,
        order: 1,
        ...(axisMatchesWeights ? {} : { spanGaps: true }),
      },
    ];
    if (weightGoalLine) {
      weightDatasets.push({
        label: `Goal (${weightGoal.toFixed(1)} lb)`,
        data: weightGoalLine,
        borderColor: "rgba(192, 132, 252, 0.95)",
        borderDash: [2, 3],
        borderWidth: 2.5,
        pointRadius: 0,
        fill: false,
        tension: 0,
        order: 0,
        spanGaps: true,
      });
    }
    if (hasBf) {
      // Solid line is the 14-calendar-day mean. Dots are the logged readings
      // and are not connected, so a gap is not a filled-in measurement.
      weightDatasets.push({
        label: "Body fat 14-day avg",
        data: bfAvg,
        yAxisID: "y1",
        borderColor: "#ffe08a",
        backgroundColor: "transparent",
        borderWidth: 3,
        pointRadius: 0,
        pointHoverRadius: 3,
        tension: 0.15,
        fill: false,
        spanGaps: false,
        order: -1,
      });
      weightDatasets.push({
        label: "Body fat (%)",
        data: rawPoints.map((p) => ({ x: p.date, y: p.percentage })),
        yAxisID: "y1",
        borderColor: "rgba(240,180,41,0.28)",
        backgroundColor: "rgba(240,180,41,0.28)",
        pointBackgroundColor: "rgba(240,180,41,0.28)",
        pointBorderColor: "rgba(240,180,41,0)",
        pointBorderWidth: 0,
        pointRadius: 3,
        pointHoverRadius: 6,
        showLine: false,
        fill: false,
        order: 3,
      });
    }
    // Include goal in Y domain so a far target still draws inside the plot
    const weightOpts = chartDefaults();
    const finiteW = weightVals.filter((v) => v != null && Number.isFinite(Number(v))).map(Number);
    if (weightGoal != null) finiteW.push(weightGoal);
    if (finiteW.length) {
      const lo = Math.min(...finiteW);
      const hi = Math.max(...finiteW);
      const pad = Math.max(1.5, (hi - lo) * 0.12 || 2);
      weightOpts.scales = {
        ...weightOpts.scales,
        y: {
          ...weightOpts.scales.y,
          suggestedMin: lo - pad,
          suggestedMax: hi + pad,
        },
      };
    }
    if (hasBf) {
      const finiteBf = rawPoints
        .map((p) => p.percentage)
        .concat(bfAvg)
        .filter((v) => v != null && Number.isFinite(Number(v)))
        .map(Number);
      const loB = Math.min(...finiteBf);
      const hiB = Math.max(...finiteBf);
      const padB = Math.max(0.4, (hiB - loB) * 0.2 || 1);
      weightOpts.scales = {
        ...weightOpts.scales,
        y1: {
          position: "right",
          grid: { drawOnChartArea: false },
          ticks: { color: "#8b9bb4" },
          title: {
            display: true,
            text: "Body fat (%)",
            color: "#8b9bb4",
            font: { size: 11 },
          },
          suggestedMin: Math.max(0, loB - padB),
          suggestedMax: Math.min(100, hiB + padB),
        },
      };
    }
    weightOpts.plugins = {
      ...weightOpts.plugins,
      legend: {
        ...(weightOpts.plugins && weightOpts.plugins.legend),
        labels: {
          ...((weightOpts.plugins && weightOpts.plugins.legend && weightOpts.plugins.legend.labels) || {}),
          // Pin the legend to today's order (Goal, Body fat (%), Trend, Body fat 14-day avg, Weight (lb)).
          sort(a, b, data) {
            const rank = { "Body fat 14-day avg": 3, "Weight (lb)": 4 };
            const r = (i) => {
              const l = data.datasets[i].label || "";
              if (l.indexOf("Goal") === 0) return 0;
              if (l === "Body fat (%)") return 1;
              if (l === "Trend") return 2;
              return rank[l] ?? 5;
            };
            return r(a.datasetIndex) - r(b.datasetIndex) || a.datasetIndex - b.datasetIndex;
          },
          // Keep the Body fat (%) swatch solid gold even though the dots are translucent.
          generateLabels(chart) {
            return Chart.defaults.plugins.legend.labels.generateLabels(chart).map((it) => {
              if ((chart.data.datasets[it.datasetIndex] || {}).label === "Body fat (%)") {
                it.fillStyle = "#f0b429";
                it.strokeStyle = "#f0b429";
              }
              return it;
            });
          },
        },
      },
      tooltip: {
        callbacks: {
          label(ctx) {
            const label = (ctx.dataset && ctx.dataset.label) || "";
            const y = ctx.parsed && ctx.parsed.y;
            if (label.indexOf("Body fat") === 0 && y != null && Number.isFinite(Number(y))) {
              return `${label}: ${(Math.round(Number(y) * 100) / 100).toFixed(2)}%`;
            }
            const value = ctx.formattedValue;
            return label ? `${label}: ${value}` : `${value}`;
          },
        },
      },
    };
    destroyChart(weightChart);
    weightChart = new Chart($("chart-weight"), {
      type: "line",
      data: {
        labels: chartLabels,
        datasets: weightDatasets,
      },
      options: weightOpts,
    });
    if ($("weight-trend-note")) {
      const bits = [];
      if (wSlope == null || weights.length < 2) {
        bits.push("Need more weigh-ins for a trend.");
      } else {
        const perWeek = wSlope * 7;
        const dir = perWeek > 0.05 ? "up" : perWeek < -0.05 ? "down" : "flat";
        bits.push(
          `90d series · linear trend ${dir} (~${perWeek >= 0 ? "+" : ""}${perWeek.toFixed(2)} lb/week) · ${weights.length} points`
        );
      }
      if (weightGoal != null) {
        const lastW =
          [...weightVals].reverse().find((v) => v != null && Number.isFinite(v)) ??
          null;
        if (lastW != null) {
          bits.push(
            `goal ${weightGoal.toFixed(1)} lb · ${weightGoalGapLabel(lastW, weightGoal)}`
          );
        } else {
          bits.push(`goal ${weightGoal.toFixed(1)} lb`);
        }
      } else {
        bits.push("no goal line yet — set Weight goal (lb) under More → Daily targets, then Save");
      }
      if (latestBf && Number.isFinite(Number(latestBf.percentage))) {
        bits.push(
          `body fat ${Number(latestBf.percentage).toFixed(1)}% (${latestBf.date})`
        );
        if (avgAtLatest != null && Number.isFinite(Number(avgAtLatest))) {
          bits.push(`body fat 14-day avg ${Number(avgAtLatest).toFixed(1)}%`);
        }
      } else {
        bits.push("no body-fat readings in this window");
      }
      $("weight-trend-note").textContent = bits.join(" · ");
    }

    // Prefer server-expanded calendar series (unlogged nights = 0h).
    // Chart span: last 90 calendar days (zeros for unlogged nights) — same window as volume/weight/hydration.
    const sleepRaw = [...((data.health && data.health.sleep) || [])].sort((a, b) =>
      String(a.date).localeCompare(String(b.date))
    );
    const sleepFilled = fillSleepCalendarDays(sleepRaw, 90);
    const sleep = downsamplePoints(sleepFilled, 90);
    const pendingNight = pendingOvernightDate(data);
    const sleepVals = sleep.map((s) =>
      sleepTrendValue(s.sleep_hours, s.date, pendingNight)
    );
    const sleepTrend = linearTrend(sleepVals);
    const sleepRoll7 = rollingAverage(sleepVals, 7);
    const sleepTarget = sleepVals.map(() => 8);
    const sSlope = trendSlopePerIndex(sleepVals);
    const lastRoll =
      [...sleepRoll7].reverse().find((v) => v != null && !Number.isNaN(v)) ?? null;
    const zeroNights = countZeroSleepNights(sleepVals);
    destroyChart(sleepChart);
    sleepChart = new Chart($("chart-sleep"), {
      type: "bar",
      data: {
        labels: sleep.map((s) => s.date),
        datasets: [
          {
            type: "bar",
            label: "Sleep (h)",
            data: sleepVals,
            backgroundColor: sleepVals.map((v) =>
              v == null
                ? "rgba(0,0,0,0)"
                : v <= 0
                  ? "rgba(240,113,120,0.55)"
                  : "rgba(240,180,41,0.45)"
            ),
            borderRadius: 4,
            order: 3,
          },
          {
            type: "line",
            label: "7d rolling avg",
            data: sleepRoll7,
            borderColor: "#3d9cf0",
            borderWidth: 2.5,
            pointRadius: 0,
            tension: 0.25,
            spanGaps: true,
            order: 1,
          },
          {
            type: "line",
            label: "Trend",
            data: sleepTrend,
            borderColor: "#f07178",
            borderDash: [6, 4],
            borderWidth: 2,
            pointRadius: 0,
            tension: 0,
            order: 2,
          },
          {
            type: "line",
            label: "8h goal",
            data: sleepTarget,
            borderColor: "rgba(92,225,168,0.85)",
            borderDash: [2, 4],
            borderWidth: 1.5,
            pointRadius: 0,
            tension: 0,
            order: 0,
          },
        ],
      },
      options: {
        ...chartDefaults(),
        scales: {
          ...chartDefaults().scales,
          x: {
            ...chartDefaults().scales.x,
            ticks: {
              ...chartDefaults().scales.x.ticks,
              maxTicksLimit: 12,
              maxRotation: 0,
            },
          },
          y: {
            ...chartDefaults().scales.y,
            suggestedMin: 0,
            suggestedMax: 10,
          },
        },
      },
    });
    if ($("sleep-trend-note")) {
      if (lastRoll == null) {
        $("sleep-trend-note").textContent = "Need sleep nights for rolling average.";
      } else {
        const vsGoal = lastRoll >= 8 ? "at/above 8h goal" : "below 8h goal";
        const slopeTxt =
          sSlope == null
            ? ""
            : ` · trend ${sSlope >= 0 ? "+" : ""}${(sSlope * 7).toFixed(2)} h/week`;
        const zeroTxt =
          zeroNights > 0
            ? ` · ${zeroNights} night(s) with no log counted as 0h`
            : "";
        $("sleep-trend-note").textContent = `Latest 7d avg: ${lastRoll.toFixed(2)} h (${vsGoal})${slopeTxt}${zeroTxt} · ${sleep.length} calendar days`;
      }
    }

    const rhrRaw = [...((data.health && data.health.resting_heart_rate) || [])].sort(
      (a, b) => String(a.date).localeCompare(String(b.date))
    );
    const rhrFilled = fillRhrCalendarDays(rhrRaw, 90);
    const rhr = downsamplePoints(rhrFilled, 90);
    const rhrVals = rhr.map((r) =>
      r && r.bpm != null && Number(r.bpm) > 0 ? Number(r.bpm) : null
    );
    const rhrMedian14 = rollingMedian(rhrVals, 14);
    const rhrPresent = rhrVals.filter((v) => v != null).length;
    // Dense civil-day series (nulls keep their day). Index slope is bpm/day.
    // Hide the dataset when the helper returns null (< 2 finite days, or zero variance in x).
    const rSlope = trendSlopePerIndex(rhrVals);
    const rhrTrend = rSlope == null ? null : linearTrend(rhrVals);
    const recIn = (data.recovery && data.recovery.inputs) || {};
    const baselineRaw = recIn.rhr_baseline_bpm;
    const baselineLine =
      !recIn.rhr_skipped &&
      baselineRaw != null &&
      Number.isFinite(Number(baselineRaw))
        ? rhrVals.map(() => Number(baselineRaw))
        : null;
    const rhrDatasets = [
      {
        label: "RHR (bpm)",
        data: rhrVals,
        borderColor: "#f07178",
        backgroundColor: "rgba(240,113,120,0.12)",
        tension: 0.25,
        fill: false,
        pointRadius: 2,
        spanGaps: true,
        order: 2,
      },
      {
        label: "14d median",
        data: rhrMedian14,
        borderColor: "#3d9cf0",
        borderDash: [6, 4],
        borderWidth: 2,
        pointRadius: 0,
        tension: 0,
        spanGaps: true,
        fill: false,
        order: 1,
      },
    ];
    if (rhrTrend) {
      rhrDatasets.push({
        label: "Trend",
        data: rhrTrend,
        borderColor: "#c084fc",
        borderDash: [10, 4],
        borderWidth: 2,
        pointRadius: 0,
        tension: 0,
        fill: false,
        order: 3,
      });
    }
    if (baselineLine) {
      rhrDatasets.push({
        label: "Baseline",
        data: baselineLine,
        borderColor: "#5ce1a8",
        borderDash: [2, 4],
        borderWidth: 1.5,
        pointRadius: 0,
        tension: 0,
        fill: false,
        order: 4,
      });
    }
    destroyChart(rhrChart);
    if ($("chart-rhr")) {
      rhrChart = new Chart($("chart-rhr"), {
        type: "line",
        data: {
          labels: rhr.map((r) => r.date),
          datasets: rhrDatasets,
        },
        options: {
          ...chartDefaults(),
          scales: {
            ...chartDefaults().scales,
            y: {
              ...chartDefaults().scales.y,
              suggestedMin: 45,
              suggestedMax: 80,
            },
          },
        },
      });
    }
    if ($("rhr-trend-note")) {
      if (!rhrPresent) {
        $("rhr-trend-note").textContent =
          "No resting heart rate yet — skipped.";
      } else {
        const todayBpm = recIn.rhr_today_bpm;
        const baseline = recIn.rhr_baseline_bpm;
        const delta = recIn.rhr_delta_bpm;
        const window = recIn.rhr_baseline_days;
        const slopeTxt =
          rSlope == null
            ? ""
            : ` · trend ${rSlope >= 0 ? "+" : ""}${(rSlope * 7).toFixed(2)} bpm/week`;
        if (!recIn.rhr_skipped && todayBpm != null && baseline != null) {
          const sign = Number(delta) >= 0 ? "+" : "";
          const flag = recIn.rhr_under_recovered ? " · under-recovered" : "";
          $("rhr-trend-note").textContent =
            `Today ${Number(todayBpm).toFixed(0)} bpm vs ${window || 14}d median ${Number(baseline).toFixed(0)} (${sign}${Number(delta).toFixed(0)})${flag}${slopeTxt} · ${rhrPresent} days`;
        } else {
          const last = [...rhrVals].reverse().find((v) => v != null);
          $("rhr-trend-note").textContent =
            `Latest ${last != null ? last.toFixed(0) : "—"} bpm${slopeTxt} · ${rhrPresent} days (baseline needs more days)`;
        }
      }
    }

    const nutrition = downsamplePoints(
      [...((data.health && data.health.nutrition) || [])].sort((a, b) =>
        String(a.date).localeCompare(String(b.date))
      ),
      45
    );
    const burned = downsamplePoints(
      [...((data.health && data.health.calories_burned) || [])].sort((a, b) =>
        String(a.date).localeCompare(String(b.date))
      ),
      45
    );
    // Calendar-complete hydration: unlogged days = 0 ml (same idea as sleep).
    const hydrationRaw = [
      ...((data.health && data.health.hydration) || []),
    ].sort((a, b) => String(a.date).localeCompare(String(b.date)));
    const hydrationFilled = fillHydrationCalendarDays(hydrationRaw, 90);
    const hydration = downsamplePoints(hydrationFilled, 90);
    // Intake vs burned: 90d rolling window. Server sends civil calendar
    // days (midnight–midnight), including sleep in that date's burn.
    // Macro split reuses its own 90d axis below.
    const calSpanDays = CAL_IN_OUT_SPAN_DAYS;
    const calEnd = new Date();
    calEnd.setHours(0, 0, 0, 0);
    const calLabels = [];
    for (let i = calSpanDays - 1; i >= 0; i--) {
      const d = new Date(calEnd);
      d.setDate(d.getDate() - i);
      const z = (n) => String(n).padStart(2, "0");
      calLabels.push(
        `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}`
      );
    }
    // Full series mapped onto the intake/burned civil axis.
    const nutritionAll = [...((data.health && data.health.nutrition) || [])].sort(
      (a, b) => String(a.date).localeCompare(String(b.date))
    );
    const burnedAll = [
      ...((data.health && data.health.calories_burned) || []),
    ].sort((a, b) => String(a.date).localeCompare(String(b.date)));
    // Primary lines are trailing 7-day means. Maps keep days before the
    // visible axis so the first six points can use them. A missing log
    // is absent from the map, not stored as 0.
    const calRoll = globalThis.FitDashCalorieRollingAvg;
    const intakeByDate = calRoll.kcalByDate(nutritionAll);
    const burnedByDate = calRoll.kcalByDate(burnedAll);
    const intakeSeries = calRoll.valuesOnLabels(intakeByDate, calLabels);
    const burnedSeries = calRoll.valuesOnLabels(burnedByDate, calLabels);
    const avgInSeries = calRoll.trailingMeans(intakeByDate, calLabels);
    const avgOutSeries = calRoll.trailingMeans(burnedByDate, calLabels);
    destroyChart(caloriesChart);
    if ($("chart-calories")) {
      // Shade band between the 7-day means: green surplus, red deficit.
      const surplusDeficitFill = {
        id: "surplusDeficitFill",
        beforeDatasetsDraw(chart) {
          const { ctx, chartArea, scales } = chart;
          if (!chartArea) return;
          const idxIn = chart.data.datasets.findIndex((d) => d.label === "7-day avg in");
          const idxOut = chart.data.datasets.findIndex((d) => d.label === "7-day avg out");
          if (idxIn < 0 || idxOut < 0) return;
          const metaIn = chart.getDatasetMeta(idxIn);
          const metaBurn = chart.getDatasetMeta(idxOut);
          if (!metaIn?.data?.length || !metaBurn?.data?.length) return;

          const yScale = scales.y;
          const pts = [];
          for (let i = 0; i < metaIn.data.length; i++) {
            const pin = metaIn.data[i];
            const pburn = metaBurn.data[i];
            const vin = avgInSeries[i];
            const vburn = avgOutSeries[i];
            if (
              vin == null ||
              vburn == null ||
              !pin ||
              !pburn ||
              pin.skip ||
              pburn.skip
            ) {
              pts.push(null);
              continue;
            }
            pts.push({
              x: pin.x,
              yIn: yScale.getPixelForValue(vin),
              yBurn: yScale.getPixelForValue(vburn),
              surplus: vin > vburn,
              equal: vin === vburn,
            });
          }

          const fillSeg = (a, b, surplus) => {
            ctx.save();
            ctx.beginPath();
            ctx.moveTo(a.x, a.yIn);
            ctx.lineTo(b.x, b.yIn);
            ctx.lineTo(b.x, b.yBurn);
            ctx.lineTo(a.x, a.yBurn);
            ctx.closePath();
            ctx.fillStyle = surplus
              ? "rgba(92, 225, 168, 0.28)"
              : "rgba(240, 113, 120, 0.28)";
            ctx.fill();
            ctx.restore();
          };

          for (let i = 0; i < pts.length - 1; i++) {
            const a = pts[i];
            const b = pts[i + 1];
            if (!a || !b || a.equal && b.equal) continue;

            // Both sides same regime → simple quad
            if (a.surplus === b.surplus && !a.equal && !b.equal) {
              fillSeg(a, b, a.surplus);
              continue;
            }

            // Crossing: split at interpolated intersection in pixel space
            const dA = a.yIn - a.yBurn;
            const dB = b.yIn - b.yBurn;
            if (dA === 0 && dB === 0) continue;
            if (dA * dB > 0 && !a.equal && !b.equal) {
              fillSeg(a, b, a.surplus);
              continue;
            }
            const tc = dA === dB ? 0.5 : dA / (dA - dB);
            const t = Math.min(1, Math.max(0, tc));
            const yCross =
              a.yIn + (b.yIn - a.yIn) * t; // equal at true zero-crossing approx
            const cross = {
              x: a.x + (b.x - a.x) * t,
              yIn: yCross,
              yBurn: yCross,
            };
            if (!a.equal) fillSeg(a, cross, a.surplus);
            if (!b.equal) fillSeg(cross, b, b.surplus);
          }
        },
      };

      const dailyPointRadius = window.matchMedia("(max-width: 720px)").matches
        ? 3
        : 2;
      caloriesChart = new Chart($("chart-calories"), {
        type: "line",
        data: {
          labels: calLabels,
          datasets: [
            {
              label: "7-day avg in",
              data: avgInSeries,
              borderColor: "#5ce1a8",
              backgroundColor: "#5ce1a8",
              borderWidth: 2.5,
              tension: 0.25,
              spanGaps: false,
              pointRadius: 0,
              pointHitRadius: 8,
              order: 1,
            },
            {
              label: "7-day avg out",
              data: avgOutSeries,
              borderColor: "#f07178",
              backgroundColor: "#f07178",
              borderWidth: 2.5,
              tension: 0.25,
              spanGaps: false,
              pointRadius: 0,
              pointHitRadius: 8,
              order: 1,
            },
            {
              label: "daily in",
              data: intakeSeries,
              borderColor: "rgba(92, 225, 168, 0.4)",
              backgroundColor: "rgba(92, 225, 168, 0.4)",
              borderWidth: 1,
              tension: 0.15,
              spanGaps: false,
              pointRadius: dailyPointRadius,
              pointHoverRadius: dailyPointRadius + 2,
              pointStyle: "circle",
              order: 3,
            },
            {
              label: "daily out",
              data: burnedSeries,
              borderColor: "rgba(240, 113, 120, 0.4)",
              backgroundColor: "rgba(240, 113, 120, 0.4)",
              borderWidth: 1,
              tension: 0.15,
              spanGaps: false,
              pointRadius: dailyPointRadius,
              pointHoverRadius: dailyPointRadius + 2,
              pointStyle: "triangle",
              order: 3,
            },
          ],
        },
        options: {
          ...chartDefaults(),
          interaction: { mode: "index", intersect: false },
          plugins: {
            ...chartDefaults().plugins,
            tooltip: {
              mode: "index",
              intersect: false,
              callbacks: {
                label() {
                  return null;
                },
                footer(items) {
                  const i = items && items.length ? items[0].dataIndex : -1;
                  if (i < 0) return [];
                  return calRoll.tooltipLines({
                    avgIn: avgInSeries[i],
                    avgOut: avgOutSeries[i],
                    rawIn: intakeSeries[i],
                    rawOut: burnedSeries[i],
                  });
                },
              },
            },
            legend: {
              labels: {
                color: "#8b9bb4",
                generateLabels(chart) {
                  const defaults = Chart.defaults.plugins.legend.labels.generateLabels(chart);
                  return defaults.concat([
                    {
                      text: "Surplus (7-day avg in > out)",
                      fillStyle: "rgba(92, 225, 168, 0.45)",
                      strokeStyle: "rgba(92, 225, 168, 0.8)",
                      lineWidth: 0,
                      hidden: false,
                      datasetIndex: -1,
                    },
                    {
                      text: "Deficit (7-day avg in < out)",
                      fillStyle: "rgba(240, 113, 120, 0.45)",
                      strokeStyle: "rgba(240, 113, 120, 0.8)",
                      lineWidth: 0,
                      hidden: false,
                      datasetIndex: -1,
                    },
                  ]);
                },
              },
            },
          },
        },
        plugins: [surplusDeficitFill],
      });
    }

    destroyChart(macrosChart);
    if ($("chart-macros")) {
      // 90d civil axis (aligned with body weight; independent of intake/burned span).
      // Map logged nutrition onto each day. A day abstains (null split) when any
      // macro is missing or non-numeric, or when macro kcal is 0.
      const macroSpanDays = 90;
      const macroEnd = new Date();
      macroEnd.setHours(0, 0, 0, 0);
      const macroLabels = [];
      for (let i = macroSpanDays - 1; i >= 0; i--) {
        const d = new Date(macroEnd);
        d.setDate(d.getDate() - i);
        const z = (n) => String(n).padStart(2, "0");
        macroLabels.push(
          `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}`
        );
      }
      const macroByDate = Object.fromEntries(
        nutritionAll
          .filter(
            (n) =>
              n &&
              (n.protein_g != null || n.carbs_g != null || n.fat_g != null)
          )
          .map((n) => [String(n.date).slice(0, 10), n])
      );
      const macroDays = macroLabels.map((d) => {
        const n = macroByDate[d];
        if (!n) {
          return {
            date: d,
            protein_g: null,
            carbs_g: null,
            fat_g: null,
          };
        }
        return {
          date: d,
          protein_g: n.protein_g,
          carbs_g: n.carbs_g,
          fat_g: n.fat_g,
        };
      });
      const splits = macroDays.map((n) => {
        // Same function as the today tile, so one rounding order.
        const pct = macroCalPct(n.protein_g, n.carbs_g, n.fat_g);
        const gp = macroGram(n.protein_g);
        const gc = macroGram(n.carbs_g);
        const gf = macroGram(n.fat_g);
        return {
          p: pct.p,
          c: pct.c,
          f: pct.f,
          grams: {
            p: gp == null ? 0 : gp,
            c: gc == null ? 0 : gc,
            f: gf == null ? 0 : gf,
          },
        };
      });
      const pPct = splits.map((s) => s.p);
      const cPct = splits.map((s) => s.c);
      const fPct = splits.map((s) => s.f);
      const rollWin = 7;
      const pRoll = rollingAverage(pPct, rollWin).map((v) =>
        v == null ? null : Math.round(v * 10) / 10
      );
      const cRoll = rollingAverage(cPct, rollWin).map((v) =>
        v == null ? null : Math.round(v * 10) / 10
      );
      const fRoll = rollingAverage(fPct, rollWin).map((v) =>
        v == null ? null : Math.round(v * 10) / 10
      );
      // Health goal: trailing 30 civil days, nulls skipped, shown at 21+ logged days.
      const roll30Win = 30;
      const roll30Min = 21;
      const pRoll30 = macroRollingShare(pPct, roll30Win, roll30Min);
      const cRoll30 = macroRollingShare(cPct, roll30Win, roll30Min);
      const fRoll30 = macroRollingShare(fPct, roll30Win, roll30Min);
      const base = chartDefaults();
      macrosChart = new Chart($("chart-macros"), {
        data: {
          labels: macroDays.map((n) => n.date),
          // This card only: Carbs, Protein, Fat. Draw order stays lines-on-top
          // (order 1) over bars (order 2). Legend and tooltip follow array order.
          datasets: [
            {
              type: "bar",
              label: "Carbs %",
              data: cPct,
              backgroundColor: "rgba(61,156,240,0.45)",
              borderRadius: 2,
              stack: "macros",
              spanGaps: false,
              yAxisID: "y",
              order: 2,
            },
            {
              type: "bar",
              label: "Protein %",
              data: pPct,
              backgroundColor: "rgba(240,180,41,0.45)",
              borderRadius: 2,
              stack: "macros",
              spanGaps: false,
              yAxisID: "y",
              order: 2,
            },
            {
              type: "bar",
              label: "Fat %",
              data: fPct,
              backgroundColor: "rgba(240,113,120,0.4)",
              borderRadius: 2,
              stack: "macros",
              spanGaps: false,
              yAxisID: "y",
              order: 2,
            },
            {
              type: "line",
              label: "Carbs 7d avg",
              data: cRoll,
              borderColor: "#3d9cf0",
              borderWidth: 2.5,
              pointRadius: 0,
              tension: 0.25,
              spanGaps: true,
              yAxisID: "y2",
              order: 1,
            },
            {
              type: "line",
              label: "Protein 7d avg",
              data: pRoll,
              borderColor: "#f0b429",
              borderWidth: 2.5,
              pointRadius: 0,
              tension: 0.25,
              spanGaps: true,
              yAxisID: "y2",
              order: 1,
            },
            {
              type: "line",
              label: "Fat 7d avg",
              data: fRoll,
              borderColor: "#f07178",
              borderWidth: 2.5,
              pointRadius: 0,
              tension: 0.25,
              spanGaps: true,
              yAxisID: "y2",
              order: 1,
            },
          ],
        },
        options: {
          ...base,
          scales: {
            x: {
              ...base.scales.x,
              stacked: true,
            },
            y: {
              ...base.scales.y,
              stacked: true,
              min: 0,
              max: 100,
              ticks: {
                ...base.scales.y.ticks,
                callback: (v) => `${v}%`,
              },
              title: {
                display: true,
                text: "Daily split",
                color: "#8b9bb4",
                font: { size: 11 },
              },
            },
            // Separate axis so rolling lines are not stacked on the bars.
            y2: {
              display: false,
              min: 0,
              max: 100,
              stacked: false,
              grid: { drawOnChartArea: false },
            },
          },
          plugins: {
            ...base.plugins,
            legend: {
              labels: {
                color: "#8b9bb4",
                // Chart.js otherwise sorts the legend by dataset.order, which
                // would put the 7d lines ahead of the daily bars.
                sort(a, b) {
                  return a.datasetIndex - b.datasetIndex;
                },
              },
            },
            tooltip: {
              itemSort(a, b) {
                return a.datasetIndex - b.datasetIndex;
              },
              callbacks: {
                label(ctx) {
                  const i = ctx.dataIndex;
                  const label = ctx.dataset.label || "";
                  const pct = ctx.parsed.y;
                  if (pct == null || Number.isNaN(pct)) return label;
                  if (label.includes("7d avg")) {
                    return `${label}: ${pct}%`;
                  }
                  const key =
                    label === "Carbs %" ? "c" : label === "Protein %" ? "p" : label === "Fat %" ? "f" : null;
                  const s = splits[i];
                  const g = key ? s?.grams?.[key] : null;
                  const name = label.replace(" %", "");
                  return `${name}: ${pct}%${g != null ? ` (${Math.round(g)} g)` : ""}`;
                },
              },
            },
          },
        },
      });
      if ($("macros-note")) {
        const note = $("macros-note");
        // Last civil day on a 90d axis is often empty (today not logged yet) —
        // use the most recent day that actually has a macro split.
        let last = null;
        let lastIdx = -1;
        for (let i = splits.length - 1; i >= 0; i--) {
          if (splits[i] && splits[i].p != null) {
            last = splits[i];
            lastIdx = i;
            break;
          }
        }
        const lastDate =
          lastIdx >= 0 && macroDays[lastIdx]
            ? macroDays[lastIdx].date
            : null;
        const lastRoll = (() => {
          for (let i = pRoll.length - 1; i >= 0; i--) {
            if (pRoll[i] != null && cRoll[i] != null && fRoll[i] != null) {
              return { p: pRoll[i], c: cRoll[i], f: fRoll[i] };
            }
          }
          return null;
        })();
        const roll30Idx = pRoll30.length - 1;
        const roll30 =
          roll30Idx >= 0 &&
          pRoll30[roll30Idx] != null &&
          cRoll30[roll30Idx] != null &&
          fRoll30[roll30Idx] != null
            ? {
                p: pRoll30[roll30Idx],
                c: cRoll30[roll30Idx],
                f: fRoll30[roll30Idx],
              }
            : null;
        const roll30Logged = macroTrailingLoggedCount(pPct, roll30Win);
        // Period averages over the same days shown on the chart
        let sumPg = 0;
        let sumCg = 0;
        let sumFg = 0;
        let nDays = 0;
        splits.forEach((s) => {
          if (!s || s.p == null) return;
          sumPg += Number(s.grams.p) || 0;
          sumCg += Number(s.grams.c) || 0;
          sumFg += Number(s.grams.f) || 0;
          nDays += 1;
        });
        if (!last || last.p == null) {
          note.innerHTML =
            `<p class="chart-summary-empty">Calorie share from carbs / protein / fat (4 / 4 / 9 kcal per gram). Lines = 7-day rolling avg %. The 30-day average is the health goal and needs 21 logged days.</p>`;
        } else {
          const totK = sumPg * 4 + sumCg * 4 + sumFg * 9;
          const periodShare = macroCalPct(sumPg, sumCg, sumFg);
          const pctP = periodShare.p;
          const pctC = periodShare.c;
          const pctF = periodShare.f;
          const avgPg = nDays > 0 ? sumPg / nDays : 0;
          const avgCg = nDays > 0 ? sumCg / nDays : 0;
          const avgFg = nDays > 0 ? sumFg / nDays : 0;
          const firstD = macroDays[0] && macroDays[0].date;
          const lastD =
            macroDays[macroDays.length - 1] &&
            macroDays[macroDays.length - 1].date;
          const rangeTxt =
            firstD && lastD ? `${firstD} → ${lastD}` : `${nDays} days`;
          // Keep chip titles short so P/C/F stay on one row; date goes in subline.
          const latestSub = lastDate ? lastDate : "most recent logged day";
          // Daily targets → gram goals + calorie-share % (same 4/4/9 basis)
          const tgt =
            (data.nutrition_store && data.nutrition_store.targets) || {};
          const tgtG = {
            p: Number(tgt.protein_g) || 0,
            c: Number(tgt.carbs_g) || 0,
            f: Number(tgt.fat_g) || 0,
          };
          const tgtPct = macroCalPct(tgtG.p, tgtG.c, tgtG.f);
          const bandPct = (v, key) =>
            macroTargetBandClass(v, tgtPct[key]);
          note.innerHTML = `
            <div class="chart-summary-row">
              <div class="chart-summary-chip chip-carbs ${bandPct(last.c, "c")}">
                <span class="chip-k">Latest · C</span>
                <span class="chip-v">${last.c}%</span>
                <span class="chip-s">${Math.round(last.grams.c)} g · ${latestSub}</span>
              </div>
              <div class="chart-summary-chip chip-protein ${bandPct(last.p, "p")}">
                <span class="chip-k">Latest · P</span>
                <span class="chip-v">${last.p}%</span>
                <span class="chip-s">${Math.round(last.grams.p)} g · ${latestSub}</span>
              </div>
              <div class="chart-summary-chip chip-fat ${bandPct(last.f, "f")}">
                <span class="chip-k">Latest · F</span>
                <span class="chip-v">${last.f}%</span>
                <span class="chip-s">${Math.round(last.grams.f)} g · ${latestSub}</span>
              </div>
            </div>
            ${
              lastRoll
                ? `<div class="chart-summary-row">
              <div class="chart-summary-chip chip-carbs ${bandPct(lastRoll.c, "c")}">
                <span class="chip-k">7d rolling · C</span>
                <span class="chip-v">${lastRoll.c}%</span>
                <span class="chip-s">of kcal · chart line</span>
              </div>
              <div class="chart-summary-chip chip-protein ${bandPct(lastRoll.p, "p")}">
                <span class="chip-k">7d rolling · P</span>
                <span class="chip-v">${lastRoll.p}%</span>
                <span class="chip-s">of kcal · chart line</span>
              </div>
              <div class="chart-summary-chip chip-fat ${bandPct(lastRoll.f, "f")}">
                <span class="chip-k">7d rolling · F</span>
                <span class="chip-v">${lastRoll.f}%</span>
                <span class="chip-s">of kcal · chart line</span>
              </div>
            </div>`
                : ""
            }
            <div class="chart-summary-row">
              <div class="chart-summary-chip chip-carbs ${roll30 ? bandPct(roll30.c, "c") : ""}">
                <span class="chip-k">30-day average · C</span>
                <span class="chip-v">${roll30 ? roll30.c + "%" : "not enough data"}</span>
                <span class="chip-s">${roll30 ? `health goal · ${roll30Logged} logged days` : `${roll30Logged} of ${roll30Min} logged days`}</span>
              </div>
              <div class="chart-summary-chip chip-protein ${roll30 ? bandPct(roll30.p, "p") : ""}">
                <span class="chip-k">30-day average · P</span>
                <span class="chip-v">${roll30 ? roll30.p + "%" : "not enough data"}</span>
                <span class="chip-s">${roll30 ? `health goal · ${roll30Logged} logged days` : `${roll30Logged} of ${roll30Min} logged days`}</span>
              </div>
              <div class="chart-summary-chip chip-fat ${roll30 ? bandPct(roll30.f, "f") : ""}">
                <span class="chip-k">30-day average · F</span>
                <span class="chip-v">${roll30 ? roll30.f + "%" : "not enough data"}</span>
                <span class="chip-s">${roll30 ? `health goal · ${roll30Logged} logged days` : `${roll30Logged} of ${roll30Min} logged days`}</span>
              </div>
            </div>
            <div class="chart-summary-row">
              <div class="chart-summary-chip chip-carbs ${bandPct(pctC, "c")}">
                <span class="chip-k">Period · C</span>
                <span class="chip-v">${pctC != null ? pctC + "%" : "—"}</span>
                <span class="chip-s">${Math.round(avgCg)} g avg/day · ±5pp of target</span>
              </div>
              <div class="chart-summary-chip chip-protein ${bandPct(pctP, "p")}">
                <span class="chip-k">Period · P</span>
                <span class="chip-v">${pctP != null ? pctP + "%" : "—"}</span>
                <span class="chip-s">${Math.round(avgPg)} g avg/day · ±5pp of target</span>
              </div>
              <div class="chart-summary-chip chip-fat ${bandPct(pctF, "f")}">
                <span class="chip-k">Period · F</span>
                <span class="chip-v">${pctF != null ? pctF + "%" : "—"}</span>
                <span class="chip-s">${Math.round(avgFg)} g avg/day · ±5pp of target</span>
              </div>
            </div>
            <div class="macro-target-bar" title="Daily target calorie share from C×4 / P×4 / F×9">
              <span class="macro-target-bar-label">Targets</span>
              <div class="macro-target-bar-pills">
                <span class="macro-target-pill pill-c">
                  <span class="mtp-k">C</span>
                  <span class="mtp-v">${tgtPct.c != null ? tgtPct.c + "%" : "—"}</span>
                  <span class="mtp-g">${tgtG.c || "—"}g</span>
                </span>
                <span class="macro-target-pill pill-p">
                  <span class="mtp-k">P</span>
                  <span class="mtp-v">${tgtPct.p != null ? tgtPct.p + "%" : "—"}</span>
                  <span class="mtp-g">${tgtG.p || "—"}g</span>
                </span>
                <span class="macro-target-pill pill-f">
                  <span class="mtp-k">F</span>
                  <span class="mtp-v">${tgtPct.f != null ? tgtPct.f + "%" : "—"}</span>
                  <span class="mtp-g">${tgtG.f || "—"}g</span>
                </span>
              </div>
              <span class="macro-target-bar-hint">green / red = within ±5pp</span>
            </div>
            <p class="chart-summary-meta">90d span · ${nDays} days with macros · ${rangeTxt} · % of kcal from C×4 / P×4 / F×9</p>
          `;
        }
      }
    }

    destroyChart(hydrationChart);
    if ($("chart-hydration")) {
      const hydDates = hydration.map((h) => h.date);
      const hydVals = hydration.map((h) => h.water_ml);
      const hydRoll7 = rollingAverage(hydVals, 7);
      const hydTrend = linearTrend(hydVals);
      const hSlope = trendSlopePerIndex(hydVals);
      const lastHydRoll =
        [...hydRoll7].reverse().find((v) => v != null && !Number.isNaN(v)) ?? null;
      // Flat coach-rule target when the payload says so. 35 ml/kg remains
      // the fallback guide. No lifting-day or hot-day tier.
      const weightPts = (data.health && data.health.weight) || [];
      const lbsByDay = weightLbsSeriesForDates(weightPts, hydDates);
      const barsTarget = (data.hydration_bars && data.hydration_bars.target_ml) || null;
      const flatCoachTarget =
        data.hydration_bars &&
        data.hydration_bars.target_source === "override" &&
        Number(barsTarget) > 0;
      const hydTargetDay = flatCoachTarget
        ? hydDates.map(() => Number(barsTarget))
        : lbsByDay.map((lbs) => hydrationTargetMlFromLbs(lbs));
      const hydTargetRoll7 = rollingAverage(hydTargetDay, 7);
      const todayTarget =
        [...hydTargetDay].reverse().find((v) => v != null && !Number.isNaN(v)) ??
        null;
      const todayLbs =
        [...lbsByDay].reverse().find((v) => v != null && !Number.isNaN(v)) ?? null;
      const lastTgtRoll =
        [...hydTargetRoll7]
          .reverse()
          .find((v) => v != null && !Number.isNaN(v)) ?? null;

      // #551: 7d target = house mint (goal). Rolling 7d actual = house coral (measured).
      // Chart.js legend + tooltip swatches follow borderColor/backgroundColor on each dataset.
      const HYD_TREND_TARGET = "#5ce1a8";
      const HYD_TREND_ACTUAL_ROLL = "#f07178";
      const hydDatasets = [
        {
          type: "bar",
          label: "Water (ml)",
          data: hydVals,
          backgroundColor: "rgba(61,156,240,0.45)",
          borderRadius: 6,
          order: 4,
        },
        {
          type: "line",
          label: "7d rolling avg",
          data: hydRoll7,
          borderColor: HYD_TREND_ACTUAL_ROLL,
          backgroundColor: HYD_TREND_ACTUAL_ROLL,
          borderWidth: 2.5,
          pointRadius: 0,
          tension: 0.25,
          spanGaps: true,
          order: 1,
        },
        {
          type: "line",
          label: "Trend",
          data: hydTrend,
          borderColor: "#f0b429",
          borderDash: [6, 4],
          borderWidth: 2,
          pointRadius: 0,
          tension: 0,
          order: 2,
        },
      ];
      if (flatCoachTarget) {
        hydDatasets.push({
          type: "line",
          label: "Day target (coach rule)",
          data: hydTargetDay,
          borderColor: "rgba(192, 132, 252, 0.9)",
          borderDash: [2, 3],
          borderWidth: 1.75,
          pointRadius: 0,
          tension: 0,
          spanGaps: true,
          order: 0,
        });
      } else if (hydTargetDay.some((v) => v != null)) {
        hydDatasets.push({
          type: "line",
          label: "Day target (35 ml/kg)",
          data: hydTargetDay,
          borderColor: "rgba(192, 132, 252, 0.9)",
          borderDash: [2, 3],
          borderWidth: 1.75,
          pointRadius: 0,
          tension: 0,
          spanGaps: true,
          order: 0,
        });
        hydDatasets.push({
          type: "line",
          label: "7d rolling target",
          data: hydTargetRoll7,
          borderColor: HYD_TREND_TARGET,
          backgroundColor: HYD_TREND_TARGET,
          borderWidth: 2,
          pointRadius: 0,
          tension: 0.2,
          spanGaps: true,
          order: 0,
        });
      }

      hydrationChart = new Chart($("chart-hydration"), {
        data: {
          labels: hydDates,
          datasets: hydDatasets,
        },
        options: chartDefaults(),
      });
      if ($("hydration-trend-note")) {
        const zeroDays = hydVals.filter((v) => v <= 0).length;
        if (lastHydRoll == null && todayTarget == null) {
          $("hydration-trend-note").textContent =
            "Need hydration logs (and weight for a dynamic target).";
        } else {
          const bits = [];
          if (flatCoachTarget && todayTarget != null) {
            bits.push(
              `Today target ${Math.round(todayTarget).toLocaleString()} ml (coach rule)`
            );
          } else if (todayTarget != null && todayLbs != null) {
            bits.push(
              `Today target ~${todayTarget.toLocaleString()} ml (35 ml/kg @ ${todayLbs.toFixed(1)} lb)`
            );
          }
          if (lastHydRoll != null) {
            bits.push(`7d intake avg ${Math.round(lastHydRoll).toLocaleString()} ml`);
          }
          if (lastTgtRoll != null) {
            bits.push(`7d target avg ${Math.round(lastTgtRoll).toLocaleString()} ml`);
            if (lastHydRoll != null) {
              const gap = Math.round(lastHydRoll - lastTgtRoll);
              const gapTxt = `${gap > 0 ? "+" : ""}${gap.toLocaleString()}`;
              bits.push(`intake ${gapTxt} ml vs target avg`);
            }
          }
          if (hSlope != null) {
            bits.push(
              `trend ${hSlope >= 0 ? "+" : ""}${Math.round(hSlope * 7)} ml/week`
            );
          }
          if (zeroDays > 0) {
            bits.push(`${zeroDays} day(s) no log = 0 ml`);
          }
          bits.push(`${hydration.length} calendar days`);
          $("hydration-trend-note").textContent = bits.join(" · ");
        }
      }
    }
  }

  function fmtLoad(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return "";
    return Math.abs(n - Math.round(n)) < 1e-9 ? String(Math.round(n)) : String(n);
  }

  function formatRx(weight, reps, sets) {
    const count = (n, one, many) => {
      const v = Number(n);
      if (!Number.isFinite(v)) return n == null || n === "" ? "?" : String(n);
      return `${v} ${v === 1 ? one : many}`;
    };
    const core = `${count(reps, "rep", "reps")} \u00d7 ${count(sets, "set", "sets")}`;
    const w = Number(weight);
    return Number.isFinite(w) && w > 0 ? `${fmtLoad(w)} lb \u00d7 ${core}` : core;
  }

  function parseRxDetail(text) {
    const t = String(text || "");
    const neu = /(?:(\d+(?:\.\d+)?)\s*lb\s*\u00d7\s*)?(\d+)(?:\s*reps?)?\s+\u00d7\s+(\d+)(?:\s*sets?)?/i.exec(t);
    if (neu) return { reps: Number(neu[2]) };
    return null;
  }

  function splitLiftTitle(title) {
    const t = String(title || "").trim();
    const neu = /^(.*?)\s+\u2014\s+(.+)$/.exec(t);
    if (neu && parseRxDetail(neu[2])) {
      return { name: neu[1].trim(), rx: neu[2].trim() };
    }
    const leg = /^(.*?)\s+\(([^)]*)\)\s*$/.exec(t);
    if (leg) return { name: leg[1].trim(), rx: leg[2].trim() };
    return { name: t, rx: "" };
  }

  function splitSessionTitle(title) {
    const t = String(title || "").trim().replace(/\.$/, "");
    const progress = "(\\d+\\s+of\\s+\\d+\\s+lifts?\\s+as\\s+prescribed|\\d+\\s+lifts?\\s+as\\s+prescribed)";
    let m = t.match(new RegExp("^(.+?)\\s+\\u2014\\s+" + progress + "\\s*$", "i"));
    if (m) return { name: m[1].trim(), sub: m[2].trim() };
    m = t.match(new RegExp("^(.+?)\\s+\\(" + progress + "\\)\\s*$", "i"));
    if (m) return { name: m[1].trim(), sub: m[2].trim() };
    return { name: t, sub: "" };
  }

  function firstSetPair(point) {
    const fs = point && point.first_set;
    if (!fs || fs.weight_lbs == null || fs.reps == null) return "";
    if (!Number.isFinite(Number(fs.weight_lbs)) || !Number.isFinite(Number(fs.reps))) return "";
    return `${fmtLoad(fs.weight_lbs)} × ${fmtLoad(fs.reps)}`;
  }

  function renderStrength(data) {
    const series =
      (selectedExercise && data.strength_trends && data.strength_trends[selectedExercise]) ||
      [];
    const loadVals = series.map((p) => {
      const fs = p && p.first_set;
      return fs && fs.weight_lbs != null && Number.isFinite(Number(fs.weight_lbs))
        ? Number(fs.weight_lbs)
        : null;
    });
    const e1rmVals = series.map((p) =>
      p && p.best_e1rm != null && Number.isFinite(Number(p.best_e1rm)) ? Number(p.best_e1rm) : null
    );
    const tonnageVals = series.map((p) =>
      p && p.lift_tonnage != null && Number.isFinite(Number(p.lift_tonnage))
        ? Number(p.lift_tonnage)
        : null
    );
    const e1rmTrend = linearTrend(e1rmVals);
    const loadSlope = trendSlopePerDay(
      series.map((p, i) => ({ date: p && p.date, value: loadVals[i] }))
    );
    const baseOpts = chartDefaults();
    destroyChart(strengthChart);
    strengthChart = new Chart($("chart-strength"), {
      data: {
        labels: series.map((p) => p.date),
        datasets: [
          {
            type: "bar",
            _kind: "tonnage",
            label: "Session tonnage (lb)",
            data: tonnageVals,
            yAxisID: "y1",
            backgroundColor: "rgba(139,155,180,0.28)",
            borderWidth: 0,
            maxBarThickness: 18,
            order: 5,
          },
          {
            type: "line",
            _kind: "first",
            label: `${selectedExercise || "Lift"} first set (lb)`,
            data: loadVals,
            yAxisID: "y",
            borderColor: "#3d9cf0",
            tension: 0.25,
            pointRadius: 3,
            spanGaps: true,
            order: 2,
          },
          {
            type: "line",
            _kind: "e1rm",
            label: "Est. 1RM (Epley)",
            data: e1rmVals,
            yAxisID: "y",
            borderColor: "#f0b429",
            borderDash: [5, 5],
            tension: 0.25,
            pointRadius: 2,
            spanGaps: true,
            order: 3,
          },
          {
            type: "line",
            _kind: "e1trend",
            label: "1RM trend",
            data: e1rmTrend,
            yAxisID: "y",
            borderColor: "#c084fc",
            borderDash: [4, 4],
            borderWidth: 2,
            pointRadius: 0,
            tension: 0,
            spanGaps: true,
            order: 1,
          },
        ],
      },
      options: {
        ...baseOpts,
        interaction: { mode: "index", intersect: false },
        plugins: {
          ...baseOpts.plugins,
          tooltip: {
            callbacks: {
              label(ctx) {
                const point = series[ctx.dataIndex] || {};
                if (ctx.dataset._kind === "first") {
                  const pair = firstSetPair(point);
                  return pair ? `First set ${pair}` : "First set —";
                }
                if (ctx.dataset._kind === "e1rm") {
                  const v = ctx.parsed && ctx.parsed.y;
                  return v == null ? "Est. 1RM —" : `Est. 1RM (Epley) ${fmtLoad(v)} lb`;
                }
                if (ctx.dataset._kind === "e1trend") {
                  const v = ctx.parsed && ctx.parsed.y;
                  return v == null ? "" : `1RM trend ${fmtLoad(v)} lb`;
                }
                if (ctx.dataset._kind === "tonnage") {
                  const v = point.lift_tonnage;
                  return v == null ? "Session tonnage —" : `Session tonnage ${fmtNum(v)} lb`;
                }
                return ctx.dataset.label || "";
              },
            },
          },
        },
        scales: {
          ...baseOpts.scales,
          y: {
            ...baseOpts.scales.y,
            position: "left",
            title: {
              display: true,
              text: "Load (lb)",
              color: "#8b9bb4",
              font: { size: 11 },
            },
          },
          y1: {
            position: "right",
            beginAtZero: true,
            grid: { drawOnChartArea: false },
            ticks: { color: "#8b9bb4" },
            title: {
              display: true,
              text: "Tonnage (lb)",
              color: "#8b9bb4",
              font: { size: 11 },
            },
          },
        },
      },
    });
    if ($("strength-trend-note")) {
      const n = series.length;
      const exercises = (data && data.top_exercises) || [];
      let base = exercises.length
        ? "Main lifts are first. Bars are this lift's session tonnage. Gold is Epley."
        : "No exercises with strength history yet.";
      const lastPair = n ? firstSetPair(series[n - 1]) : "";
      if (selectedExercise && n >= 2 && loadSlope != null) {
        const perWeek = loadSlope * 7;
        const dir = perWeek > 0.05 ? "up" : perWeek < -0.05 ? "down" : "flat";
        const lastTxt = lastPair ? `last ${lastPair} · ` : "";
        base =
          `${selectedExercise}: ${lastTxt}first-set load ${dir} ` +
          `(~${perWeek >= 0 ? "+" : ""}${perWeek.toFixed(2)} lb/week) · ${n} sessions · ` +
          "bars = session tonnage · gold = Epley 1RM";
      } else if (selectedExercise && n === 1) {
        base = `${selectedExercise}: ${lastPair || "one logged set"} · need ≥2 sessions for a trendline`;
      } else if (selectedExercise && n < 1) {
        base = `${selectedExercise}: no logged sets.`;
      }
      $("strength-trend-note").textContent = base;
    }
  }

  function renderHistory(sessions) {
    const list = $("session-list");
    list.innerHTML = "";
    const fmtEx =
      typeof window !== "undefined" &&
      window.FitDashHistorySets &&
      typeof window.FitDashHistorySets.formatExerciseLine === "function"
        ? window.FitDashHistorySets.formatExerciseLine
        : (e) => `${e.name} (${Math.round(e.volume)} lb tonnage)`;
    (sessions || []).slice(0, 40).forEach((s) => {
      const li = document.createElement("li");
      const exercises = (s.exercises || []).filter((e) => !isZeroVolumeStatusLog(e));
      const rows = exercises.map((e) => fmtEx(e));
      const exHtml = rows.length
        ? rows.map((r) => `<div class="ex-row">${r}</div>`).join("")
        : "No parsed sets";
      const day = String(s.date || "").slice(0, 10);
      const st = String(s.session_type || "").toLowerCase();
      li.innerHTML = `
        <div class="title hist-head">
          <span>${st.toUpperCase()}</span>
          <label class="hist-date-label">Date
            <input type="date" class="hist-date" value="${day}" data-from="${day}" data-type="${st}" required />
          </label>
          <button type="button" class="hist-date-save btn-touch">Save date</button>
        </div>
        <div class="meta">Tonnage ${fmtNum(s.volume)} lb · ${exercises.length} exercises</div>
        <div class="ex">${exHtml}</div>
      `;
      list.appendChild(li);
    });
  }

  async function submitHistoryDate(ev) {
    const btn = ev.target && ev.target.closest && ev.target.closest(".hist-date-save");
    if (!btn) return;
    const row = btn.closest("li");
    const input = row && row.querySelector(".hist-date");
    if (!input) return;
    const fromDate = input.getAttribute("data-from") || "";
    const toDate = input.value || "";
    const sessionType = input.getAttribute("data-type") || "";
    if (!fromDate || !toDate || !sessionType) return;
    if (fromDate === toDate) {
      showAlert("Already on that date.", "ok");
      return;
    }
    btn.disabled = true;
    try {
      const res = await fetch("/api/workouts/date", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_type: sessionType,
          from_date: fromDate,
          to_date: toDate,
          tz:
            (state && state.meta && state.meta.timezone) || "America/New_York",
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        throw new Error(data.message || data.error || `HTTP ${res.status}`);
      }
      showAlert(
        data.merged
          ? `Merged ${sessionType.toUpperCase()} ${fromDate} into ${toDate}.`
          : `Moved ${sessionType.toUpperCase()} ${fromDate} → ${toDate}. Sets unchanged.`,
        "ok"
      );
      await loadDashboard(false);
    } catch (e) {
      showAlert(`Date edit failed: ${e.message}`, "err");
    } finally {
      btn.disabled = false;
    }
  }

  function ingredientStock(ing) {
    const s = String((ing && ing.stock) || "").trim().toLowerCase();
    if (s === "in" || s === "low" || s === "out") return s;
    if (ing && ing.in_stock === false) return "out";
    return "in";
  }

  function filterSuggestionsAgainstInventory(store) {
    const ings = ((store.inventory && store.inventory.ingredients) || []).map((i) => ({
      id: String(i.id || "").toLowerCase(),
      name: String(i.name || "").toLowerCase(),
      stock: ingredientStock(i),
    }));
    const block = store && store.inventory_suggestions;
    if (block && Array.isArray(block.suggestions)) {
      block.suggestions = block.suggestions.filter((s) => {
        const sid = String(s.id || "").toLowerCase();
        const sname = String(s.name || "").toLowerCase();
        const match = ings.find(
          (i) =>
            (sid && i.id === sid) ||
            (sname && (i.name === sname || i.name.includes(sname) || sname.includes(i.name)))
        );
        if (!match) return true; // still missing → keep "add"
        if (match.stock === "in") return false; // fully in stock
        return s.action === "restock";
      });
      block.count = block.suggestions.length;
    }
    const rem = store && store.inventory_removals;
    if (rem && Array.isArray(rem.suggestions)) {
      rem.suggestions = rem.suggestions.filter((s) => {
        const sid = String(s.id || "").toLowerCase();
        const sname = String(s.name || "").toLowerCase();
        return ings.some(
          (i) =>
            (sid && i.id === sid) ||
            (sname && (i.name === sname || i.name.includes(sname) || sname.includes(i.name)))
        );
      });
      rem.count = rem.suggestions.length;
    }
  }

  function applyInventoryUpdate(inventory) {
    if (!state) state = {};
    if (!state.nutrition_store) state.nutrition_store = {};
    state.nutrition_store.inventory = inventory;
    filterSuggestionsAgainstInventory(state.nutrition_store);
    renderInventory(state.nutrition_store);
    renderInventorySuggestions(state.nutrition_store);
    renderInventoryRemovals(state.nutrition_store);
    renderRecipes(state.nutrition_store);
  }

  function applyRecipesUpdate(recipes) {
    if (!state) state = {};
    if (!state.nutrition_store) state.nutrition_store = {};
    if (Array.isArray(recipes)) state.nutrition_store.recipes = recipes;
    renderRecipes(state.nutrition_store);
  }

  const FIBER_KEYS = ["DIETARY_FIBER", "FIBER", "TOTAL_DIETARY_FIBER", "TOTAL_FIBER"];
  const SODIUM_KEYS = ["SODIUM"];
  const SUGAR_KEYS = ["SUGAR", "SUGARS", "TOTAL_SUGAR", "TOTAL_SUGARS"];

  function pickNutrientGrams(nutrients, keys) {
    if (!nutrients) return null;
    if (Array.isArray(nutrients)) {
      const upper = {};
      nutrients.forEach((item) => {
        if (!item || typeof item !== "object") return;
        const key = String(item.nutrient || "").toUpperCase();
        const q = item.quantity || {};
        const grams = q.grams != null ? q.grams : q.gramsSum;
        if (key) upper[key] = grams;
      });
      nutrients = upper;
    }
    if (typeof nutrients !== "object") return null;
    const upper = {};
    Object.keys(nutrients).forEach((k) => {
      upper[String(k).toUpperCase()] = nutrients[k];
    });
    for (let i = 0; i < keys.length; i++) {
      if (!Object.prototype.hasOwnProperty.call(upper, keys[i])) continue;
      const raw = upper[keys[i]];
      if (raw == null || raw === "") continue;
      const n = Number(raw);
      if (!Number.isNaN(n)) return n;
    }
    return null;
  }

  function microsFromNutrients(nutrients) {
    const fiber = pickNutrientGrams(nutrients, FIBER_KEYS);
    const sodium = pickNutrientGrams(nutrients, SODIUM_KEYS);
    const sugar = pickNutrientGrams(nutrients, SUGAR_KEYS);
    const out = {};
    if (fiber != null) out.fiber_g = fiber;
    if (sugar != null) out.sugar_g = sugar;
    if (sodium != null) {
      const grams = sodium >= 20 ? sodium / 1000 : sodium;
      out.sodium_g = grams;
      out.sodium_mg = grams * 1000;
    }
    return out;
  }

  function microsFromPayload(obj) {
    if (obj && obj.micros && typeof obj.micros === "object") {
      const m = obj.micros;
      const out = {};
      if (m.fiber_g != null && m.fiber_g !== "" && !Number.isNaN(Number(m.fiber_g)))
        out.fiber_g = Number(m.fiber_g);
      if (m.sugar_g != null && m.sugar_g !== "" && !Number.isNaN(Number(m.sugar_g)))
        out.sugar_g = Number(m.sugar_g);
      if (m.sodium_g != null && m.sodium_g !== "" && !Number.isNaN(Number(m.sodium_g)))
        out.sodium_g = Number(m.sodium_g);
      if (m.sodium_mg != null && m.sodium_mg !== "" && !Number.isNaN(Number(m.sodium_mg)))
        out.sodium_mg = Number(m.sodium_mg);
      else if (out.sodium_g != null) out.sodium_mg = out.sodium_g * 1000;
      if (out.fiber_g != null || out.sugar_g != null || out.sodium_g != null || out.sodium_mg != null)
        return out;
    }
    return microsFromNutrients(obj && obj.nutrients);
  }

  function fmtSodiumMg(mg) {
    if (mg == null || Number.isNaN(Number(mg))) return "—";
    return String(Math.round(Number(mg)));
  }

  function microsLine(obj) {
    const m = microsFromPayload(obj);
    const bits = [];
    if (m.fiber_g != null) bits.push(`fiber ${fmtNum(m.fiber_g)}g`);
    if (m.sodium_mg != null || m.sodium_g != null) {
      const mg = m.sodium_mg != null ? m.sodium_mg : m.sodium_g * 1000;
      bits.push(`Na ${fmtSodiumMg(mg)}mg`);
    }
    if (m.sugar_g != null) bits.push(`sugar ${fmtNum(m.sugar_g)}g`);
    return bits.join(" · ");
  }

  function foodLogsTodayFromStore(store) {
    if (!store) return [];
    if (Array.isArray(store.food_logs_today)) return store.food_logs_today;
    const nested = store.nutrition_store && store.nutrition_store.food_logs_today;
    return Array.isArray(nested) ? nested : [];
  }

  function sumMicrosFromFoodLogs(logs) {
    const sums = {};
    (logs || []).forEach((row) => {
      const m = microsFromPayload(row);
      if (m.fiber_g != null) sums.fiber_g = (sums.fiber_g || 0) + Number(m.fiber_g);
      if (m.sugar_g != null) sums.sugar_g = (sums.sugar_g || 0) + Number(m.sugar_g);
      if (m.sodium_g != null) sums.sodium_g = (sums.sodium_g || 0) + Number(m.sodium_g);
      else if (m.sodium_mg != null)
        sums.sodium_g = (sums.sodium_g || 0) + Number(m.sodium_mg) / 1000;
    });
    const out = {};
    if (sums.fiber_g != null) out.fiber_g = sums.fiber_g;
    if (sums.sugar_g != null) out.sugar_g = sums.sugar_g;
    if (sums.sodium_g != null) {
      out.sodium_g = sums.sodium_g;
      out.sodium_mg = sums.sodium_g * 1000;
    }
    return out;
  }

  /** Day micros from today_consumed, else summed meal-log nutrients (never invent). */
  function presentMicroVal(consumed, key) {
    const m = microsFromPayload(consumed || {});
    if (key === "sodium_mg") {
      if (m.sodium_mg != null) return m.sodium_mg;
      if (m.sodium_g != null) return m.sodium_g * 1000;
      return null;
    }
    return m[key] != null ? m[key] : null;
  }

  function microsFromStore(store) {
    const c = (store && store.today_consumed) || {};
    const fromConsumed = microsFromPayload(c);
    if (fromConsumed && (fromConsumed.fiber_g != null || fromConsumed.sugar_g != null || fromConsumed.sodium_mg != null || fromConsumed.sodium_g != null))
      return fromConsumed;
    return sumMicrosFromFoodLogs(foodLogsTodayFromStore(store));
  }

  function microsLineFromStore(store) {
    const c = (store && store.today_consumed) || {};
    const fromConsumed = microsLine(c);
    if (fromConsumed) return fromConsumed;
    return microsLine({ micros: sumMicrosFromFoodLogs(foodLogsTodayFromStore(store)) });
  }

  /**
   * Direction-aware chip color vs the day target (not pace).
   * Fiber is a floor (under = yellow/red). Sugar/sodium are limits (over = red).
   */
  function microChipBand(kind, logged, target) {
    if (logged == null || logged === "" || Number.isNaN(Number(logged))) return null;
    if (target == null || target === "" || !(Number(target) > 0)) return null;
    const ratio = Number(logged) / Number(target);
    if (kind === "fiber") {
      if (ratio >= 1) return "green";
      if (ratio >= 0.8) return "yellow";
      return "red";
    }
    if (ratio > 1) return "red";
    return "green";
  }

  function microChipHtml(label, kind, unit, logged, target) {
    if (logged == null || logged === "" || Number.isNaN(Number(logged))) return "";
    const band = microChipBand(kind, logged, target);
    const hasTarget = target != null && target !== "" && !Number.isNaN(Number(target));
    const g = hasTarget ? Number(target) : null;
    const t = Number(logged);
    const unitSuf = unit ? ` ${unit}` : "";
    let deltaHtml = "";
    if (g != null && g > 0) {
      const left = g - t;
      if (Math.abs(left) < 0.05) {
        deltaHtml = `<div class="macro-split-delta">on target</div>`;
      } else if (left > 0) {
        deltaHtml = `<div class="macro-split-delta under">${fmtNum(left)}${unitSuf} left</div>`;
      } else {
        deltaHtml = `<div class="macro-split-delta over">+${fmtNum(-left)}${unitSuf} over</div>`;
      }
    }
    const bandClass = band ? ` band-${band}` : "";
    return `<div class="card stat macro-stat micro-stat micro-${kind}${bandClass}">
      <div class="label">${label}</div>
      <div class="macro-split">
        <div class="macro-split-half">
          <div class="macro-split-k">Logged today</div>
          <div class="macro-split-v">${fmtNum(t)}${unitSuf}</div>
        </div>
        <div class="macro-split-rule" aria-hidden="true"></div>
        <div class="macro-split-half">
          <div class="macro-split-k">Target</div>
          <div class="macro-split-v">${hasTarget ? fmtNum(g) + unitSuf : "—"}</div>
          ${deltaHtml}
        </div>
      </div>
    </div>`;
  }

  function invMicroStrip(obj, compact = false) {
    const m = microsFromPayload(obj);
    const pills = [];
    if (m.fiber_g != null) {
      pills.push(
        compact
          ? `<span class="inv-macro-pill micro-fiber">Fi${fmtNum(m.fiber_g)}</span>`
          : `<span class="inv-macro-pill micro-fiber"><span class="pill-k">Fiber</span> ${fmtNum(m.fiber_g)}g</span>`
      );
    }
    if (m.sodium_mg != null || m.sodium_g != null) {
      const mg = m.sodium_mg != null ? m.sodium_mg : m.sodium_g * 1000;
      pills.push(
        compact
          ? `<span class="inv-macro-pill micro-sodium">Na${fmtSodiumMg(mg)}</span>`
          : `<span class="inv-macro-pill micro-sodium"><span class="pill-k">Na</span> ${fmtSodiumMg(mg)}mg</span>`
      );
    }
    if (m.sugar_g != null) {
      pills.push(
        compact
          ? `<span class="inv-macro-pill micro-sugar">Su${fmtNum(m.sugar_g)}</span>`
          : `<span class="inv-macro-pill micro-sugar"><span class="pill-k">Sugar</span> ${fmtNum(m.sugar_g)}g</span>`
      );
    }
    if (!pills.length) return "";
    return `<div class="inv-macro-strip ${compact ? "compact " : ""}inv-micro-strip">${pills.join("")}</div>`;
  }

  function mealPlanMicroVsTarget(plan) {
    const notes = (plan && plan.notes) || {};
    const pt = (plan && plan.planned_totals) || {};
    const bits = [];
    function row(label, kind, unit, logged, target, miss) {
      if (target == null || target === "" || Number.isNaN(Number(target))) return;
      const t = Number(target);
      const v = logged == null || logged === "" || Number.isNaN(Number(logged)) ? 0 : Number(logged);
      const band = microChipBand(kind, v, t) || (miss ? "red" : "green");
      bits.push(
        `<span class="inv-macro-pill micro-${kind} band-${band}">${label} ${fmtNum(v)} / ${fmtNum(t)}${unit}</span>`
      );
    }
    row("Fiber", "fiber", "g", pt.fiber_g, notes.fiber_soft_target_g, notes.fiber_miss);
    row("Sugar", "sugar", "g", pt.sugar_g, notes.sugar_target_g, notes.sugar_miss);
    row("Salt", "sodium", "mg", pt.sodium_mg, notes.sodium_target_mg, notes.sodium_miss);
    if (!bits.length) return "";
    return `<div class="meal-plan-micros">${bits.join("")}</div>`;
  }

  function invMacroStrip(ing, compact = false) {
    const pct = macroCalPct(ing.protein_g, ing.carbs_g, ing.fat_g);
    if (compact) {
      // Dense one-line macros for carousel cards
      return `
      <div class="inv-macro-strip compact">
        <span class="inv-macro-pill macro-cals">${fmtNum(ing.calories)}</span>
        <span class="inv-macro-pill macro-protein">P${fmtNum(ing.protein_g)}</span>
        <span class="inv-macro-pill macro-carbs">C${fmtNum(ing.carbs_g)}</span>
        <span class="inv-macro-pill macro-fat">F${fmtNum(ing.fat_g)}</span>
      </div>`;
    }
    const pPct = pct.p != null ? ` · ${pct.p}%` : "";
    const cPct = pct.c != null ? ` · ${pct.c}%` : "";
    const fPct = pct.f != null ? ` · ${pct.f}%` : "";
    return `
      <div class="inv-macro-strip">
        <span class="inv-macro-pill macro-cals"><span class="pill-k">Cal</span> ${fmtNum(ing.calories)}</span>
        <span class="inv-macro-pill macro-protein"><span class="pill-k">P</span> ${fmtNum(ing.protein_g)}g${pPct}</span>
        <span class="inv-macro-pill macro-carbs"><span class="pill-k">C</span> ${fmtNum(ing.carbs_g)}g${cPct}</span>
        <span class="inv-macro-pill macro-fat"><span class="pill-k">F</span> ${fmtNum(ing.fat_g)}g${fPct}</span>
      </div>`;
  }

  function invCarouselShell(id, slidesHtml, emptyMsg) {
    if (!slidesHtml) {
      return `<p class="muted inv-carousel-empty">${emptyMsg || "Nothing here yet."}</p>`;
    }
    return `
      <div class="inv-carousel-shell" data-carousel-id="${id}">
        <button type="button" class="inv-carousel-nav prev" data-action="carousel-nav" data-carousel="${id}" data-dir="-1" aria-label="Previous">‹</button>
        <div class="inv-carousel" id="${id}" tabindex="0">
          <div class="inv-carousel-track">
            ${slidesHtml}
          </div>
        </div>
        <button type="button" class="inv-carousel-nav next" data-action="carousel-nav" data-carousel="${id}" data-dir="1" aria-label="Next">›</button>
      </div>`;
  }

  /** Local clock for a meal bucket (server eat_at is America/New_York-aware ISO). */
  function mealBucketClock(m) {
    if (m && m.eat_at) {
      const clock = fmtBarWhen(m.eat_at);
      if (clock && clock !== "—") return clock;
    }
    return String((m && m.eat_at_label) || "").trim();
  }

  /** Match planner SLOT_GRACE (20 min) so a meal in progress still shows. */
  const MEAL_SLOT_GRACE_MS = 20 * 60 * 1000;

  function mealEatAtIsUpcoming(iso, nowMs) {
    if (!iso) return true;
    const t = new Date(iso).getTime();
    const now = Number.isFinite(nowMs) ? nowMs : Date.now();
    return Number.isFinite(t) && t >= now - MEAL_SLOT_GRACE_MS;
  }

  /** Prefer weighable grams on meal-plan / inventory lines (food scale). */
  function formatPlanPortion(it) {
    if (!it) return "1 serving";
    const pg = Number(it.portion_g);
    if (Number.isFinite(pg) && pg > 0) return `${Math.round(pg)}g`;
    const sg = Number(it.serving_g);
    const n = Number(it.servings) || 1;
    if (Number.isFinite(sg) && sg > 0) return `${Math.round(sg * n)}g`;
    const label = String(it.serving_label || "1 serving").trim() || "1 serving";
    // Server already collapsed multi-servings into a total gram label (e.g. "510g").
    if (/^\d+(\.\d+)?g\b/i.test(label)) return label;
    if (n > 1) return `${n} × ${label}`;
    return label;
  }

  function formatInventoryPortion(ing) {
    if (!ing) return "1 serving";
    const qty = ing.suggested_qty;
    if (qty && qty.label) return String(qty.label);
    const sg = Number(ing.serving_g);
    if (Number.isFinite(sg) && sg > 0) {
      const label = String(ing.serving_label || "").trim();
      if (label && /g\b/i.test(label)) return label;
      return `${Math.round(sg)}g`;
    }
    return String(ing.serving_label || "1 serving").trim() || "1 serving";
  }

  /** Parse N g / N oz from a Health or inventory label. Never invents mass. */
  function parseGramsFromLabel(label) {
    const text = String(label || "");
    const g = text.match(/([\d.]+)\s*g\b/i);
    if (g) {
      const v = Number(g[1]);
      return Number.isFinite(v) && v > 0 ? v : null;
    }
    const oz = text.match(/([\d.]+)\s*oz\b/i);
    if (oz) {
      const v = Number(oz[1]) * 28.3495;
      return Number.isFinite(v) && v > 0 ? Math.round(v) : null;
    }
    return null;
  }

  function usableServingGrams(it) {
    if (!it) return null;
    const sg = Number(it.serving_g);
    if (Number.isFinite(sg) && sg > 0) return sg;
    return parseGramsFromLabel(it.serving_label);
  }

  function itemHasMacros(it) {
    if (!it) return false;
    return ["calories", "protein_g", "carbs_g", "fat_g"].some((k) => Number(it[k]) > 0);
  }

  /** Macros present, no usable serving_g / parseable N g or N oz. */
  function itemNeedsServingGrams(it) {
    return !!(it && itemHasMacros(it) && usableServingGrams(it) == null);
  }

  /** Health “logged serving” must not save without user grams. Other serving-only items are allowed (#503). */
  function servingGramsRequired(it) {
    if (!itemNeedsServingGrams(it)) return false;
    const label = String((it && it.serving_label) || "").trim();
    return /logged\s+serving/i.test(label);
  }

  function servingGramsPrompt(it) {
    const name = String((it && it.name) || "this food").trim() || "this food";
    const label = String((it && it.serving_label) || "").trim();
    if (/logged\s+serving/i.test(label)) {
      return `Set serving grams for ${name} — Health “logged serving” has no weighable mass.`;
    }
    return `Set serving grams on ${name} to get weighable portions.`;
  }

  function invEscapeAttr(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;");
  }

  function inventoryEditNote(ing) {
    const sg = Number(ing && ing.serving_g);
    const gVal = Number.isFinite(sg) && sg > 0 ? String(Math.round(sg)) : "";
    let note = String((ing && ing.serving_label) || "").trim();
    if (!note || note.toLowerCase() === "1 serving") return "";
    if (gVal && (note === `${gVal}g` || note.toLowerCase() === `${gVal}g`)) return "";
    if (gVal && note.toLowerCase().startsWith(`${gVal}g`)) {
      return note.slice(String(`${gVal}g`).length).replace(/^[\s·,-]+/, "").trim();
    }
    return note;
  }

  function cancelInventoryEdit() {
    if (!inventoryEditId) return;
    inventoryEditId = null;
    renderInventory(state && state.nutrition_store);
  }

  function optionalMicroNumber(raw) {
    const s = String(raw == null ? "" : raw).trim();
    if (s === "") return null;
    const n = Number(s);
    return Number.isFinite(n) && n >= 0 ? n : null;
  }

  function collectInventoryEdit(card) {
    const get = (field) => {
      const el = card && card.querySelector(`[data-edit-field="${field}"]`);
      return el ? String(el.value || "").trim() : "";
    };
    const servingGRaw = get("serving_g");
    const servingG = servingGRaw === "" ? null : Number(servingGRaw);
    const body = {
      id: String((card && card.getAttribute("data-ing-id")) || "").trim(),
      name: get("name"),
      category: get("category") || "other",
      serving_label: get("serving_label"),
      calories: Number(get("calories")),
      protein_g: Number(get("protein_g")),
      carbs_g: Number(get("carbs_g")),
      fat_g: Number(get("fat_g")),
      fiber_g: optionalMicroNumber(get("fiber_g")),
      sugar_g: optionalMicroNumber(get("sugar_g")),
      sodium_mg: optionalMicroNumber(get("sodium_mg")),
    };
    if (Number.isFinite(servingG) && servingG > 0) {
      body.serving_g = servingG;
      if (!body.serving_label) body.serving_label = `${Math.round(servingG)}g`;
    } else if (!body.serving_label) {
      body.serving_label = "1 serving";
    }
    return body;
  }

  function assertServingGramsOrExplain(body) {
    // portion_g / serving_g is preferred, not required (#503). Only Health
    // “logged serving” rows still need mass so we do not invent grams.
    if (!servingGramsRequired(body)) return "";
    return servingGramsPrompt(body);
  }

  function inventoryEditFormHtml(ing) {
    const iid = invEscapeAttr(ing.id || "");
    const cat = String(ing.category || "other");
    const sg = Number(ing.serving_g);
    const gVal = Number.isFinite(sg) && sg > 0 ? String(Math.round(sg)) : "";
    const fiberVal =
      ing.fiber_g != null && ing.fiber_g !== "" ? String(ing.fiber_g) : "";
    const sugarVal =
      ing.sugar_g != null && ing.sugar_g !== "" ? String(ing.sugar_g) : "";
    let sodiumVal = "";
    if (ing.sodium_mg != null && ing.sodium_mg !== "") {
      sodiumVal = String(ing.sodium_mg);
    } else if (ing.sodium_g != null && ing.sodium_g !== "") {
      sodiumVal = String(Math.round(Number(ing.sodium_g) * 1000));
    }
    const cats = ["protein", "carb", "veg", "fat", "other"];
    const opts = cats
      .map((c) => {
        const label = c.charAt(0).toUpperCase() + c.slice(1);
        return `<option value="${c}"${c === cat ? " selected" : ""}>${label}</option>`;
      })
      .join("");
    return `
      <form class="inv-edit-form" data-ing-id="${iid}">
        <div class="inv-edit-row">
          <label>Name <input type="text" data-edit-field="name" value="${invEscapeAttr(
            ing.name || ""
          )}" required /></label>
          <label>Category <select data-edit-field="category">${opts}</select></label>
          <label>Portion (g) <span class="muted">optional</span> <input type="number" data-edit-field="serving_g" min="1" step="1" value="${invEscapeAttr(
            gVal
          )}"${servingGramsRequired(ing) ? " required" : ""} /></label>
        </div>
        ${
          itemNeedsServingGrams(ing)
            ? `<p class="inv-grams-prompt">${invEscapeAttr(servingGramsPrompt(ing))}</p>`
            : ""
        }
        <label class="inv-edit-note">Note <input type="text" data-edit-field="serving_label" value="${invEscapeAttr(
          inventoryEditNote(ing)
        )}" placeholder="e.g. cooked" /></label>
        <div class="inv-edit-row macros">
          <label>Cal <input type="number" data-edit-field="calories" min="0" step="1" value="${invEscapeAttr(
            ing.calories
          )}" required /></label>
          <label>Protein (g) <input type="number" data-edit-field="protein_g" min="0" step="0.1" value="${invEscapeAttr(
            ing.protein_g
          )}" required /></label>
          <label>Carbs (g) <input type="number" data-edit-field="carbs_g" min="0" step="0.1" value="${invEscapeAttr(
            ing.carbs_g
          )}" required /></label>
          <label>Fat (g) <input type="number" data-edit-field="fat_g" min="0" step="0.1" value="${invEscapeAttr(
            ing.fat_g
          )}" required /></label>
        </div>
        <div class="inv-edit-row macros">
          <label>Fiber (g) <input type="number" data-edit-field="fiber_g" min="0" max="100" step="0.1" value="${invEscapeAttr(
            fiberVal
          )}" placeholder="e.g. 3" /></label>
          <label>Sugar (g) <input type="number" data-edit-field="sugar_g" min="0" max="300" step="0.1" value="${invEscapeAttr(
            sugarVal
          )}" placeholder="e.g. 5" /></label>
          <label>Salt (sodium mg) <input type="number" data-edit-field="sodium_mg" min="0" max="10000" step="1" value="${invEscapeAttr(
            sodiumVal
          )}" placeholder="e.g. 120" /></label>
        </div>
        <div class="actions inv-card-actions">
          <button type="submit" class="primary" data-action="edit-save" data-id="${iid}">Save</button>
          <button type="button" data-action="edit-cancel" data-id="${iid}">Cancel</button>
        </div>
      </form>`;
  }

  function renderInventory(store) {
    const list = $("inventory-list");
    if (!list) return;
    const items = ((store && store.inventory && store.inventory.ingredients) || []).slice();
    items.sort((a, b) => {
      const order = { in: 0, low: 1, out: 2 };
      const sa = order[ingredientStock(a)] ?? 0;
      const sb = order[ingredientStock(b)] ?? 0;
      if (sa !== sb) return sa - sb;
      return String(a.name).localeCompare(String(b.name));
    });
    if (!items.length) {
      list.innerHTML = `<div class="macro-summary inv-panel compact-panel">
        <div class="macro-summary-title">Current inventory</div>
        <p class="muted" style="margin:0.35rem 0 0">No ingredients yet — add above or accept a suggestion below.</p>
      </div>`;
      return;
    }
    const nIn = items.filter((i) => ingredientStock(i) === "in").length;
    const nLow = items.filter((i) => ingredientStock(i) === "low").length;
    const nOut = items.filter((i) => ingredientStock(i) === "out").length;
    let cards = "";
    items.forEach((ing) => {
      const st = ingredientStock(ing);
      const iid = invEscapeAttr(ing.id || "");
      const iname = invEscapeAttr(ing.name || "");
      const rawId = String(ing.id || "");
      const editing = inventoryEditId && rawId && inventoryEditId === rawId;
      const cardMod = st === "out" ? " out" : st === "low" ? " low" : "";
      if (editing) {
        cards += `<div class="inv-card editing${cardMod}" data-ing-id="${iid}">
          ${inventoryEditFormHtml(ing)}
        </div>`;
        return;
      }
      const badge =
        st === "out"
          ? ' <span class="inv-out-badge">(out)</span>'
          : st === "low"
            ? ' <span class="inv-low-badge">(low)</span>'
            : "";
      cards += `<div class="inv-card${cardMod}" data-ing-id="${iid}">
        <div class="inv-card-name">${ing.name || "Ingredient"}${badge}</div>
        <div class="inv-card-meta muted">${ing.category || "other"} · ${formatInventoryPortion(
        ing
      )}</div>
        ${invMacroStrip(ing, false)}
        <div class="actions inv-card-actions">
          <button type="button" class="btn-edit" data-action="edit" data-id="${iid}" data-name="${iname}">Edit</button>
          <div class="inv-stock-seg" role="group" aria-label="Stock">
            <button type="button" class="inv-stock-opt${st === "in" ? " on" : ""}" data-action="stock" data-id="${iid}" data-name="${iname}" data-stock="in">In</button>
            <button type="button" class="inv-stock-opt${st === "low" ? " on" : ""}" data-action="stock" data-id="${iid}" data-name="${iname}" data-stock="low">Low</button>
            <button type="button" class="inv-stock-opt${st === "out" ? " on" : ""}" data-action="stock" data-id="${iid}" data-name="${iname}" data-stock="out">Out</button>
          </div>
          <button type="button" class="btn-remove" data-action="remove" data-id="${iid}" data-name="${iname}">Remove</button>
        </div>
      </div>`;
    });
    list.innerHTML = `<div class="macro-summary inv-panel compact-panel inv-panel-fill">
      <div class="macro-summary-header">
        <div>
          <div class="macro-summary-title">Current inventory</div>
          <div class="macro-summary-meta muted">${nIn} in · ${nLow} low · ${nOut} out · scroll</div>
        </div>
        <div class="inv-carousel-count muted">${items.length}</div>
      </div>
      <div class="inv-cards">${cards}</div>
    </div>`;
  }

  function pantryIngredients() {
    return (
      (state &&
        state.nutrition_store &&
        state.nutrition_store.inventory &&
        state.nutrition_store.inventory.ingredients) ||
      []
    );
  }

  function isDish(rec) {
    if (!rec) return false;
    if (rec.is_dish === true) return true;
    const steps = rec.instructions || [];
    return Array.isArray(steps) && steps.some((s) => String(s || "").trim());
  }

  function recipeIngSelect(selected) {
    const cur = String(selected || "");
    let opts = `<option value="">Ingredient…</option>`;
    pantryIngredients().forEach((ing) => {
      const iid = String(ing.id || "");
      if (!iid) return;
      const sel = iid === cur ? " selected" : "";
      opts += `<option value="${invEscapeAttr(iid)}"${sel}>${ing.name || iid}</option>`;
    });
    return opts;
  }

  function addRecipeIngRow(line) {
    const rows = $("recipe-ing-rows");
    if (!rows) return;
    const wrap = document.createElement("div");
    wrap.className = "recipe-ing-row";
    const grams = line && line.grams_batch != null ? line.grams_batch : "";
    wrap.innerHTML = `
      <label>Item
        <select data-recipe-ing>${recipeIngSelect(line && line.ingredient_id)}</select>
      </label>
      <label>Batch g
        <input type="number" min="0" step="1" data-recipe-grams value="${invEscapeAttr(grams)}" />
      </label>
      <button type="button" data-action="recipe-drop-ing" aria-label="Remove">×</button>`;
    rows.appendChild(wrap);
  }

  function collectRecipeForm() {
    const id = String(($("recipe-id") && $("recipe-id").value) || "").trim();
    const name = String(($("recipe-name") && $("recipe-name").value) || "").trim();
    const yld = Number(($("recipe-yield") && $("recipe-yield").value) || 1);
    const source = String(($("recipe-source") && $("recipe-source").value) || "user");
    const steps = String(($("recipe-steps") && $("recipe-steps").value) || "")
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
    const ingredients = [];
    document.querySelectorAll("#recipe-ing-rows .recipe-ing-row").forEach((row) => {
      const sel = row.querySelector("[data-recipe-ing]");
      const gramsEl = row.querySelector("[data-recipe-grams]");
      const iid = String((sel && sel.value) || "").trim();
      const grams = Number((gramsEl && gramsEl.value) || 0);
      if (!iid || !(grams > 0)) return;
      ingredients.push({ ingredient_id: iid, grams_batch: grams });
    });
    return {
      id,
      name,
      yield_servings: yld > 0 ? yld : 1,
      source: source === "coach" ? "coach" : "user",
      instructions: steps,
      ingredients,
    };
  }

  function syncRecipeMethodRequired() {
    const source = String(($("recipe-source") && $("recipe-source").value) || "user");
    const steps = $("recipe-steps");
    if (steps) steps.required = source !== "coach";
    const hint = $("recipe-method-hint");
    if (hint) hint.hidden = source !== "coach";
  }

  function resetRecipeForm() {
    if ($("recipe-id")) $("recipe-id").value = "";
    if ($("recipe-name")) $("recipe-name").value = "";
    if ($("recipe-yield")) $("recipe-yield").value = "1";
    if ($("recipe-source")) $("recipe-source").value = "user";
    if ($("recipe-steps")) $("recipe-steps").value = "";
    const rows = $("recipe-ing-rows");
    if (rows) rows.innerHTML = "";
    addRecipeIngRow();
    syncRecipeMethodRequired();
    const st = $("recipe-form-status");
    if (st) st.textContent = "";
  }

  function fillRecipeForm(rec) {
    if (!rec) return resetRecipeForm();
    if ($("recipe-id")) $("recipe-id").value = rec.id || "";
    if ($("recipe-name")) $("recipe-name").value = rec.name || "";
    if ($("recipe-yield")) $("recipe-yield").value = rec.yield_servings || 1;
    if ($("recipe-source")) $("recipe-source").value = rec.source === "coach" ? "coach" : "user";
    if ($("recipe-steps")) $("recipe-steps").value = (rec.instructions || []).join("\n");
    const rows = $("recipe-ing-rows");
    if (rows) rows.innerHTML = "";
    const ings = rec.ingredients || [];
    if (!ings.length) addRecipeIngRow();
    ings.forEach((line) => addRecipeIngRow(line));
    syncRecipeMethodRequired();
    const card = $("recipes-card");
    if (card && card.scrollIntoView) card.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renderRecipes(store) {
    const list = $("recipes-list");
    if (!list) return;
    const recipes = (store && store.recipes) || [];
    const sot = (store && store.recipes_sot) || "";
    if (sot === "turso_dark" && !recipes.length) {
      list.innerHTML = `<p class="muted" style="margin:0">Recipes unavailable (Turso dark). Not inventing a library.</p>`;
      return;
    }
    if (!recipes.length) {
      list.innerHTML = `<p class="muted" style="margin:0">No dishes yet. Save a recipe with a method (smoothie, soup, stir-fry). Loose pantry items stay on the meal plan.</p>`;
      return;
    }
    const slotFilter = ($("recipe-filter-slot") && $("recipe-filter-slot").value) || "";
    const cuisineFilter = ($("recipe-filter-cuisine") && $("recipe-filter-cuisine").value) || "";
    const cuisineSelect = $("recipe-filter-cuisine");
    if (cuisineSelect && cuisineSelect.options.length <= 1) {
      const seen = {};
      recipes.forEach((rec) => {
        const cuisine = String((rec && rec.cuisine) || "").trim();
        if (!cuisine || seen[cuisine]) return;
        seen[cuisine] = true;
        const opt = document.createElement("option");
        opt.value = cuisine;
        opt.textContent = cuisine;
        cuisineSelect.appendChild(opt);
      });
    }
    const visible = recipes.filter((rec) => {
      if (slotFilter) {
        const slots = rec.slots || [];
        if (slots.length && slots.indexOf(slotFilter) < 0) return false;
      }
      if (cuisineFilter && String(rec.cuisine || "") !== cuisineFilter) return false;
      return true;
    });
    let html = "";
    visible.forEach((rec) => {
      const macros = rec.macros_per_serving || {};
      const dish = isDish(rec);
      const nourish = rec.source === "nourish" ? ` <span class="recipe-source-tag">Nourish</span>` : "";
      const stale = rec.stale
        ? ` <span class="recipe-stale-badge">stale ingredient</span>`
        : "";
      const needsMethod = dish
        ? ""
        : ` <span class="recipe-stale-badge">needs method</span>`;
      const methodStale = rec.instructions_stale
        ? ` <span class="recipe-stale-badge">stale method</span>`
        : "";
      const yieldCopy =
        rec.yield_label ||
        `Makes ${rec.yield_servings || 1} serving${
          Number(rec.yield_servings) === 1 ? "" : "s"
        } of ${rec.name || "this dish"}`;
      html += `<button type="button" class="recipe-card${rec.stale || !dish ? " is-stale" : ""}" data-action="recipe-open" data-id="${invEscapeAttr(rec.id || "")}">
        <div class="recipe-card-name">${rec.name || "Dish"}${nourish}${stale}${methodStale}${needsMethod}</div>
        <div class="recipe-card-meta muted">${yieldCopy} · per serving</div>
        ${invMacroStrip(macros, true)}
      </button>`;
    });
    const shop =
      (store && store.grocery_week) ||
      (store && store.recipe_shopping) ||
      (store && store.meal_plan && store.meal_plan.grocery_week) ||
      [];
    if (shop.length) {
      html += `<div class="muted" style="margin-top:0.5rem;font-size:0.82rem">Weekly grocery</div>`;
      ["buy", "check", "staples"].forEach((section) => {
        const rows = shop.filter((line) => (line.section || "buy") === section);
        if (!rows.length) return;
        const title =
          section === "buy"
            ? "Buy"
            : section === "check"
              ? "Have (qty unknown), check"
              : "Check staples";
        html += `<div class="recipe-card-meta" style="margin-top:0.35rem">${title}</div>`;
        rows.forEach((line) => {
          const detail = line.purchase_label || line.reason || `${line.grams || 0}g`;
          html += `<div class="recipe-card-meta">${line.name || line.id}: ${detail}</div>`;
        });
      });
      if (shop.some((line) => line.section === "buy" || line.action === "buy")) {
        html += `<button type="button" data-action="recipe-grocery-tasks">Add buy lines to shopping tasks</button>`;
      }
    }
    const prep = $("recipe-week-prep");
    const grocery = shop;
    if (prep) {
      if (grocery.length) {
        prep.textContent =
          "Weekly prep: " +
          grocery
            .map((line) => {
              const detail = line.purchase_label || line.reason || `${line.grams || 0}g`;
              return `${line.name || line.ingredient_id} ${detail}`;
            })
            .join(" · ");
      } else {
        prep.textContent = "";
      }
    }
    list.innerHTML = html;
  }

  function renderRecipeDetail(rec) {
    const box = $("recipe-detail");
    if (!box) return;
    if (!rec) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    const yld = Number(rec.yield_servings) || 1;
    const dishName = rec.name || "this dish";
    const macros = rec.macros_per_serving || {};
    let rows = "";
    (rec.ingredients || []).forEach((line) => {
      const miss = line.missing ? " (missing)" : "";
      const batch = line.grams_batch != null ? `${line.grams_batch}g` : "—";
      const per = line.per_serving_g != null ? `${line.per_serving_g}g` : "—";
      rows += `<tr><td>${line.name || line.ingredient_id}${miss}</td><td>${batch}</td><td>${per}</td></tr>`;
    });
    const steps = (rec.instructions || [])
      .map((s) => `<li>${s}</li>`)
      .join("");
    const stale = rec.stale
      ? `<p class="recipe-stale-badge">Referenced ingredient is gone — update or delete this recipe.</p>`
      : "";
    const needsMethod = isDish(rec)
      ? ""
      : `<p class="recipe-stale-badge">Needs a method — this is still a grouping, not a dish.</p>`;
    const methodStale = rec.instructions_stale
      ? `<p class="recipe-stale-badge">Method is stale — ingredients changed. These steps are not the current method.</p>`
      : "";
    const yieldCopy =
      rec.yield_label ||
      `Makes ${yld} serving${yld === 1 ? "" : "s"} of ${dishName}`;
    box.hidden = false;
    box.innerHTML = `
      <div class="recipe-card-name">${dishName}</div>
      <div class="recipe-card-meta muted">${yieldCopy}</div>
      ${stale}${needsMethod}${methodStale}
      ${invMacroStrip(macros, true)}
      ${invMicroStrip(macros, true)}
      <div class="recipe-method-label">Method</div>
      ${
        rec.instructions_stale
          ? ""
          : steps
            ? `<ol class="recipe-method">${steps}</ol>`
            : `<p class="muted" style="margin:0.35rem 0 0">Add a method to make this a dish.</p>`
      }
      <p class="muted" style="margin:0.65rem 0 0.2rem;font-size:0.8rem">What went in (batch → one serving of the dish)</p>
      <table>
        <thead><tr><th>Ingredient</th><th>Batch</th><th>Per serving of dish</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="3">No ingredients</td></tr>`}</tbody>
      </table>
      <div class="actions" style="margin-top:0.65rem">
        <label>Servings of ${dishName}
          <input type="number" id="recipe-log-n" min="0.25" step="0.25" value="1" style="max-width:5rem" />
        </label>
        <button type="button" class="primary" data-action="recipe-log" data-id="${invEscapeAttr(rec.id || "")}">Ate servings of ${dishName}</button>
        <button type="button" data-action="recipe-edit" data-id="${invEscapeAttr(rec.id || "")}">Edit</button>
        <button type="button" class="btn-remove" data-action="recipe-delete" data-id="${invEscapeAttr(rec.id || "")}">Delete</button>
        <button type="button" data-action="recipe-close">Close</button>
      </div>`;
    if (box.scrollIntoView) box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function recipeById(id) {
    const recipes = (state && state.nutrition_store && state.nutrition_store.recipes) || [];
    return recipes.find((r) => String(r.id || "") === String(id || "")) || null;
  }

  function renderInventoryHonesty(honesty) {
    const rows = Array.isArray(honesty) ? honesty : [];
    if (!rows.length) return "";
    let html = `<ul class="meal-honesty">`;
    rows.forEach((h) => {
      const level = h && h.level === "warn" ? "warn" : "muted";
      const text = (h && h.text) || "";
      if (!text) return;
      html += `<li class="${level}">${text}</li>`;
    });
    html += `</ul>`;
    return html;
  }

  function renderInventorySuggestions(store) {
    const box = $("inventory-suggestions");
    if (!box) return;
    const block = (store && store.inventory_suggestions) || {};
    const items = block.suggestions || [];
    const honestyHtml = renderInventoryHonesty(block.honesty);
    if (!items.length) {
      if (!honestyHtml && !block.summary) {
        box.innerHTML = "";
        return;
      }
      box.innerHTML = `<div class="macro-summary inv-suggest-panel compact-panel">
        <div class="macro-summary-header">
          <div>
            <div class="macro-summary-title">Suggested staples</div>
            <div class="macro-summary-meta muted">${block.summary || "Need-based (not log frequency). Proposals until you accept."}</div>
          </div>
        </div>
        ${honestyHtml}
      </div>`;
      return;
    }
    let slides = "";
    items.forEach((s, idx) => {
      const action = s.action === "restock" ? "restock" : "add";
      const label = action === "restock" ? "Restock" : "Add";
      const payload = encodeURIComponent(
        JSON.stringify({
          id: s.id,
          name: s.name,
          category: s.category,
          serving_label: s.serving_label,
          serving_g: s.serving_g,
          calories: s.calories,
          protein_g: s.protein_g,
          carbs_g: s.carbs_g,
          fat_g: s.fat_g,
          stock: "in",
          in_stock: true,
          notes: s.notes || "",
          fiber_g: s.fiber_g,
        })
      );
      const reason = String(s.need || s.reason || "").slice(0, 140);
      const qty = (s.suggested_qty && s.suggested_qty.label) || formatInventoryPortion(s);
      const novelBadge =
        s.source === "novel"
          ? `<span class="inv-action-badge inv-action-add">new</span>`
          : "";
      slides += `<div class="inv-slide inv-card compact suggest">
        <div class="inv-card-name">${s.name || "Staple"}
          <span class="inv-action-badge inv-action-${action}">${action}</span>${novelBadge}
        </div>
        <div class="inv-card-meta muted">${s.category || "other"} · ${qty}</div>
        ${
          servingGramsRequired(s)
            ? `<p class="inv-grams-prompt compact">${invEscapeAttr(servingGramsPrompt(s))}</p>`
            : itemNeedsServingGrams(s)
            ? `<p class="inv-grams-prompt compact muted">Grams optional — planner will use servings.</p>`
            : ""
        }
        <div class="inv-reason compact" title="${String(s.reason || s.need || "Closes remaining macro or pantry role gap.").replace(/"/g, "&quot;")}">Why: ${reason || "Closes remaining macro or pantry role gap."}${String(s.reason || "").length > 140 ? "…" : ""}</div>
        ${invMacroStrip(s, true)}
        <div class="actions inv-card-actions compact">
          <button type="button" class="primary btn-suggest-apply" data-action="suggest-apply"
            data-suggest-action="${action}" data-id="${String(s.id || "").replace(/"/g, "&quot;")}"
            data-payload="${payload}" data-idx="${idx}">
            ${label}
          </button>
          <button type="button" data-action="suggest-dismiss" data-idx="${idx}">Dismiss</button>
        </div>
      </div>`;
    });
    box.innerHTML = `<div class="macro-summary inv-suggest-panel compact-panel">
      <div class="macro-summary-header">
        <div>
          <div class="macro-summary-title">Suggested staples</div>
          <div class="macro-summary-meta muted">${block.summary || "Need-based (not log frequency). Proposals until you accept."}</div>
        </div>
        <div class="inv-carousel-count muted">${items.length}</div>
      </div>
      ${honestyHtml}
      ${invCarouselShell("suggest-carousel", slides)}
    </div>`;
  }

  function renderInventoryRemovals(store) {
    const box = $("inventory-removals");
    if (!box) return;
    const block = (store && store.inventory_removals) || {};
    const items = block.suggestions || [];
    const honestyHtml = renderInventoryHonesty(block.honesty);
    if (!items.length) {
      if (!honestyHtml && !block.summary) {
        box.innerHTML = "";
        return;
      }
      box.innerHTML = `<div class="macro-summary inv-remove-panel compact-panel">
        <div class="macro-summary-header">
          <div>
            <div class="macro-summary-title">Suggested removals</div>
            <div class="macro-summary-meta muted">${block.summary || "Need-based — not rare-log. Proposals until you accept."}</div>
          </div>
        </div>
        ${honestyHtml}
      </div>`;
      return;
    }
    let slides = "";
    items.forEach((s, idx) => {
      const iid = String(s.id || "").replace(/"/g, "&quot;");
      const iname = String(s.name || "").replace(/"/g, "&quot;");
      const reason = String(s.need || s.reason || "").slice(0, 110);
      const paired = s.paired_add && s.paired_add.name
        ? ` Pair with add: ${s.paired_add.name}.`
        : "";
      slides += `<div class="inv-slide inv-card compact suggest-remove">
        <div class="inv-card-name">${s.name || "Item"}
          <span class="inv-action-badge inv-action-remove">remove</span>
        </div>
        <div class="inv-card-meta muted">${s.category || "other"} · ${s.serving_label || "1 serving"}</div>
        ${
          reason
            ? `<div class="inv-reason compact" title="${String(s.reason || "").replace(/"/g, "&quot;")}">${reason}${paired}${
                String(s.reason || "").length > 110 ? "…" : ""
              }</div>`
            : ""
        }
        ${invMacroStrip(s, true)}
        <div class="actions inv-card-actions compact">
          <button type="button" class="btn-suggest-remove" data-action="suggest-remove"
            data-id="${iid}" data-name="${iname}" data-idx="${idx}">
            Remove
          </button>
          <button type="button" data-action="suggest-remove-dismiss" data-idx="${idx}">Dismiss</button>
        </div>
      </div>`;
    });
    box.innerHTML = `<div class="macro-summary inv-remove-panel compact-panel">
      <div class="macro-summary-header">
        <div>
          <div class="macro-summary-title">Suggested removals</div>
          <div class="macro-summary-meta muted">${block.summary || "Need-based — not rare-log. Proposals until you accept."}</div>
        </div>
        <div class="inv-carousel-count muted">${items.length}</div>
      </div>
      ${honestyHtml}
      ${invCarouselShell("remove-carousel", slides)}
    </div>`;
  }

  function dropAppliedSuggestion(idx) {
    if (state && state.nutrition_store && state.nutrition_store.inventory_suggestions) {
      const sug = state.nutrition_store.inventory_suggestions;
      if (Array.isArray(sug.suggestions) && !Number.isNaN(idx)) {
        sug.suggestions = sug.suggestions.filter((_, i) => i !== idx);
        sug.count = sug.suggestions.length;
      }
      renderInventorySuggestions(state.nutrition_store);
    }
  }

  function showSuggestionGramsPrompt(slide, body, suggestAction, idx) {
    if (!slide) return false;
    const host = slide.querySelector(".inv-card-actions");
    if (!host) return false;
    const payload = encodeURIComponent(JSON.stringify(body));
    const action = suggestAction === "restock" ? "restock" : "add";
    const wrap = document.createElement("div");
    wrap.innerHTML = `<form class="inv-grams-form">
        <p class="inv-grams-prompt">${invEscapeAttr(servingGramsPrompt(body))}</p>
        <label>Portion (g) <span class="muted">optional</span>
          <input type="number" data-grams-field="serving_g" min="1" step="1" placeholder="e.g. 170" />
        </label>
        <div class="actions inv-card-actions compact">
          <button type="submit" class="primary" data-action="suggest-grams-save"
            data-suggest-action="${action}" data-idx="${idx}" data-payload="${payload}">Save</button>
          <button type="button" data-action="suggest-grams-cancel">Cancel</button>
        </div>
      </form>`;
    host.replaceWith(wrap.firstElementChild);
    const input = slide.querySelector("[data-grams-field=serving_g]");
    if (input) input.focus();
    return true;
  }

  async function persistInventorySuggestion(body, suggestAction, setGrams) {
    const name = (body && body.name) || "";
    if (setGrams && suggestAction === "restock" && body.id) {
      const res = await fetch("/api/inventory/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, stock: "in", in_stock: true }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        const res2 = await fetch("/api/inventory/add", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data2 = await res2.json().catch(() => ({}));
        if (!res2.ok || !data2.ok) throw new Error(data2.error || data.error || res.status);
        applyInventoryUpdate(data2.inventory);
      } else {
        applyInventoryUpdate(data.inventory);
      }
      showAlert(`Restocked ${name || body.id}`, "ok");
      return;
    }
    if (suggestAction === "restock" && body.id) {
      const res = await fetch("/api/inventory/stock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: body.id, stock: "in", in_stock: true }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        const res2 = await fetch("/api/inventory/add", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data2 = await res2.json().catch(() => ({}));
        if (!res2.ok || !data2.ok) throw new Error(data2.error || data.error || res.status);
        applyInventoryUpdate(data2.inventory);
      } else {
        applyInventoryUpdate(data.inventory);
      }
      showAlert(`Restocked ${name || body.id}`, "ok");
      return;
    }
    const res = await fetch("/api/inventory/add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
    applyInventoryUpdate(data.inventory);
    showAlert(`Added ${name || body.id} to inventory`, "ok");
  }

  function bindRecipesOnce() {
    if (document.documentElement.dataset.recipesBound === "1") return;
    document.documentElement.dataset.recipesBound = "1";
    document.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-action") || "";
      if (action === "recipe-add-ing" || btn.id === "recipe-add-ing") {
        ev.preventDefault();
        addRecipeIngRow();
        return;
      }
      if (btn.id === "recipe-form-reset") {
        ev.preventDefault();
        resetRecipeForm();
        return;
      }
      if (!action.startsWith("recipe-")) return;
      ev.preventDefault();
      const id = (btn.getAttribute("data-id") || "").trim();
      try {
        if (action === "recipe-drop-ing") {
          const row = btn.closest(".recipe-ing-row");
          if (row && row.parentNode) row.parentNode.removeChild(row);
          return;
        }
        if (action === "recipe-close") {
          renderRecipeDetail(null);
          return;
        }
        if (action === "recipe-open") {
          const rec = recipeById(id);
          if (rec) {
            renderRecipeDetail(rec);
            goMobileTab("kitchen");
          }
          return;
        }
        if (action === "recipe-edit") {
          const rec = recipeById(id);
          if (rec) fillRecipeForm(rec);
          return;
        }
        if (action === "recipe-delete") {
          const res = await fetch("/api/recipes/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
          const store = state && state.nutrition_store;
          if (store && Array.isArray(store.recipes)) {
            store.recipes = store.recipes.filter((r) => String(r.id) !== id);
          }
          renderRecipes(store);
          renderRecipeDetail(null);
          showAlert("Recipe deleted", "ok");
          return;
        }
        if (action === "recipe-log") {
          const nEl = $("recipe-log-n");
          const fromBtn = btn.getAttribute("data-servings");
          const servings = Number(fromBtn || (nEl && nEl.value) || 1);
          const res = await fetch("/api/recipes/log", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ recipe_id: id, servings }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
          const rec = recipeById(id);
          const dish = (rec && rec.name) || "this dish";
          showAlert(`Ate ${servings} serving${servings === 1 ? "" : "s"} of ${dish}`, "ok");
          try {
            await loadDashboard();
          } catch (_) {
            /* optional */
          }
          return;
        }
        if (action === "recipe-swap") {
          const store = state && state.nutrition_store;
          const plan = (store && store.meal_plan) || {};
          const slot = Number(btn.getAttribute("data-slot") || 0);
          const res = await fetch("/api/meal-plan/swap", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              slot,
              recipe_id: id,
              meals: plan.meals || [],
              targets: (store && store.targets) || {},
              consumed: (store && store.today_consumed) || {},
            }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
          if (store) store.meal_plan = data.plan;
          renderMealPlan(data.plan);
          showAlert("Swapped meal", "ok");
          return;
        }
        if (action === "recipe-batch") {
          const servings = Number(btn.getAttribute("data-servings") || 1);
          const res = await fetch("/api/recipes/batch", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ recipe_id: id, servings }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
          if (data.inventory) applyInventoryUpdate(data.inventory);
          showAlert("Cooked a batch", "ok");
          return;
        }
        if (action === "recipe-grocery-tasks") {
          const store = state && state.nutrition_store;
          const plan = (store && store.meal_plan) || {};
          const res = await fetch("/api/meal-plan/grocery", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              create_tasks: true,
              meals: plan.meals || [],
            }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok || !data.tasks_saved) {
            throw new Error(data.error || `HTTP ${res.status}`);
          }
          showAlert("Shopping tasks saved", "ok");
          return;
        }
      } catch (err) {
        showAlert(err.message || String(err), "err");
      }
    });
    if ($("recipe-form")) {
      $("recipe-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const body = collectRecipeForm();
        const st = $("recipe-form-status");
        if (!body.name) {
          if (st) st.textContent = "Name required";
          return;
        }
        if (!body.instructions.length && body.source !== "coach") {
          if (st) st.textContent = "Add a method — a recipe is a dish, not a pile of ingredients";
          return;
        }
        if (!body.ingredients.length) {
          if (st) st.textContent = "Add at least one ingredient with grams";
          return;
        }
        try {
          const res = await fetch("/api/recipes", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) throw new Error(data.error || `HTTP ${res.status}`);
          const store = state && state.nutrition_store;
          if (store) {
            const list = Array.isArray(store.recipes) ? store.recipes.slice() : [];
            const idx = list.findIndex((r) => r.id === data.recipe.id);
            if (idx >= 0) list[idx] = data.recipe;
            else list.unshift(data.recipe);
            store.recipes = list;
            applyRecipesUpdate(list);
            renderRecipeDetail(data.recipe);
          }
          resetRecipeForm();
          if (st) st.textContent = "Saved";
          showAlert(`Saved ${data.recipe.name}`, "ok");
        } catch (err) {
          if (st) st.textContent = err.message || String(err);
          showAlert(err.message || String(err), "err");
        }
      });
    }
    if ($("recipe-add-ing")) {
      $("recipe-add-ing").addEventListener("click", (ev) => {
        ev.preventDefault();
        addRecipeIngRow();
      });
    }
    if ($("recipe-source")) {
      $("recipe-source").addEventListener("change", syncRecipeMethodRequired);
    }
    ["recipe-filter-slot", "recipe-filter-cuisine"].forEach((fid) => {
      const el = $(fid);
      if (!el || el.dataset.bound === "1") return;
      el.dataset.bound = "1";
      el.addEventListener("change", () => {
        const store = state && state.nutrition_store;
        if (store) renderRecipes(store);
      });
    });
    syncRecipeMethodRequired();
  }

  /** One delegated listener — survives re-renders and avoids dead buttons. */
  function bindInventoryListOnce() {
    // Cover inventory + meal plan so shared carousel arrows work in both columns
    const root = $("inventory-section") || $("inventory-card") || document;
    if (root.dataset && root.dataset.invBound === "1") return;
    if (root.dataset) root.dataset.invBound = "1";
    root.addEventListener("keydown", (ev) => {
      if (ev.key !== "Escape") return;
      if (!inventoryEditId) return;
      ev.preventDefault();
      cancelInventoryEdit();
    });
    root.addEventListener("submit", (ev) => {
      const gramsForm = ev.target.closest && ev.target.closest(".inv-grams-form");
      if (gramsForm && root.contains(gramsForm)) {
        ev.preventDefault();
        const saveBtn = gramsForm.querySelector('[data-action="suggest-grams-save"]');
        if (saveBtn) saveBtn.click();
        return;
      }
      const form = ev.target.closest && ev.target.closest(".inv-edit-form");
      if (!form || !root.contains(form)) return;
      ev.preventDefault();
      const saveBtn = form.querySelector('[data-action="edit-save"]');
      if (saveBtn) saveBtn.click();
    });
    root.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("button[data-action]");
      if (!btn || !root.contains(btn)) return;
      const action = btn.getAttribute("data-action");

      // Carousel navigation — horizontal (pantry/items) or vertical (planned meals)
      if (action === "carousel-nav") {
        ev.preventDefault();
        ev.stopPropagation();
        const cid = btn.getAttribute("data-carousel");
        const dir = Number(btn.getAttribute("data-dir") || 1);
        const scroller = cid ? document.getElementById(cid) : null;
        if (scroller) {
          const axis =
            btn.getAttribute("data-axis") ||
            scroller.getAttribute("data-axis") ||
            "x";
          if (axis === "y") {
            const step = Math.max(120, Math.floor(scroller.clientHeight * 0.92));
            scroller.scrollBy({ top: dir * step, behavior: "smooth" });
          } else {
            const step = Math.max(180, Math.floor(scroller.clientWidth * 0.85));
            scroller.scrollBy({ left: dir * step, behavior: "smooth" });
          }
        }
        return;
      }

      // Inventory actions only on inventory card
      const invCard = $("inventory-card");
      if (invCard && !invCard.contains(btn)) return;

      ev.preventDefault();
      ev.stopPropagation();
      const id = (btn.getAttribute("data-id") || "").trim();
      const name = (btn.getAttribute("data-name") || "").trim();
      if (action === "edit") {
        if (!id) {
          showAlert("Edit failed: missing ingredient id", "err");
          return;
        }
        inventoryEditId = id;
        renderInventory(state && state.nutrition_store);
        const card = Array.from(root.querySelectorAll(".inv-card.editing")).find(
          (el) => el.getAttribute("data-ing-id") === id
        );
        const first = card && card.querySelector("[data-edit-field=name]");
        if (first) first.focus();
        return;
      }
      if (action === "edit-cancel") {
        cancelInventoryEdit();
        return;
      }
      if (action === "suggest-dismiss") {
        dropAppliedSuggestion(Number(btn.getAttribute("data-idx")));
        return;
      }
      if (action === "suggest-remove-dismiss") {
        if (state && state.nutrition_store && state.nutrition_store.inventory_removals) {
          const rem = state.nutrition_store.inventory_removals;
          const idx = Number(btn.getAttribute("data-idx"));
          if (Array.isArray(rem.suggestions) && !Number.isNaN(idx)) {
            rem.suggestions = rem.suggestions.filter((_, i) => i !== idx);
            rem.count = rem.suggestions.length;
          }
          renderInventoryRemovals(state.nutrition_store);
        }
        return;
      }
      btn.disabled = true;
      try {
        if (action === "suggest-remove") {
          const res = await fetch("/api/inventory/remove", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id, name }),
          });
          const data = await res.json().catch(() => ({}));
          if (res.status === 409 || data.error === "ingredient_in_use") {
            const names = (data.recipes || []).map((r) => r.name || r.id).filter(Boolean);
            throw new Error(
              names.length
                ? `Used by recipes: ${names.join(", ")}. Edit/delete those first.`
                : data.message || "Ingredient is used by a recipe"
            );
          }
          if (!res.ok || !data.ok) {
            throw new Error(data.error || `HTTP ${res.status}`);
          }
          applyInventoryUpdate(data.inventory);
          showAlert(`Removed ${name || id} from inventory`, "ok");
          if (state && state.nutrition_store && state.nutrition_store.inventory_removals) {
            const rem = state.nutrition_store.inventory_removals;
            const idx = Number(btn.getAttribute("data-idx"));
            if (Array.isArray(rem.suggestions) && !Number.isNaN(idx)) {
              rem.suggestions = rem.suggestions.filter((_, i) => i !== idx);
              rem.count = rem.suggestions.length;
            }
            renderInventoryRemovals(state.nutrition_store);
          }
          try {
            await generatePlan();
          } catch (_) {
            /* optional */
          }
          return;
        }
        if (action === "suggest-grams-cancel") {
          btn.disabled = false;
          if (state) renderInventorySuggestions(state.nutrition_store);
          return;
        }
        if (action === "suggest-grams-save") {
          const form = btn.closest(".inv-grams-form");
          const gramsEl = form && form.querySelector("[data-grams-field=serving_g]");
          const grams = gramsEl ? Number(String(gramsEl.value || "").trim()) : NaN;
          const payloadRaw = btn.getAttribute("data-payload") || "{}";
          let body;
          try {
            body = JSON.parse(decodeURIComponent(payloadRaw));
          } catch (_) {
            throw new Error("bad suggestion payload");
          }
          if (Number.isFinite(grams) && grams > 0) {
            body.serving_g = grams;
          } else if (servingGramsRequired(body)) {
            if (gramsEl) gramsEl.focus();
            throw new Error(servingGramsPrompt(body));
          }
          const suggestAction = btn.getAttribute("data-suggest-action") || "add";
          await persistInventorySuggestion(body, suggestAction, true);
          dropAppliedSuggestion(Number(btn.getAttribute("data-idx")));
          try {
            await generatePlan();
          } catch (_) {
            /* optional */
          }
          return;
        }
        if (action === "suggest-apply") {
          const payloadRaw = btn.getAttribute("data-payload") || "{}";
          let body;
          try {
            body = JSON.parse(decodeURIComponent(payloadRaw));
          } catch (_) {
            throw new Error("bad suggestion payload");
          }
          const suggestAction = btn.getAttribute("data-suggest-action") || "add";
          if (servingGramsRequired(body)) {
            btn.disabled = false;
            const slide = btn.closest(".inv-slide") || btn.closest(".inv-card");
            showSuggestionGramsPrompt(
              slide,
              body,
              suggestAction,
              Number(btn.getAttribute("data-idx"))
            );
            showAlert(servingGramsPrompt(body), "warn");
            return;
          }
          await persistInventorySuggestion(body, suggestAction, false);
          dropAppliedSuggestion(Number(btn.getAttribute("data-idx")));
          try {
            await generatePlan();
          } catch (_) {
            /* optional */
          }
          return;
        }
        if (action === "edit-save") {
          const card = btn.closest(".inv-card");
          const body = collectInventoryEdit(card);
          if (!body.id) {
            throw new Error("missing ingredient id");
          }
          if (!body.name) {
            throw new Error("ingredient name required");
          }
          const gramsErr = assertServingGramsOrExplain(body);
          if (gramsErr) {
            const gramsInput = card && card.querySelector('[data-edit-field="serving_g"]');
            if (gramsInput) gramsInput.focus();
            throw new Error(gramsErr);
          }
          const res = await fetch("/api/inventory/update", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) {
            throw new Error(data.error || `HTTP ${res.status}`);
          }
          inventoryEditId = null;
          applyInventoryUpdate(data.inventory);
          showAlert(`Updated ${body.name}`, "ok");
          try {
            await generatePlan();
          } catch (_) {
            /* optional */
          }
          return;
        }
        if (!id && !name) {
          showAlert("Action failed: missing ingredient id", "err");
          return;
        }
        if (action === "remove") {
          const res = await fetch("/api/inventory/remove", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id, name }),
          });
          const data = await res.json().catch(() => ({}));
          if (res.status === 409 || data.error === "ingredient_in_use") {
            const names = (data.recipes || []).map((r) => r.name || r.id).filter(Boolean);
            throw new Error(
              names.length
                ? `Used by recipes: ${names.join(", ")}. Edit/delete those first.`
                : data.message || "Ingredient is used by a recipe"
            );
          }
          if (!res.ok || !data.ok) {
            throw new Error(data.error || `HTTP ${res.status}`);
          }
          applyInventoryUpdate(data.inventory);
          showAlert(`Removed ${name || id}`, "ok");
          try {
            await generatePlan();
          } catch (_) {
            /* optional */
          }
        } else if (action === "stock") {
          const stock = String(btn.getAttribute("data-stock") || "").toLowerCase();
          if (!(stock === "in" || stock === "low" || stock === "out")) {
            throw new Error("stock must be in, low, or out");
          }
          if (btn.classList.contains("on")) {
            btn.disabled = false;
            return;
          }
          const res = await fetch("/api/inventory/stock", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id, stock }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || !data.ok) {
            throw new Error(data.error || `HTTP ${res.status}`);
          }
          applyInventoryUpdate(data.inventory);
          const label = stock === "in" ? "in stock" : stock === "low" ? "low" : "out of stock";
          showAlert(`Marked ${name || id} ${label}`, "ok");
          try {
            await generatePlan();
          } catch (_) {
            /* optional */
          }
        }
      } catch (e) {
        showAlert(`Inventory action failed: ${e.message}`, "err");
        btn.disabled = false;
      }
    });
  }

  /** Finite gram amount, or null when the field is missing or not a number.
   *  Explicit 0 is present. Blank strings and non-numeric text are not.
   */
  function macroGram(value) {
    if (value == null || typeof value === "boolean") return null;
    if (typeof value === "string" && value.trim() === "") return null;
    const n = Number(value);
    if (!Number.isFinite(n)) return null;
    return n;
  }

  /**
   * Calorie share of protein / carbs / fat. One rounding order for the today
   * tile and the Trends chart: Math.round((grams * kcal * 1000) / total) / 10.
   * Any missing or non-numeric macro abstains (all three shares null).
   * A zero-calorie day (all numeric, total kcal <= 0) also abstains.
   */
  function macroCalPct(protein_g, carbs_g, fat_g) {
    const p = macroGram(protein_g);
    const c = macroGram(carbs_g);
    const f = macroGram(fat_g);
    if (p == null || c == null || f == null) return { p: null, c: null, f: null };
    const tot = p * 4 + c * 4 + f * 9;
    if (!(tot > 0)) return { p: null, c: null, f: null };
    return {
      p: Math.round((p * 4 * 1000) / tot) / 10,
      c: Math.round((c * 4 * 1000) / tot) / 10,
      f: Math.round((f * 9 * 1000) / tot) / 10,
    };
  }

  /**
   * Macro calorie-share band: ±5 percentage points around target share.
   * (e.g. target 40.3% → in range 35.3–45.3%. Relative ±5% of 40.3 would be
   * a ~2pp band and is too tight for daily noise.)
   */
  function macroTargetBandClass(value, target) {
    const v = Number(value);
    const t = Number(target);
    if (value == null || target == null || Number.isNaN(v) || Number.isNaN(t) || t <= 0) {
      return "";
    }
    const lo = t - 5;
    const hi = t + 5;
    return v >= lo && v <= hi ? "chip-in-range" : "chip-out-of-range";
  }

  function targetPct(consumed, target) {
    const t = Number(target) || 0;
    if (t <= 0) return null;
    return Math.min(999, Math.round(((Number(consumed) || 0) * 1000) / t) / 10);
  }

  function macroChip(kind, label, grams, calPct) {
    const pct =
      calPct != null && !Number.isNaN(calPct) ? ` · ${calPct}%` : "";
    return `<div class="macro-chip macro-${kind}">
      <span class="macro-chip-label">${label}</span>
      <span class="macro-chip-value">${fmtNum(grams)} g<span class="macro-chip-pct">${pct}</span></span>
    </div>`;
  }

  /**
   * Intake number for a pace / on-pace / ahead / behind row.
   * Prefers ``pace.consumed`` (calendar-day intake, same as Logged today).
   */
  function paceRowIntake(pace, civilFallback) {
    if (pace && (pace.status === "no_data" || pace.status === "no_target")) {
      if (pace.consumed == null || pace.consumed === "") return null;
    }
    if (pace && pace.consumed != null && pace.consumed !== "") {
      const n = Number(pace.consumed);
      if (!Number.isNaN(n)) return n;
    }
    return civilFallback;
  }

  function loggedTodayCalendarLabel() {
    return "logged this calendar day";
  }

  /** Compact calendar-day totals. Only keys present on ``civil`` — never invented. */
  function formatLoggedTodayCalendarLine(civil) {
    if (!civil || typeof civil !== "object") return "";
    const bits = [];
    if (civil.calories != null && civil.calories !== "")
      bits.push(`${fmtNum(civil.calories)} kcal`);
    if (civil.protein_g != null && civil.protein_g !== "")
      bits.push(`${fmtNum(civil.protein_g)}g P`);
    if (civil.carbs_g != null && civil.carbs_g !== "")
      bits.push(`${fmtNum(civil.carbs_g)}g C`);
    if (civil.fat_g != null && civil.fat_g !== "")
      bits.push(`${fmtNum(civil.fat_g)}g F`);
    if (!bits.length) return "";
    return `Logged this calendar day: ${bits.join(" · ")}`;
  }

  /**
   * Today "Today so far" row: calendar-day intake + pace-relative center bar.
   * pace = server pace_vs_expected payload (band green|yellow|red, side, bar_pct).
   * Center = on pace for this time in the fixed 7:00 AM–11:00 PM window.
   * Before 7:00 AM (status "start", band muted) there is no ahead/behind call.
   * Totals are the calendar day (midnight → now).
   */
  function progressRow(label, consumed, target, kind, pace) {
    const micro = kind === "fiber" || kind === "sugar" || kind === "sodium";
    if (micro) {
      const paceT = pace && pace.status !== "no_target" ? pace.target : null;
      const applied =
        target != null && target !== "" && !Number.isNaN(Number(target))
          ? Number(target)
          : null;
      const resolved =
        applied != null && applied > 0
          ? applied
          : paceT != null && Number(paceT) > 0
            ? Number(paceT)
            : null;
      if (resolved == null) return "";
      target = resolved;
    }
    const intake = paceRowIntake(pace, consumed);
    const pct = targetPct(intake, target);
    const p = pace || null;
    const band = (p && p.band) || (pct != null && pct > 120 ? "red" : pct != null && pct > 105 ? "yellow" : "green");
    const side = (p && p.side) || "on";
    const barPct = Math.max(0, Math.min(100, Number(p && p.bar_pct) || 0));
    const halfW = barPct * 0.5;
    const leftW = side === "behind" ? halfW : 0;
    const rightW = side === "ahead" ? halfW : 0;
    const unit =
      kind === "cals" || kind === "calories"
        ? "kcal"
        : kind === "sodium"
          ? "mg"
          : "g";
    const paced = p && p.paced_expected != null ? fmtNum(p.paced_expected) : "—";
    let paceHint = "";
    let paceTitle = (p && p.summary) || `${label} vs pace`;
    if (
      p &&
      p.status !== "no_target" &&
      p.status !== "no_data" &&
      p.band !== "muted" &&
      p.paced_expected != null
    ) {
      // pace now = expected by this time in the 7:00 AM–11:00 PM window
      // signed delta = consumed − expected (positive = ahead of pace)
      const d = Number(p.delta_vs_pace);
      const dTxt = Number.isFinite(d)
        ? d > 0
          ? `+${fmtNum(d)}`
          : fmtNum(d)
        : "";
      const rel =
        side === "ahead" ? "ahead" : side === "behind" ? "behind" : "on pace";
      paceHint = dTxt
        ? ` · pace now ${paced}${unit} · <span class="pace-delta">${dTxt} ${rel}</span>`
        : ` · pace now ${paced}${unit}`;
      paceTitle = `Pace now ${paced} ${unit} = day target × fraction of the 7:00 AM–11:00 PM window elapsed. ${
        dTxt ? `${dTxt} ${unit} = intake minus that expected (${rel}).` : "On pace."
      }`;
    }
    const windowNotOpen = !!(p && p.status === "start" && p.window_state === "before");
    const paceAria = windowNotOpen
      ? `${label}, window not open`
      : `${label} pace ${side} ${band}`;
    return `<div class="macro-progress-row">
      <div class="macro-progress-meta">
        <span class="macro-progress-label">${label}</span>
        <span class="macro-progress-nums">${fmtNum(intake)} / ${fmtNum(target)}${
      pct != null ? ` · <strong>${pct}%</strong> target hit` : ""
    }${paceHint}</span>
      </div>
      <div class="macro-pace-track band-${band}" role="img" aria-label="${paceAria}" title="${paceTitle.replace(
      /"/g,
      "&quot;"
    )}">
        <div class="macro-pace-mid" aria-hidden="true"></div>
        <div class="macro-pace-fill macro-pace-left band-${band}" style="width:${leftW}%"></div>
        <div class="macro-pace-fill macro-pace-right band-${band}" style="width:${rightW}%"></div>
        <div class="macro-pace-labels" aria-hidden="true">
          <span>behind</span><span>on pace</span><span>ahead</span>
        </div>
      </div>
    </div>`;
  }

  function fillMacroSplit(el, todayVal, targetVal, unit, todayPct, targetPct, opts) {
    if (!el) return;
    const o = opts || {};
    const pctSuffix = o.pctSuffix || "";
    const hasToday = todayVal != null && !Number.isNaN(Number(todayVal));
    const hasTarget = targetVal != null && !Number.isNaN(Number(targetVal));
    // t = logged, g = target (same names as the previous split helper).
    const t = hasToday ? Number(todayVal) : null;
    const g = hasTarget ? Number(targetVal) : null;
    const unitSuf = unit ? ` ${unit}` : "";
    const id = el.id || "";
    const kind =
      id === "stat-calories"
        ? "cals"
        : id === "stat-carbs"
          ? "carbs"
          : id === "stat-protein"
            ? "protein"
            : id === "stat-fiber"
              ? "fiber"
              : id === "stat-sugar"
                ? "sugar"
                : "fat";
    const name =
      kind === "cals"
        ? "Calories"
        : kind === "carbs"
          ? "Carbs"
          : kind === "protein"
            ? "Protein"
            : kind === "fiber"
              ? "Fiber"
              : kind === "sugar"
                ? "Sugar"
                : "Fat";
    const unitWord = unit === "g" ? " grams" : "";
    const pctOk = (pct) => pct != null && !Number.isNaN(Number(pct));
    // Calories: target-hit %. Protein / carbs / fat: logged share vs target share.
    let shareHtml = "";
    if (pctSuffix && pctOk(todayPct)) {
      shareHtml = `<div class="bar-share">${todayPct}%${pctSuffix}</div>`;
    } else if (pctOk(todayPct) && pctOk(targetPct)) {
      shareHtml = `<div class="bar-share">${todayPct}% vs ${targetPct}% kcal</div>`;
    } else if (pctOk(todayPct)) {
      shareHtml = `<div class="bar-share">${todayPct}% kcal</div>`;
    }
    let amtHtml = `<span class="bar-logged">—</span>`;
    if (hasToday && hasTarget) {
      amtHtml = `<span class="bar-logged">${fmtNum(t)}</span><span class="bar-unit"> / ${fmtNum(g)}${unitSuf}</span>`;
    } else if (hasToday) {
      amtHtml = `<span class="bar-logged">${fmtNum(t)}${unitSuf}</span><span class="bar-unit"> / —</span>`;
    } else if (hasTarget) {
      amtHtml = `<span class="bar-logged">—</span><span class="bar-unit"> / ${fmtNum(g)}${unitSuf}</span>`;
    }
    let deltaHtml = "";
    let barHtml = `<div class="macro-progress-track" aria-hidden="true"></div>`;
    if (t != null && g != null && g > 0) {
      const left = g - t;
      const onTarget = Math.abs(left) < 0.05;
      const ratio = g > 0 && t != null ? t / g : 0;
      let widthPct = Math.max(0, Math.min(100, ratio * 100));
      const isOver = t != null && g > 0 && t - g > 0.05;
      if (onTarget) widthPct = 100;
      const widthCss = String(Math.round(widthPct * 10) / 10);
      if (onTarget) {
        deltaHtml = `<div class="macro-split-delta">on target</div>`;
      } else if (left > 0) {
        deltaHtml = `<div class="macro-split-delta under">${fmtNum(left)}${unitSuf} left</div>`;
      } else {
        deltaHtml = `<div class="macro-split-delta over">+${fmtNum(-left)}${unitSuf} over <span class="over-pill">Over</span></div>`;
      }
      const overClass = isOver ? " is-over" : "";
      const ariaNow = Number.isInteger(t) ? String(t) : String(Math.round(t * 1000) / 1000);
      const ariaMax = Number.isInteger(g) ? String(g) : String(Math.round(g * 1000) / 1000);
      let aria = `${name} ${fmtNum(t)} of ${fmtNum(g)}${unitWord}`;
      if (isOver) aria += `, ${fmtNum(t - g)}${unitWord} over`;
      barHtml = `<div class="macro-progress-track${overClass}" role="progressbar" aria-valuenow="${ariaNow}" aria-valuemin="0" aria-valuemax="${ariaMax}" aria-label="${aria}">
        <div class="macro-progress-fill macro-${kind}${overClass}" style="width:${widthCss}%"></div>
      </div>`;
    }
    el.innerHTML = `
      <div class="bar-head">
        <div class="bar-amt">${amtHtml}</div>
        ${shareHtml}
      </div>
      ${barHtml}
      ${deltaHtml}`;
  }

  function renderNutritionStatTiles(store) {
    const t = (store && store.targets) || {};
    const c = (store && store.today_consumed) || {};
    // Calorie share % of total macro kcal (same basis as macro chips / chart)
    const soFarPct = macroCalPct(c.protein_g, c.carbs_g, c.fat_g);
    const tgtPct = macroCalPct(t.protein_g, t.carbs_g, t.fat_g);
    // Calories tile: show % of daily calorie target on Today side.
    // Fill order matches the DOM: Calories, Carbs, Protein, Fat.
    const calHit = targetPct(c.calories, t.calories);
    fillMacroSplit($("stat-calories"), c.calories, t.calories, "", calHit, null, {
      pctSuffix: " target hit",
    });
    fillMacroSplit(
      $("stat-carbs"),
      c.carbs_g,
      t.carbs_g,
      "g",
      soFarPct.c,
      tgtPct.c
    );
    fillMacroSplit(
      $("stat-protein"),
      c.protein_g,
      t.protein_g,
      "g",
      soFarPct.p,
      tgtPct.p
    );
    fillMacroSplit($("stat-fat"), c.fat_g, t.fat_g, "g", soFarPct.f, tgtPct.f);
    const fiberTarget = t.fiber_g != null && t.fiber_g !== "" ? t.fiber_g : 35;
    const sugarTarget = t.sugar_g != null && t.sugar_g !== "" ? t.sugar_g : 50;
    const fiberLogged = c.fiber_g != null ? c.fiber_g : (c.micros && c.micros.fiber_g);
    const sugarLogged = c.sugar_g != null ? c.sugar_g : (c.micros && c.micros.sugar_g);
    fillMacroSplit($("stat-fiber"), fiberLogged, fiberTarget, "g", null, null);
    fillMacroSplit($("stat-sugar"), sugarLogged, sugarTarget, "g", null, null);
    const fiberPartial = !!(c.fiber_partial || (c.micros && c.micros.fiber_partial));
    const sugarPartial = !!(c.sugar_partial || (c.micros && c.micros.sugar_partial));
    if (fiberPartial && $("stat-fiber")) {
      $("stat-fiber").insertAdjacentHTML("beforeend", '<div class="macro-split-delta under">partial</div>');
    }
    if (sugarPartial && $("stat-sugar")) {
      $("stat-sugar").insertAdjacentHTML("beforeend", '<div class="macro-split-delta under">partial</div>');
    }
    updateMacroStrip(c, t, state && state.recovery);
    renderNutritionMicros(store);
  }

  function renderNutritionMicros(store) {
    const el = $("nutrition-micros");
    if (!el) return;
    const m = microsFromStore(store);
    const t = (store && store.targets) || {};
    const chips = [
      m.fiber_g != null
        ? microChipHtml("Fiber", "fiber", "g", m.fiber_g, t.fiber_g)
        : "",
      m.sugar_g != null
        ? microChipHtml("Sugar", "sugar", "g", m.sugar_g, t.sugar_g)
        : "",
      m.sodium_mg != null || m.sodium_g != null
        ? microChipHtml(
            "Sodium",
            "sodium",
            "mg",
            m.sodium_mg != null ? m.sodium_mg : m.sodium_g * 1000,
            t.sodium_mg
          )
        : "",
    ].filter(Boolean);
    if (!chips.length) {
      el.hidden = true;
      el.innerHTML = "";
      return;
    }
    el.hidden = false;
    el.innerHTML = `<details class="micros-details">
      <summary>Fiber · Sodium · Sugar</summary>
      <div class="micro-chip-row">${chips.join("")}</div>
      <p class="muted micros-hint">Logged today vs target. Only nutrients already on the meal or day log. Missing keys are omitted — never invented.</p>
    </details>`;
  }

  function fmtNumShort(n) {
    if (n == null || n === "" || Number.isNaN(Number(n))) return "—";
    const x = Number(n);
    return Number.isInteger(x) ? String(x) : x.toFixed(0);
  }

  /** Sticky macro strip removed (product: eyesore / low value). Keep no-op for callers. */
  function updateMacroStrip(_consumed, _targets, _recovery) {
    /* intentionally empty */
  }

  function syncMacroStripVisibility() {
    /* strip removed */
  }

  function fmtBarWhen(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso).slice(11, 16) || "—";
      return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch (_) {
      return "—";
    }
  }

  /** Weekly coach section: counted-week gate, averages, protein gap, TDEE, one steps-first advisory. */
  function coachWeeklyLines(weekly) {
    if (!weekly) return [];
    const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString());
    const wow = (n) => (n == null ? "" : ` (${n > 0 ? "+" : ""}${Number(n).toLocaleString()} WoW)`);
    const lines = [];
    if (weekly.status !== "ready") {
      lines.push(weekly.text || "Weekly data building");
    }
    const a = weekly.averages || {};
    const dl = weekly.days_logged || {};
    const cal = a.calories || {};
    const st = a.steps || {};
    const bw = a.bodyweight || {};
    lines.push(
      `Week ${weekly.week && weekly.week.start ? weekly.week.start : "—"}: ` +
        `${fmt(cal.avg)} kcal${wow(cal.wow)} · ${fmt(st.avg)} steps${wow(st.wow)} · ${fmt(bw.avg)} lb${wow(bw.wow)}`
    );
    lines.push(
      `Logged ${dl.weigh_ins || "0/7"} weigh-ins, ${dl.food || "0/7"} food · ` +
        `${weekly.counted ? "counted" : "not counted"}` +
        (weekly.noise && weekly.noise.length ? ` · noise: ${weekly.noise.join(", ")}` : "")
    );
    if (weekly.tdee) {
      lines.push(`TDEE ~${fmt(weekly.tdee.tdee)} ± 150 (${weekly.tdee.weeks_used} wk)`);
    }
    if (weekly.protein_chip && weekly.protein_chip.show) {
      lines.push(`Protein gap: ${weekly.protein_chip.days_under_170g} days under 170 g`);
    }
    const adv = weekly.advisory || {};
    if (adv.detail && weekly.status === "ready") lines.push(adv.detail);
    return lines;
  }

  function renderCoachWeekly(weekly) {
    const box = $("coach-weekly");
    if (!box) return;
    box.replaceChildren();
    const lines = coachWeeklyLines(weekly);
    box.hidden = !lines.length;
    lines.forEach((text) => {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = text;
      box.appendChild(p);
    });
  }

  function bfPhaseLabel(bf) {
    if (!bf) return "";
    if (bf.phase_label) return String(bf.phase_label);
    return bf.phase === "bulk" ? "BULK" : "CUT";
  }

  function bfMedianText(value) {
    const n = Number(value);
    if (value == null || !Number.isFinite(n)) return "—";
    return n.toFixed(1);
  }

  /** N/12 of the last 14 counted days. A miss is not a reset. ≤7.5% in a cut, ≥12.5% in a bulk. */
  function bfCountText(bf) {
    const hits = Number(bf && bf.hits);
    const n = Number.isFinite(hits) && hits > 0 ? Math.floor(hits) : 0;
    const need = Number(bf && bf.hits_needed) || 12;
    return `${n}/${need} of last 14 counted days`;
  }

  function renderBfBanners(bf) {
    const banner = bf && bf.banner && bf.banner.show ? bf.banner : null;
    const text = banner && banner.text ? String(banner.text) : "";
    ["bf-phase-banner", "bf-phase-banner-coach"].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.replaceChildren();
      if (!text) {
        el.hidden = true;
        return;
      }
      el.hidden = false;
      el.className = "phase-baro-banner phase-baro-alert";
      const span = document.createElement("span");
      span.className = "phase-baro-why";
      span.textContent = text;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "phase-baro-btn";
      btn.textContent = "Dismiss";
      btn.addEventListener("click", () => dismissBfPhaseBanner());
      el.appendChild(span);
      el.appendChild(btn);
    });
  }

  async function dismissBfPhaseBanner() {
    try {
      const res = await fetch("/api/phase-barometer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "dismiss_bf_banner" }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      showAlert("Phase switch banner dismissed", "ok");
      await loadDashboard();
    } catch (e) {
      showAlert(`Phase switch: ${e.message}`, "err");
    }
  }

  function renderBfPhase(bf, phaseCheck) {
    // FF-4: one line (same block as the Trends Phase check card) replaces the
    // old avg / threshold / streak / 14-day median / thin lines.
    const line = $("coach-bf-line");
    const last = $("coach-bf-last");
    const proposal = $("coach-bf-proposal");
    renderBfBanners(bf);
    if (!bf) {
      [line, last, proposal].forEach((el) => {
        if (!el) return;
        el.hidden = true;
        el.textContent = "";
      });
      return;
    }
    if (line) {
      const api = typeof FitDashPhaseCheck !== "undefined" ? FitDashPhaseCheck : null;
      const text = api && phaseCheck ? api.coachLine(phaseCheck) : "";
      line.hidden = !text;
      line.textContent = text;
    }
    if (last) {
      const flip = bf.last_flip;
      const text = flip && flip.date
        ? `Last flip: ${flip.phase_label || flip.phase || ""} on ${flip.date}` +
          (flip.trigger ? ` (${flip.trigger})` : "")
        : "";
      last.hidden = !text;
      last.textContent = text;
    }
    if (proposal) {
      proposal.hidden = true;
      proposal.textContent = "";
    }
  }

  function renderCoachCard(data) {
    const root = $("coach-phase-card");
    if (!root) return;
    const card = data && data.coach_card;
    if (!card) {
      root.hidden = true;
      return;
    }
    root.hidden = false;
    const pill = $("coach-phase-pill");
    if (pill) pill.textContent = card.phase_pill || "";
    renderBfPhase(card.bf_phase, card.phase_check);
    const chip = $("coach-rate-chip");
    if (chip) chip.textContent = card.rate_chip || "";
    const kcal = $("coach-kcal-indicator");
    if (kcal) {
      const ind = card.kcal_indicator || {};
      kcal.textContent = ind.text || "";
    }
    const sat = $("coach-sat-fat-chip");
    if (sat) {
      const chipData = card.sat_fat_chip;
      if (chipData && chipData.text) {
        sat.hidden = false;
        sat.textContent = chipData.text;
      } else {
        sat.hidden = true;
        sat.textContent = "";
      }
    }
    renderCoachWeekly(card.weekly);
    const staged = $("coach-staged-panel");
    if (!staged) return;
    const preview = card.staged;
    staged.replaceChildren();
    if (preview && !card.calendar_applied) {
    const label = document.createElement("p");
    label.className = "coach-staged-label";
    label.textContent = preview.label || "Steps approved and applied. Calories held at the live cut.";
    staged.appendChild(label);
    const wrap = document.createElement("div");
    wrap.className = "bm-table-wrap";
    const table = document.createElement("table");
    table.className = "bm-table";
    const head = document.createElement("tr");
    ["Phase", "Kind", "Dates", "kcal", "P/C/F", "Steps"].forEach((name) => {
      const th = document.createElement("th");
      th.textContent = name;
      head.appendChild(th);
    });
    const thead = document.createElement("thead");
    thead.appendChild(head);
    const tbody = document.createElement("tbody");
    const stepRows = Array.isArray(preview.steps) ? preview.steps : [];
    const phaseRows = stepRows.length ? [] : (preview.phases || []);
    stepRows.forEach((row) => {
      const tr = document.createElement("tr");
      ["Steps", "applied", row.from || "", "", "", row.step_target != null ? String(row.step_target) : ""].forEach((value) => {
        const td = document.createElement("td");
        td.textContent = value;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    phaseRows.forEach((p) => {
      const macros = p.macros || {};
      const steps = Array.isArray(p.steps)
        ? p.steps.map((s) => `${s.from}: ${s.step_target}`).join(", ")
        : p.steps != null
          ? String(p.steps)
          : "";
      const tr = document.createElement("tr");
      [
        p.id || "",
        p.phase || "",
        `${p.start || ""} – ${p.end || ""}`,
        p.kcal != null ? String(p.kcal) : "",
        `${macros.protein ?? ""}/${macros.carbs ?? ""}/${macros.fat ?? ""}`,
        steps,
      ].forEach((value) => {
        const td = document.createElement("td");
        td.textContent = value;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(thead);
    table.appendChild(tbody);
    wrap.appendChild(table);
    staged.appendChild(wrap);
    }
    const reminder = (preview && preview.pre_draw_reminder) || card.pre_draw_reminder;
    if (reminder && reminder.text && reminder.chip !== true) {
      const note = document.createElement("p");
      note.className = "muted";
      note.textContent = reminder.text;
      staged.appendChild(note);
    }
  }

  /**
   * Shared footer for the calendar-day pacing cards:
   * "calendar day · 50% of window · window 7:00 AM–11:00 PM ET".
   * The % appears only while the window is open or after it closes.
   */
  function calendarDayPaceBits(win) {
    const w = win || {};
    const bits = ["calendar day"];
    if (w.state !== "before" && w.fraction != null)
      bits.push(`${Math.round(Number(w.fraction) * 100)}% of window`);
    bits.push(w.label || "window 7:00 AM–11:00 PM ET");
    return bits;
  }

  /** Render hydration pacing bar (calendar day; pace window 7:00 AM–11:00 PM). */
  function renderHydrationBars(data) {
    const bars = (data && data.hydration_bars) || {};
    const pacing = bars.pacing || null;
    const fill = $("hydration-pacing-fill");
    const marker = $("hydration-pacing-marker");
    const paceSum = $("hydration-pacing-summary");
    const paceMeta = $("hydration-pacing-meta");
    if (fill && pacing) {
      const pacedStatuses = {
        on_pace: true,
        ahead: true,
        behind: true,
        start: true,
      };
      const sipAware =
        pacing.sip_aware === true ||
        (pacing.sip_aware !== false &&
          pacing.intake_source &&
          pacing.intake_source !== "none" &&
          pacedStatuses[pacing.status]);
      const rawStatus = pacing.status || "unknown";
      const status =
        sipAware && rawStatus !== "unknown" ? rawStatus : "unknown";
      const pct =
        status === "unknown"
          ? 0
          : Math.max(0, Math.min(100, Number(pacing.fill_pct) || 0));
      const exp = Math.max(0, Math.min(100, Number(pacing.expected_pct) || 0));
      fill.style.width = `${pct}%`;
      const band = status === "unknown" ? "muted" : pacing.band || "";
      fill.className = band
        ? `pace-fill band-${band} ${status}`
        : `pace-fill ${status}`;
      if (marker) marker.style.left = `${exp}%`;
      if (paceSum) {
        let sum = pacing.summary || "—";
        const consumed =
          pacing.consumed_ml != null ? pacing.consumed_ml : pacing.consumed;
        const target =
          pacing.target_ml != null ? pacing.target_ml : pacing.target;
        const paced =
          pacing.paced_budget_ml != null
            ? pacing.paced_budget_ml
            : pacing.paced_budget;
        if (status === "unknown") {
          sum =
            pacing.summary ||
            "No sip timestamps — calendar-day pace unknown.";
        } else if (status === "start" && pacing.window_state === "before") {
          // Before 7:00 AM: totals only, no ahead/behind.
          sum =
            pacing.summary ||
            `${fmtNum(consumed)} / ${fmtNum(target)} ml · window opens 7:00 AM`;
        } else if (status === "closed") {
          sum =
            pacing.summary ||
            `${fmtNum(consumed)} / ${fmtNum(target)} ml · window closed`;
        } else if (pacedStatuses[status] && target != null) {
          // Prefer concise pace-now line for the athlete glance
          const delta = Number(pacing.delta_vs_pace);
          let paceLine = `pace now ${fmtNum(paced)} ml`;
          if (Number.isFinite(delta)) {
            if (Math.abs(delta) < 1) paceLine += " · on pace";
            else if (delta > 0) paceLine += ` · +${fmtNum(delta)} ahead`;
            else paceLine += ` · ${fmtNum(delta)} behind`;
          }
          paceLine += ` · ${fmtNum(consumed)} / ${fmtNum(target)} ml day`;
          sum = paceLine;
        }
        paceSum.textContent = sum;
      }
      const win = pacing.window || bars.window || {};
      if (paceMeta) {
        const bits = calendarDayPaceBits(win);
        if (pacing.target_source === "override") {
          bits.push("target coach rule");
        } else if (pacing.target_source === "weight_35ml_kg" && pacing.weight_lbs) {
          bits.push(
            `target 35 ml/kg @ ${Number(pacing.weight_lbs).toFixed(1)} lb`
          );
        } else if (pacing.target_source === "default") {
          bits.push("target default 2500 ml");
        }
        paceMeta.textContent = bits.join(" · ");
      }
    } else if (paceSum) {
      paceSum.textContent = "Waiting for hydration data…";
      if (paceMeta) paceMeta.textContent = "";
    }
  }

  /** Render full-width calorie pacing + in/out delta from server calorie_bars. */
  function renderCalorieBars(data) {
    const bars = (data && data.calorie_bars) || {};
    const pacing = bars.pacing || null;
    const delta = bars.delta || null;

    // —— Pacing bar (above macro chips) ——
    const fill = $("calorie-pacing-fill");
    const marker = $("calorie-pacing-marker");
    const paceSum = $("calorie-pacing-summary");
    const paceMeta = $("calorie-pacing-meta");
    if (fill && pacing) {
      const pct = Math.max(0, Math.min(100, Number(pacing.fill_pct) || 0));
      const exp = Math.max(0, Math.min(100, Number(pacing.expected_pct) || 0));
      fill.style.width = `${pct}%`;
      // Prefer severity band (green/yellow/red vs pace); fall back to ahead/behind.
      const band = pacing.band || "";
      const status = pacing.status || "on_pace";
      fill.className = band
        ? `pace-fill band-${band} ${status}`
        : `pace-fill ${status}`;
      if (marker) marker.style.left = `${exp}%`;
      if (paceSum) {
        // Calendar-day intake (same total as Logged today and in-vs-out "in").
        paceSum.textContent = pacing.summary || "—";
      }
      const win = pacing.window || {};
      if (paceMeta) {
        // One total only (the summary): calendar day, % of window, window label.
        paceMeta.textContent = calendarDayPaceBits(win).join(" · ");
      }
    } else if (paceSum) {
      paceSum.textContent = "Waiting for nutrition data…";
    }

    // —— In/out delta bar (below macro chips) ——
    const left = $("calorie-delta-fill-left");
    const right = $("calorie-delta-fill-right");
    const dSum = $("calorie-delta-summary");
    const dMeta = $("calorie-delta-meta");
    const dTrack = $("calorie-delta-track");
    const applyDeltaTone = (el, color) => {
      if (!el) return;
      el.classList.remove(
        "band-green",
        "band-amber",
        "band-yellow",
        "band-red",
        "band-neutral",
        "band-muted"
      );
      let tone = String(color || "").toLowerCase();
      if (tone === "yellow") tone = "amber";
      if (tone && tone !== "muted" && tone !== "none") {
        el.classList.add(`band-${tone}`);
      }
    };
    if (left) left.style.width = "0%";
    if (right) right.style.width = "0%";
    applyDeltaTone(left, "");
    applyDeltaTone(right, "");
    if (dTrack) dTrack.removeAttribute("data-tone");
    if (delta && delta.status === "ok") {
      // bar_pct is 0–100 of the half-track; CSS widths are % of full track
      const barPct = Math.max(0, Math.min(100, Number(delta.bar_pct) || 0));
      const halfW = barPct * 0.5;
      if (delta.side === "deficit" && left) {
        left.style.width = `${halfW}%`;
      } else if (delta.side === "surplus" && right) {
        right.style.width = `${halfW}%`;
      }
      applyDeltaTone(left, delta.color);
      applyDeltaTone(right, delta.color);
      if (dTrack && delta.color) dTrack.setAttribute("data-tone", delta.color);
      if (dSum) dSum.textContent = delta.summary || "—";
      if (dMeta) {
        const bits = [
          `calendar day ${fmtNum(delta.intake)} in · out ${fmtNum(
            delta.burned
          )} · scale ±${fmtNum(delta.scale_kcal)} kcal`,
        ];
        if (delta.phase && delta.target_delta != null && delta.target_delta !== "") {
          const tgt = Number(delta.target_delta);
          const tgtLabel = Number.isFinite(tgt)
            ? `${tgt > 0 ? "+" : ""}${fmtNum(tgt)}`
            : String(delta.target_delta);
          bits.push(`phase ${delta.phase} target ${tgtLabel}`);
        }
        dMeta.textContent = bits.join(" · ");
      }
    } else if (dSum) {
      dSum.textContent =
        (delta && delta.summary) ||
        "No same-day burned calories yet — delta unavailable.";
      if (dMeta) dMeta.textContent = "";
    }
  }

  function hydrateTargetsForm(t) {
    t = t || {};
    if ($("tgt-cal")) {
      $("tgt-cal").value = t.calories ?? 2100;
      $("tgt-p").value = t.protein_g ?? 210;
      $("tgt-c").value = t.carbs_g ?? 180;
      $("tgt-f").value = t.fat_g ?? 55;
    }
    if ($("tgt-weight-goal")) {
      $("tgt-weight-goal").value =
        t.weight_goal_lbs != null && t.weight_goal_lbs !== ""
          ? t.weight_goal_lbs
          : "";
    }
    if ($("tgt-phase")) {
      $("tgt-phase").value = t.phase || "";
    }
    if ($("tgt-fiber")) {
      $("tgt-fiber").value =
        t.fiber_g != null && t.fiber_g !== "" ? t.fiber_g : "";
    }
    if ($("tgt-sugar")) {
      $("tgt-sugar").value =
        t.sugar_g != null && t.sugar_g !== "" ? t.sugar_g : "";
    }
    if ($("tgt-sodium")) {
      $("tgt-sodium").value =
        t.sodium_mg != null && t.sodium_mg !== "" ? t.sodium_mg : "";
    }
  }

  function formatCoachAppliedMessage(t) {
    t = t || {};
    const bits = [];
    if (t.calories != null && t.calories !== "") bits.push(`${t.calories} kcal`);
    if (t.protein_g != null && t.protein_g !== "") bits.push(`P${t.protein_g}`);
    if (t.carbs_g != null && t.carbs_g !== "") bits.push(`C${t.carbs_g}`);
    if (t.fat_g != null && t.fat_g !== "") bits.push(`F${t.fat_g}`);
    if (t.fiber_g != null && t.fiber_g !== "") bits.push(`fiber ${t.fiber_g}g`);
    if (t.sugar_g != null && t.sugar_g !== "") bits.push(`sugar ≤${t.sugar_g}g`);
    if (t.sodium_mg != null && t.sodium_mg !== "") bits.push(`sodium ≤${t.sodium_mg}mg`);
    const detail = bits.join(" · ");
    return detail ? `Coach targets applied: ${detail}` : "Coach targets applied";
  }

  function renderTargetsAndRemaining(store) {
    // Hydrates More → Daily targets form + optional macro pace bars under Today so far.
    // Day totals / remaining chips stay in the Today|Target tiles above (not duplicated).
    const t = (store && store.targets) || {};
    const c = (store && store.today_consumed) || {};
    const mp =
      (state && state.calorie_bars && state.calorie_bars.macro_pace) || {};
    const civil = mp.civil_day || c;
    const civilLine = formatLoggedTodayCalendarLine(civil);
    const before = mp.window_state === "before";
    const centerTxt = before
      ? "(center = on pace for this time). Window opens 7:00 AM ET — pace judgment starts then."
      : "(center = on pace for this time in the 7:00 AM–11:00 PM window).";
    hydrateTargetsForm(t);
    renderCoachTargetRec(state && state.coach);
    if ($("macro-pace-bars")) {
      $("macro-pace-bars").innerHTML = `
        <div class="macro-progress-list">
          <p class="muted macro-pace-legend" style="margin:0 0 0.35rem;font-size:0.78rem">
            Bars = <strong>calendar-day intake</strong> vs <strong>pace now</strong>
            ${centerTxt}
            Daily leftover lives in the <strong>macro tiles</strong> above.
            Green ≤5% · yellow ≤20% · red &gt;20% · protein over stays green longer.
          </p>
          ${progressRow("Calories", c.calories, t.calories, "cals", mp.calories)}
          ${progressRow("Protein", c.protein_g, t.protein_g, "protein", mp.protein_g)}
          ${progressRow("Carbs", c.carbs_g, t.carbs_g, "carbs", mp.carbs_g)}
          ${progressRow("Fat", c.fat_g, t.fat_g, "fat", mp.fat_g)}
          ${progressRow("Fiber", presentMicroVal(c, "fiber_g"), t.fiber_g, "fiber", mp.fiber_g)}
          ${progressRow("Sugar", presentMicroVal(c, "sugar_g"), t.sugar_g, "sugar", mp.sugar_g)}
          ${progressRow("Salt (sodium)", presentMicroVal(c, "sodium_mg"), t.sodium_mg, "sodium", mp.sodium_mg)}
          ${
            civilLine
              ? `<p class="muted macro-civil-day-line">${civilLine}</p>`
              : ""
          }
        </div>
        ${
          (function () {
            const line = microsLineFromStore(store);
            return line
              ? `<p class="muted today-micros-line">${line}</p>`
              : "";
          })()
        }
      `;
    }
  }

  function renderFoodLogsToday(store) {
    const box = $("food-logs-today");
    if (!box) return;
    const logs = (store && store.food_logs_today) || [];
    if (!logs.length) {
      box.innerHTML = `<p class="muted" style="margin:0;font-size:0.85rem">No meal-level food logs for today yet. Log food in Fitbit/Google Health (requires a valid Health OAuth connection).</p>`;
      return;
    }
    let slides = "";
    logs.forEach((f) => {
      const when = [f.time, f.meal_type].filter(Boolean).join(" · ");
      const serve = f.serving_label || "";
      slides += `<div class="inv-slide meal-item compact food-log-slide">
        <div class="meal-item-name">${f.name || "Food"}</div>
        <div class="meal-item-meta muted">${[when, serve].filter(Boolean).join(" · ") || "Logged meal"}</div>
        ${invMacroStrip(f, true)}
        ${invMicroStrip(f, true)}
      </div>`;
    });
    box.innerHTML = `<div class="food-logs-carousel-panel">
      <div class="macro-summary-header" style="margin-bottom:0.25rem">
        <div class="macro-summary-title" style="font-size:0.95rem">Logged today</div>
        <div class="inv-carousel-count muted">${logs.length}</div>
      </div>
      ${invCarouselShell("food-logs-carousel", slides)}
    </div>`;
  }

  function renderFoodCoach(coach, store) {
    const box = $("food-coach-commentary");
    if (!box) return;
    const fc = (coach && coach.food_commentary) || {};
    const md = fc.markdown || "";
    const working = fc.working_well || [];
    const improve = fc.can_improve || [];
    if (!md && !working.length && !improve.length) {
      box.innerHTML =
        `<p class="muted" style="margin:0">Not enough food-log detail yet for a specific assessment.</p>`;
    } else if (md && typeof marked !== "undefined" && marked.parse) {
      box.innerHTML = `<div class="ask-md">${marked.parse(md)}</div>`;
    } else {
      let html = "";
      if (working.length) {
        html += `<p class="muted" style="margin:0.25rem 0"><strong>Working well</strong></p><ul class="reasons">${working.map((x) => `<li>${x}</li>`).join("")}</ul>`;
      }
      if (improve.length) {
        html += `<p class="muted" style="margin:0.25rem 0"><strong>Can improve</strong></p><ul class="reasons">${improve.map((x) => `<li>${x}</li>`).join("")}</ul>`;
      }
      box.innerHTML = html;
    }


    const labsBox = $("labs-summary");
    if (labsBox) {
      const labs = (fc.labs || (store && store.labs)) || {};
      const panels = labs.panels || [];
      const open = `<button type="button" class="labs-jump" id="btn-labs-jump">More → Labs</button>`;
      if (labs.has_labs === false || (!panels.length && !labs.has_labs)) {
        labsBox.innerHTML = `Labs: none on file — ${open}`;
      } else if (labs.has_labs) {
        const clinical = labs.clinical_flags || [];
        const stale = labs.stale ? ` · stale (${labs.stale_days || "?"}d)` : "";
        const clin =
          clinical.length
            ? ` · clinical: ${clinical
                .map((f) => `${f.name || f.marker} ${f.value_text || f.value}`)
                .join(", ")} (clinician)`
            : " · no clinical flags";
        const nPanels = labs.panel_count || (labs.history && labs.history.panel_count) || (panels.length || 1);
        const histBit =
          nPanels > 1
            ? ` · ${nPanels} panels (last-known dated, not averaged)`
            : "";
        labsBox.innerHTML = `Latest labs <strong>${labs.date || "—"}</strong>${
          labs.lab ? ` (${labs.lab})` : ""
        }: ${labs.marker_count || 0} markers${clin}${stale}${histBit}. Volume unchanged. ${open}`;
      } else if (panels.length) {
        const p = panels[panels.length - 1];
        labsBox.innerHTML = `Latest labs <strong>${p.date || "—"}</strong>${
          p.lab ? ` (${p.lab})` : ""
        }: ${Object.keys(p.markers || {}).length} markers. ${open}`;
      } else {
        labsBox.innerHTML = open;
      }
      const jump = $("btn-labs-jump");
      if (jump) {
        jump.addEventListener("click", () => {
          goMobileTab("more");
          openMoreTarget($("labs-section"));
        });
      }
    }
  }

  const HSA_CSV_TEMPLATE =
    "kind,date,amount_usd,sats,category,merchant,receipt,counts_toward_deductible,steps,challenge,notes\n" +
    "contribution,2026-01-15,400,,,,,,,,payroll\n" +
    "shoebox,2026-03-01,85,,dental,Smile Co,on_file,,,,cleaning paid OOP\n" +
    "spend,2026-03-01,85,,dental,Smile Co,,true,,,counts toward deductible\n" +
    "reward,2026-04-09,,7000,,,,,,50000,Spring Move to Earn,\n";

  function hsaMoney(n) {
    if (n == null || n === "") return "—";
    const v = Number(n);
    if (!Number.isFinite(v)) return "—";
    return v.toLocaleString(undefined, { style: "currency", currency: "USD" });
  }

  function hsaInt(n) {
    if (n == null || n === "") return "—";
    const v = Number(n);
    if (!Number.isFinite(v)) return "—";
    return Math.round(v).toLocaleString();
  }

  function fillHsaSettings(hsa) {
    const store = (hsa && hsa.store) || {};
    const pos = (hsa && hsa.position) || store.position || {};
    if ($("hsa-eligibility")) $("hsa-eligibility").value = hsa.eligibility || "unknown";
    if ($("hsa-coverage")) $("hsa-coverage").value = hsa.coverage || store.coverage || "self_only";
    if ($("hsa-catchup")) $("hsa-catchup").checked = !!(hsa.catch_up_55 || store.catch_up_55);
    const ded = store.hdhp_deductible_usd;
    if ($("hsa-deductible")) $("hsa-deductible").value = ded != null ? ded : "";
    if ($("hsa-btc-sats")) $("hsa-btc-sats").value = pos.btc_sats || "";
    if ($("hsa-cash")) $("hsa-cash").value = pos.cash_usd || "";
    if ($("hsa-btc-mark")) $("hsa-btc-mark").value = pos.btc_usd_mark || "";
    if ($("hsa-pos-asof")) $("hsa-pos-asof").value = pos.as_of || "";
    if ($("hsa-entry-date") && !$("hsa-entry-date").value) {
      $("hsa-entry-date").value = (hsa && hsa.as_of) || todayISO();
    }
  }

  function renderHsaTable(rows, cols, kind) {
    if (!rows || !rows.length) {
      return `<p class="muted" style="margin:0;font-size:0.82rem">None logged yet.</p>`;
    }
    const head = cols.map((c) => `<th>${labEsc(c.label)}</th>`).join("");
    const body = rows
      .slice()
      .reverse()
      .map((r) => {
        const cells = cols
          .map((c) => `<td class="${c.cls || ""}">${c.fmt(r)}</td>`)
          .join("");
        const id = labEsc(r.id || "");
        return `<tr>${cells}<td><button type="button" class="hsa-del" data-hsa-del="${labEsc(
          kind
        )}" data-hsa-id="${id}">Remove</button></td></tr>`;
      })
      .join("");
    return `<div style="overflow:auto"><table class="hsa-table"><thead><tr>${head}<th></th></tr></thead><tbody>${body}</tbody></table></div>`;
  }

  function renderHsa(hsa) {
    const box = $("hsa-panel");
    if (!box) return;
    const data = hsa || {};
    fillHsaSettings(data);
    const sfs = data.sats_for_steps || {};
    const stepsPending = sfs.pending_steps
      ? `<span class="muted">Steps pending (Health lag — not 0).</span>`
      : "";
    const stepKpis = `<div class="hsa-kpis">
      <div class="hsa-kpi"><span class="k">Today steps</span><span class="v">${hsaInt(sfs.today_steps)}</span></div>
      <div class="hsa-kpi"><span class="k">7d steps</span><span class="v">${hsaInt(sfs.steps_7d)}</span></div>
      <div class="hsa-kpi"><span class="k">30d steps</span><span class="v">${hsaInt(sfs.steps_30d)}</span></div>
      <div class="hsa-kpi"><span class="k">Sats earned (YTD)</span><span class="v">${hsaInt(sfs.sats_earned_ytd)}</span></div>
    </div>
    <p class="muted" style="margin:0;font-size:0.8rem">${labEsc(sfs.note || "")} ${stepsPending}</p>`;

    if (!data.eligible) {
      box.innerHTML = `<p class="hsa-gate">${labEsc(data.hdhp_copy || data.message || "")}</p>
        <p class="muted" style="margin:0;font-size:0.82rem">
          Mark eligibility above. This section will not invent a $0 position.
        </p>
        ${stepKpis}`;
      return;
    }

    const pos = data.position || {};
    const pace = data.contribution_pace || {};
    const boxLedger = data.shoebox || {};
    const spend = data.medical_spend || {};
    const posLine = pos.unmarked_btc
      ? `${hsaInt(pos.btc_sats)} sats + ${hsaMoney(pos.cash_usd)} cash · BTC unmarked`
      : pos.entered
        ? `${hsaInt(pos.btc_sats)} sats (${hsaMoney(pos.btc_usd)}) + ${hsaMoney(pos.cash_usd)} cash = ${hsaMoney(pos.total_usd)}`
        : "No position entered yet.";
    const pct = Math.max(0, Math.min(100, Number(pace.pct_of_limit) || 0));
    const paceMsg =
      pace.status === "limits_missing"
        ? labEsc(pace.message || "IRS limits missing for this year.")
        : `${hsaMoney(pace.ytd_usd)} of ${hsaMoney(pace.limit_usd)} (${pace.pct_of_limit ?? "—"}%). Expected by today ${hsaMoney(pace.expected_usd)}. Remaining ${hsaMoney(pace.remaining_usd)}.`;
    const shoeboxRows = renderHsaTable(
      boxLedger.entries || [],
      [
        { label: "Date", fmt: (r) => labEsc(r.date || "") },
        { label: "Amount", fmt: (r) => hsaMoney(r.amount_usd) },
        { label: "Category", fmt: (r) => labEsc(r.category || "") },
        { label: "Merchant", fmt: (r) => labEsc(r.merchant || "") },
        {
          label: "Receipt",
          cls: "",
          fmt: (r) =>
            `<span class="hsa-receipt-${labEsc(r.receipt || "missing")}">${labEsc(
              r.receipt || "missing"
            )}</span>`,
        },
      ],
      "shoebox"
    );
    const spendRows = renderHsaTable(
      spend.entries || [],
      [
        { label: "Date", fmt: (r) => labEsc(r.date || "") },
        { label: "Amount", fmt: (r) => hsaMoney(r.amount_usd) },
        { label: "Category", fmt: (r) => labEsc(r.category || "") },
        { label: "Deductible", fmt: (r) => (r.counts_toward_deductible ? "yes" : "no") },
      ],
      "spend"
    );
    const contribRows = renderHsaTable(
      (data.store && data.store.contributions) || [],
      [
        { label: "Date", fmt: (r) => labEsc(r.date || "") },
        { label: "Amount", fmt: (r) => hsaMoney(r.amount_usd) },
        { label: "Notes", fmt: (r) => labEsc(r.notes || r.source || "") },
      ],
      "contribution"
    );
    const rewardRows = renderHsaTable(
      sfs.rewards || [],
      [
        { label: "Date", fmt: (r) => labEsc(r.date || "") },
        { label: "Sats", fmt: (r) => hsaInt(r.sats) },
        { label: "Steps", fmt: (r) => hsaInt(r.steps) },
        { label: "Challenge", fmt: (r) => labEsc(r.challenge || "") },
      ],
      "reward"
    );
    const chals = (sfs.challenges || [])
      .map((c) => {
        const pctC = c.pct == null ? "—" : `${c.pct}%`;
        return `<li>${labEsc(c.label || "Challenge")}: ${hsaInt(c.steps_in_window)} / ${hsaInt(
          c.goal_steps
        )} steps (${pctC})${c.complete ? " · complete" : ""}</li>`;
      })
      .join("");
    const fees = data.fees || {};
    box.innerHTML = `
      <div class="hsa-kpis">
        <div class="hsa-kpi"><span class="k">Position</span><span class="v">${labEsc(posLine)}</span></div>
        <div class="hsa-kpi"><span class="k">Shoebox vault</span><span class="v">${hsaMoney(boxLedger.total_usd)}</span></div>
        <div class="hsa-kpi"><span class="k">HDHP YTD</span><span class="v">${hsaMoney(spend.toward_deductible_usd)}</span></div>
      </div>
      <div>
        <div class="macro-summary-title" style="font-size:0.95rem">Contribution pace (${labEsc(pace.year || "")})</div>
        <div class="hsa-pace" aria-hidden="true"><span style="width:${pct}%"></span></div>
        <p class="muted" style="margin:0.35rem 0 0;font-size:0.82rem">${paceMsg}</p>
      </div>
      ${stepKpis}
      ${chals ? `<ul class="reasons">${chals}</ul>` : ""}
      <div>
        <div class="macro-summary-title" style="font-size:0.95rem">Contributions</div>
        ${contribRows}
      </div>
      <div>
        <div class="macro-summary-title" style="font-size:0.95rem">Shoebox ledger</div>
        <p class="muted" style="margin:0 0 0.35rem;font-size:0.8rem">${labEsc(boxLedger.note || "")} On file ${hsaMoney(boxLedger.on_file_usd)} · pending ${hsaMoney(boxLedger.pending_usd)} · missing ${hsaMoney(boxLedger.missing_usd)}.</p>
        ${shoeboxRows}
      </div>
      <div>
        <div class="macro-summary-title" style="font-size:0.95rem">Medical spend vs deductible</div>
        <p class="muted" style="margin:0 0 0.35rem;font-size:0.8rem">
          ${hsaMoney(spend.toward_deductible_usd)} toward ${hsaMoney(spend.hdhp_deductible_usd)} deductible
          (${spend.pct_of_deductible ?? "—"}%). Remaining ${hsaMoney(spend.deductible_remaining_usd)}.
        </p>
        ${spendRows}
      </div>
      <div>
        <div class="macro-summary-title" style="font-size:0.95rem">Sats rewards</div>
        ${rewardRows}
      </div>
      <p class="muted" style="margin:0;font-size:0.78rem">
        ${labEsc(fees.provider || "SOUND HSA")} fees: $${fees.annual_admin_usd || 300}/yr admin,
        $${fees.activation_usd || 50} activation, ${fees.trade_pct || 1}% trades
        (${fees.btc_pay_discount_pct || 10}% off if paid in BTC). ${labEsc(fees.note || "")}
      </p>`;
    box.querySelectorAll("[data-hsa-del]").forEach((btn) => {
      btn.addEventListener("click", () =>
        submitHsaDelete(btn.getAttribute("data-hsa-del"), btn.getAttribute("data-hsa-id"))
      );
    });
  }

  async function postHsa(body) {
    const res = await fetch("/api/hsa", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || res.status);
    return data;
  }

  function applyHsaResponse(data) {
    if (data && data.hsa) {
      if (state) state.hsa = data.hsa;
      renderHsa(data.hsa);
    }
  }

  async function submitHsaSettings(ev) {
    ev.preventDefault();
    const status = $("hsa-status");
    if (status) status.textContent = "Saving…";
    try {
      const data = await postHsa({
        action: "save",
        eligibility: ($("hsa-eligibility") && $("hsa-eligibility").value) || "unknown",
        coverage: ($("hsa-coverage") && $("hsa-coverage").value) || "self_only",
        catch_up_55: !!( $("hsa-catchup") && $("hsa-catchup").checked ),
        hdhp_deductible_usd: ($("hsa-deductible") && $("hsa-deductible").value) || "",
        position: {
          btc_sats: ($("hsa-btc-sats") && $("hsa-btc-sats").value) || 0,
          cash_usd: ($("hsa-cash") && $("hsa-cash").value) || 0,
          btc_usd_mark: ($("hsa-btc-mark") && $("hsa-btc-mark").value) || null,
          as_of: ($("hsa-pos-asof") && $("hsa-pos-asof").value) || "",
        },
      });
      if (status) status.textContent = "Saved.";
      applyHsaResponse(data);
      showAlert("HSA settings saved", "ok");
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`HSA save failed: ${e.message}`, "err");
    }
  }

  async function submitHsaEntry(ev) {
    ev.preventDefault();
    const status = $("hsa-status");
    const kind = ($("hsa-entry-kind") && $("hsa-entry-kind").value) || "contribution";
    if (status) status.textContent = "Adding…";
    try {
      const data = await postHsa({
        action: "add_entry",
        kind,
        date: ($("hsa-entry-date") && $("hsa-entry-date").value) || "",
        amount_usd: ($("hsa-entry-usd") && $("hsa-entry-usd").value) || 0,
        sats: ($("hsa-entry-sats") && $("hsa-entry-sats").value) || 0,
        category: ($("hsa-entry-category") && $("hsa-entry-category").value) || "other",
        merchant: ($("hsa-entry-merchant") && $("hsa-entry-merchant").value) || "",
        receipt: ($("hsa-entry-receipt") && $("hsa-entry-receipt").value) || "missing",
        counts_toward_deductible: !!(
          $("hsa-entry-deductible") && $("hsa-entry-deductible").checked
        ),
        steps: ($("hsa-entry-steps") && $("hsa-entry-steps").value) || 0,
        goal_steps: ($("hsa-entry-steps") && $("hsa-entry-steps").value) || 0,
        reward_sats: ($("hsa-entry-sats") && $("hsa-entry-sats").value) || 0,
        challenge: ($("hsa-entry-notes") && $("hsa-entry-notes").value) || "",
        label: ($("hsa-entry-notes") && $("hsa-entry-notes").value) || "",
        notes: ($("hsa-entry-notes") && $("hsa-entry-notes").value) || "",
      });
      if (status) status.textContent = "Ledger updated.";
      applyHsaResponse(data);
      showAlert("HSA ledger updated", "ok");
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`HSA entry failed: ${e.message}`, "err");
    }
  }

  async function submitHsaCsv(ev) {
    ev.preventDefault();
    const status = $("hsa-status");
    const text = ($("hsa-csv-text") && $("hsa-csv-text").value) || "";
    if (status) status.textContent = "Importing…";
    try {
      const data = await postHsa({ action: "import_csv", csv: text });
      if (status) status.textContent = "CSV imported.";
      applyHsaResponse(data);
      showAlert("HSA CSV imported", "ok");
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`HSA CSV failed: ${e.message}`, "err");
    }
  }

  async function submitHsaDelete(kind, id) {
    const status = $("hsa-status");
    if (status) status.textContent = "Removing…";
    try {
      const data = await postHsa({ action: "delete_entry", kind, id });
      if (status) status.textContent = "Removed.";
      applyHsaResponse(data);
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`HSA delete failed: ${e.message}`, "err");
    }
  }

  function labEsc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function labRange(lo, hi) {
    if (lo == null && hi == null) return "—";
    return `${lo ?? "—"}–${hi ?? "—"}`;
  }

  let labsSelectedKey = "";

  function labPanelKey(p) {
    if (!p) return "";
    return `${p.date || ""}|${p.lab || ""}|${p.order_id || ""}`;
  }

  function latestLabsPanel(store) {
    const labs = (store && store.labs) || {};
    const panels = labs.panels || [];
    if (!panels.length) return null;
    return panels[panels.length - 1];
  }

  function selectedLabsPanel(store) {
    const labs = (store && store.labs) || {};
    const panels = labs.panels || [];
    if (!panels.length) return null;
    const hit = panels.find((p) => labPanelKey(p) === labsSelectedKey);
    return hit || panels[panels.length - 1];
  }

  function labSpark(series) {
    const nums = (series || []).map((s) => s && s.numeric).filter((v) => v != null && Number.isFinite(v));
    if (nums.length < 2) return `<span class="labs-spark labs-spark-empty">—</span>`;
    const w = 64;
    const h = 20;
    const pad = 2;
    const min = Math.min(...nums);
    const max = Math.max(...nums);
    const span = max - min || 1;
    const pts = nums
      .map((v, i) => {
        const x = pad + (i * (w - 2 * pad)) / (nums.length - 1);
        const y = h - pad - ((v - min) / span) * (h - 2 * pad);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    return `<svg class="labs-spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><polyline fill="none" stroke="currentColor" stroke-width="1.5" points="${pts}"/></svg>`;
  }

  function labDeltaText(row) {
    if (row.delta == null || !Number.isFinite(row.delta)) return "—";
    const n = row.delta;
    const sign = n > 0 ? "+" : "";
    const cls = n > 0 ? "labs-delta-up" : n < 0 ? "labs-delta-down" : "";
    return `<span class="${cls}">${sign}${labEsc(n)}</span>`;
  }

  function labRangeHist(row) {
    if (row.min == null || row.max == null) return "—";
    const mean = row.mean == null ? "" : ` · μ ${labEsc(row.mean)}`;
    return `${labEsc(row.min)}–${labEsc(row.max)}${mean}`;
  }

  function renderLabsOverview(store) {
    const labs = (store && store.labs) || {};
    const hist = labs.history || {};
    const markers = hist.markers || [];
    const panels = labs.panels || hist.panels || [];
    if (!panels.length) return "";
    const chips = panels
      .map((p) => {
        const key = labPanelKey(p);
        const selected = selectedLabsPanel(store);
        const on = labPanelKey(selected) === key;
        return `<button type="button" class="labs-chip${on ? " is-on" : ""}" data-lab-panel="${labEsc(key)}">${labEsc(
          p.date || "—"
        )}${p.lab ? ` · ${labEsc(p.lab)}` : ""}</button>`;
      })
      .join("");
    const mixed = hist.mixed_labs
      ? `<span class="labs-mixed">Mixed vendors — assays differ; do not treat as one lab.</span>`
      : "";
    const rows = markers
      .map((m) => {
        const last = m.last || {};
        const carry = m.on_latest
          ? ""
          : `<span class="labs-carry">last known ${labEsc(last.date || "")}</span>`;
        const vendor = m.mixed_labs ? ` · ${labEsc(last.lab || "")}` : "";
        return `<tr class="${m.on_latest ? "" : "labs-row-carry"}">
          <td>${labEsc(m.name || m.id)}${carry}</td>
          <td class="labs-val">${labEsc(last.value_text || last.value)}
            <div class="muted">range used ${labEsc(labRange(last.ref_low, last.ref_high))}</div>${vendor}</td>
          <td>${labEsc(m.unit || last.unit || "")}</td>
          <td>${labDeltaText(m)}</td>
          <td>${labRangeHist(m)} <span class="muted">n=${labEsc(m.n)}</span></td>
          <td>${labSpark(m.series)}</td>
          <td>${labEsc(m.lane || "info")}</td>
        </tr>`;
      })
      .join("");
    return `
      <div class="labs-overview">
        <p class="labs-meta">
          <strong>Overview</strong>
          · ${panels.length} panel${panels.length === 1 ? "" : "s"}
          · last-known per marker is dated, not averaged
          ${mixed}
        </p>
        <div class="labs-panel-list" role="tablist">${chips}</div>
        <div class="labs-table-wrap">
          <table class="labs-table labs-history-table">
            <thead>
              <tr>
                <th>Marker</th><th>Last known</th><th>Unit</th>
                <th>Δ prev</th><th>Range / mean</th><th>Trend</th><th>Lane</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>`;
  }

  function renderLabsPanelTable(panel) {
    if (!panel) return "";
    const rawMarkers = panel.markers || {};
    const markers = Array.isArray(rawMarkers)
      ? rawMarkers
      : (panel.marker_order || Object.keys(rawMarkers)).map((k) => rawMarkers[k]).filter(Boolean);
    const fasting =
      panel.fasting === true ? "fasting" : panel.fasting === false ? "non-fasting" : "";
    const rows = markers
      .map((m) => {
        const band = m.band || "unknown";
        const cls =
          band === "out_clinical" || band === "out_of_clinical"
            ? "labs-row-clinical"
            : band === "in_clinical_out_perf" || band === "out_of_performance"
              ? "labs-row-perf"
              : band === "in_clinical_in_perf" || band === "in_performance"
                ? "labs-row-ok"
                : "";
        const status =
          band === "out_clinical" || band === "out_of_clinical"
            ? `clinical ${m.clinical_status || m.status || ""}`
            : band === "in_clinical_out_perf" || band === "out_of_performance"
              ? `performance ${m.performance_status || m.status || ""}`
              : band === "in_clinical_in_perf" || band === "in_performance"
                ? "in range"
                : m.status || "—";
        return `<tr class="${cls}">
          <td>${labEsc(m.name || m.key)}</td>
          <td class="labs-val">${labEsc(m.value_text || m.value)}</td>
          <td>${labEsc(m.unit || "")}</td>
          <td>${labEsc(labRange(m.clinical_low, m.clinical_high))}${m.range_source === "hint" ? " <span class=\"muted\">fallback</span>" : ""}</td>
          <td>${labEsc(labRange(m.performance_low, m.performance_high))}</td>
          <td>${labEsc(status)}</td>
          <td>${labEsc(m.lane || "info")}</td>
        </tr>`;
      })
      .join("");
    return `
      <p class="labs-meta">
        <strong>${labEsc(panel.lab || "Lab")}</strong>
        · draw ${labEsc(panel.draw_date || panel.collected || panel.date || "—")}
        ${panel.draw_time ? ` · ${labEsc(panel.draw_time)}` : ""}
        ${panel.reported && panel.reported !== (panel.draw_date || panel.collected || panel.date)
          ? ` · reported ${labEsc(panel.reported)}`
          : ""}
        ${fasting ? ` · ${fasting}` : ""}
        · ${markers.length} markers
      </p>
      <div class="labs-table-wrap">
        <table class="labs-table">
          <thead>
            <tr>
              <th>Test</th><th>Value</th><th>Unit</th>
              <th>Range used</th><th>Performance</th><th>Status</th><th>Lane</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <p class="muted" style="margin:0.5rem 0 0; font-size:0.8rem">
        Blue/green = inside the lab's performance range. Amber = outside performance,
        inside clinical. Red = outside the clinical range — clinician, not a training call.
        Mean/range above are historical, not the live value.
      </p>`;
  }

  function renderLabsPanel(store) {
    const box = $("labs-panel");
    const del = $("btn-labs-delete");
    if (!box) return;
    const latest = latestLabsPanel(store);
    if (del) del.hidden = !latest;
    if (!latest) {
      box.innerHTML = `<p class="muted" style="margin:0">No panel on file yet.</p>`;
      return;
    }
    const keys = ((store && store.labs && store.labs.panels) || []).map(labPanelKey);
    if (!keys.includes(labsSelectedKey)) {
      labsSelectedKey = labPanelKey(latest);
    }
    const panel = selectedLabsPanel(store);
    box.innerHTML = `${renderLabsOverview(store)}${renderLabsPanelTable(panel)}`;
    box.querySelectorAll("[data-lab-panel]").forEach((btn) => {
      btn.addEventListener("click", () => {
        labsSelectedKey = btn.getAttribute("data-lab-panel") || "";
        renderLabsPanel(store);
      });
    });
  }

  function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => {
        const s = String(r.result || "");
        const i = s.indexOf(",");
        resolve(i >= 0 ? s.slice(i + 1) : s);
      };
      r.onerror = () => reject(new Error("Could not read file"));
      r.readAsDataURL(file);
    });
  }

  async function submitLabsUpload(ev) {
    ev.preventDefault();
    const status = $("labs-status");
    const input = $("labs-file");
    const file = input && input.files && input.files[0];
    if (!file) {
      if (status) status.textContent = "Choose a PDF first.";
      return;
    }
    if (status) status.textContent = "Parsing…";
    try {
      const content_base64 = await fileToBase64(file);
      const res = await fetch("/api/labs/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ filename: file.name, content_base64 }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      if (status) {
        status.textContent = `Saved ${data.marker_count || 0} markers (${(
          (data.panel && data.panel.lab) ||
          "lab"
        )} ${data.panel && data.panel.date ? data.panel.date : ""})`.trim();
      }
      if (input) input.value = "";
      showAlert("Lab panel saved. Overview uses every panel; coach flags the newest draw.", "ok");
      if (data.labs && state && state.nutrition_store) {
        state.nutrition_store.labs = data.labs;
        labsSelectedKey = "";
        renderLabsPanel(state.nutrition_store);
      }
      await loadDashboard(false);
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Lab upload failed: ${e.message}`, "err");
    }
  }

  async function submitLabsDelete() {
    const panel = latestLabsPanel(state && state.nutrition_store);
    if (!panel || !panel.date) return;
    const status = $("labs-status");
    if (status) status.textContent = "Removing…";
    try {
      const res = await fetch("/api/labs/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({
          date: panel.date,
          lab: panel.lab || "",
          order_id: panel.order_id || "",
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      if (status) status.textContent = "Removed latest panel.";
      if (data.labs && state && state.nutrition_store) {
        state.nutrition_store.labs = data.labs;
        renderLabsPanel(state.nutrition_store);
      }
      await loadDashboard(false);
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Lab delete failed: ${e.message}`, "err");
    }
  }

  function escSuggest(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderMuscleSuggestions(store) {
    const box = $("suggestions-list");
    const summary = $("suggestions-summary");
    const block = (store && store.muscle_suggestions) || {};
    if (summary) {
      const line = block.summary || "All muscle groups on target.";
      const note = block.additions_note ? ` ${block.additions_note}` : "";
      summary.textContent = `${line}${note}`.trim();
    }
    if (!box) return;
    const groups = block.groups || [];
    if (!groups.length) {
      box.innerHTML = "";
      return;
    }
    const cards = groups
      .map((group) => {
        const gid = escSuggest(group.id);
        const status = group.status === "neglected" ? "neglected" : "under-emphasized";
        const band = `${group.min}–${group.max}`;
        let body = "";
        (group.suggestions || []).forEach((sug) => {
          const sid = escSuggest(sug.id);
          const types = (sug.session_types || []).filter((t) =>
            ["push", "pull", "legs"].includes(String(t))
          );
          const options = (types.length ? types : ["push"])
            .map((t) => `<option value="${escSuggest(t)}">${escSuggest(String(t).toUpperCase())}</option>`)
            .join("");
          body += `<div class="inv-card compact suggest">
            <div class="inv-card-name">${escSuggest(sug.name)}</div>
            <div class="inv-card-meta muted">${escSuggest(sug.reason || "")}</div>
            <div class="actions inv-card-actions compact">
              <label class="muted">Session
                <select data-suggest-session="${sid}">${options}</select>
              </label>
              <button type="button" class="primary suggest-action" data-suggest-add="${sid}" data-group="${gid}" ${block.additions_allowed === false ? "disabled" : ""}>Add</button>
              <button type="button" class="suggest-action" data-suggest-dismiss="${sid}" data-group="${gid}">Dismiss</button>
            </div>
          </div>`;
        });
        const prompts = group.equipment_prompts || [];
        if (prompts.length) {
          body += `<div class="inv-card compact">
            <div class="inv-card-name">Do you have any of these?</div>
            ${prompts
              .map((item) => {
                const iid = escSuggest(item.id);
                const lifts = (item.unlocks || []).map((lift) => escSuggest(lift.name)).filter(Boolean).join(", ");
                return `<div class="inv-reason compact"><strong>${escSuggest(item.name)}</strong>${lifts ? ` — ${lifts}` : ""}</div>
                  <div class="actions inv-card-actions compact">
                    <button type="button" class="primary suggest-action" data-equip-choice="have" data-equip-id="${iid}">I have it</button>
                    <button type="button" class="suggest-action" data-equip-choice="dont" data-equip-id="${iid}">Don't have it</button>
                    <button type="button" class="suggest-action" data-equip-choice="maybe" data-equip-id="${iid}">Maybe, remind me</button>
                  </div>`;
              })
              .join("")}
          </div>`;
        }
        return `<section class="suggest-group">
          <div class="title">${escSuggest(group.label)} · ${status}</div>
          <div class="meta muted">${escSuggest(group.direct_sets_per_week)} direct sets/week · ${escSuggest(group.sets_per_week)} with overlap · band ${escSuggest(band)}</div>
          ${body}
        </section>`;
      })
      .join("");
    box.innerHTML = cards;
  }

  async function postMuscleSuggestion(body) {
    const status = $("suggestions-status");
    if (status) status.textContent = "Saving…";
    const res = await fetch("/api/muscle-suggestions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      const message = data.message || data.error || String(res.status);
      if (status) status.textContent = message;
      if (data.muscle_suggestions && state && state.workout_store) {
        state.workout_store.muscle_suggestions = data.muscle_suggestions;
        renderMuscleSuggestions(state.workout_store);
      }
      throw new Error(message);
    }
    if (state && state.workout_store) {
      if (data.muscle_suggestions) state.workout_store.muscle_suggestions = data.muscle_suggestions;
      if (data.equipment) state.workout_store.equipment = data.equipment;
      if (data.plan) {
        state.workout_store.plan = data.plan;
        renderWorkoutPlan(data.plan);
      }
      renderMuscleSuggestions(state.workout_store);
      if (data.equipment) renderEquipmentInventory(state.workout_store);
    }
    if (status) status.textContent = data.message || "Updated.";
    return data;
  }

  function renderExerciseCatalog(store) {
    const list = $("exercise-catalog-list");
    if (!list) {
      refreshExerciseNameSelects();
      return;
    }
    list.innerHTML = "";
    const items = ((store && store.catalog && store.catalog.exercises) || []).slice();
    items.sort((a, b) => {
      const av = Number(!!b.available) - Number(!!a.available);
      if (av) return av;
      return String(a.name).localeCompare(String(b.name));
    });
    if (!items.length) {
      list.innerHTML = `<li class="muted">No movements in the catalog universe.</li>`;
      refreshExerciseNameSelects();
      return;
    }
    const owned = new Set(
      ((store && store.equipment && store.equipment.items) || [])
        .map((g) => String((g && g.tag) || "").toLowerCase())
        .filter(Boolean)
    );
    items.forEach((ex) => {
      const li = document.createElement("li");
      const secondary = (ex.secondary_muscles || []).filter(Boolean);
      const muscles = secondary.length
        ? `${(ex.primary_muscles || []).join(", ") || "—"} · ${secondary.join(", ")}`
        : (ex.primary_muscles || []).join(", ") || "—";
      const sessions = (ex.session_types || []).join("/");
      const req = (ex.equipment || []).filter(Boolean);
      const any = (ex.equipment_any || []).filter(Boolean);
      const tags = req.concat(any);
      const feasible =
        (!req.length || req.every((t) => owned.has(String(t).toLowerCase()))) &&
        (!any.length || any.some((t) => owned.has(String(t).toLowerCase())));
      const gear = tags.length ? tags.join(", ") : "no gear tags";
      const retired = exerciseRetired(ex);
      const inLib = !!ex.available && !retired;
      const eid = String(ex.id || "").replace(/"/g, "&quot;");
      const badge = retired ? "retired" : inLib ? "in library" : "not in library";
      const action = inLib ? "remove" : "add";
      const label = inLib ? "Remove" : "Add";
      const editBtn =
        String(ex.universe || "") === "custom"
          ? `<button type="button" class="btn-edit" data-library-edit="${eid}">Edit muscles</button>`
          : "";
      li.innerHTML = `
        <div class="title">${ex.name}
          <span class="inv-action-badge inv-action-${inLib ? "restock" : "add"}">${badge}</span>
          ${feasible ? "" : " <span class='muted'>(needs gear)</span>"}</div>
        <div class="meta">${sessions || "?"} · ${ex.movement || "compound"} · ${muscles}
          · ${gear}</div>
        <div class="actions inv-card-actions compact">
          ${retired ? "" : editBtn}
          ${retired ? "" : `<button type="button" class="${inLib ? "btn-suggest-remove" : "primary btn-suggest-apply"}"
            data-library-action="${action}" data-id="${eid}" ${!inLib && !feasible ? "disabled" : ""}>
            ${label}
          </button>`}
        </div>
      `;
      list.appendChild(li);
    });
    renderLibrarySuggestions(store);
    renderLibraryRemovals(store);
    refreshExerciseNameSelects();
  }

  function renderLibrarySuggestions(store) {
    const box = $("library-suggestions");
    if (!box) return;
    const block = (store && store.library_suggestions) || {};
    const items = block.suggestions || [];
    if (!items.length) {
      box.innerHTML = "";
      return;
    }
    let slides = "";
    items.forEach((s) => {
      const eid = String(s.id || "").replace(/"/g, "&quot;");
      const reason = String(s.reason || "").slice(0, 110);
      slides += `<div class="inv-slide inv-card compact suggest">
        <div class="inv-card-name">${s.name || "Movement"}
          <span class="inv-action-badge inv-action-add">add</span>
        </div>
        <div class="inv-card-meta muted">${(s.session_types || []).join("/") || "?"} · ${(s.primary_muscles || []).join(", ") || "—"}${
          (s.secondary_muscles || []).filter(Boolean).length
            ? ` · ${(s.secondary_muscles || []).filter(Boolean).join(", ")}`
            : ""
        }</div>
        ${reason ? `<div class="inv-reason compact">${reason}</div>` : ""}
        <div class="actions inv-card-actions compact">
          <button type="button" class="primary btn-suggest-apply" data-library-action="add" data-id="${eid}">Add to library</button>
        </div>
      </div>`;
    });
    box.innerHTML = `<div class="macro-summary inv-suggest-panel compact-panel">
      <div class="macro-summary-header">
        <div>
          <div class="macro-summary-title">Coach — add to library</div>
          <div class="macro-summary-meta muted">${block.summary || "Feasible, not programmed yet"}</div>
        </div>
        <div class="inv-carousel-count muted">${items.length}</div>
      </div>
      ${typeof invCarouselShell === "function" ? invCarouselShell("lib-suggest-carousel", slides) : `<div class="inv-cards">${slides}</div>`}
    </div>`;
  }

  function renderLibraryRemovals(store) {
    const box = $("library-removals");
    if (!box) return;
    const block = (store && store.library_removals) || {};
    const items = block.suggestions || [];
    if (!items.length) {
      box.innerHTML = "";
      return;
    }
    let slides = "";
    items.forEach((s) => {
      const eid = String(s.id || "").replace(/"/g, "&quot;");
      const reason = String(s.reason || "").slice(0, 110);
      slides += `<div class="inv-slide inv-card compact suggest-remove">
        <div class="inv-card-name">${s.name || "Movement"}
          <span class="inv-action-badge inv-action-remove">remove</span>
        </div>
        <div class="inv-card-meta muted">${(s.session_types || []).join("/") || "?"}</div>
        ${reason ? `<div class="inv-reason compact">${reason}</div>` : ""}
        <div class="actions inv-card-actions compact">
          <button type="button" class="btn-suggest-remove" data-library-action="remove" data-id="${eid}">Remove from library</button>
        </div>
      </div>`;
    });
    box.innerHTML = `<div class="macro-summary inv-remove-panel compact-panel">
      <div class="macro-summary-header">
        <div>
          <div class="macro-summary-title">Coach — remove from library</div>
          <div class="macro-summary-meta muted">${block.summary || "Apply is explicit"}</div>
        </div>
        <div class="inv-carousel-count muted">${items.length}</div>
      </div>
      ${typeof invCarouselShell === "function" ? invCarouselShell("lib-remove-carousel", slides) : `<div class="inv-cards">${slides}</div>`}
    </div>`;
  }

  function selectedMuscleValues(id) {
    const el = $(id);
    if (!el) return [];
    return Array.from(el.selectedOptions || [])
      .map((opt) => String(opt.value || "").trim())
      .filter(Boolean);
  }

  function setSelectedMuscles(id, values) {
    const el = $(id);
    if (!el) return;
    const want = new Set(values || []);
    Array.from(el.options || []).forEach((opt) => {
      opt.selected = want.has(opt.value);
    });
  }

  function resetLibraryAddForm() {
    if ($("lib-add-name")) $("lib-add-name").value = "";
    if ($("lib-add-id")) $("lib-add-id").value = "";
    ["lib-add-muscle", "lib-add-secondary", "lib-add-equipment"].forEach((id) => {
      setSelectedMuscles(id, []);
    });
    const btn = $("lib-add-submit");
    if (btn) btn.textContent = "Add movement";
  }

  function beginLibraryEdit(exerciseId) {
    const store = state && state.workout_store;
    const items = (store && store.catalog && store.catalog.exercises) || [];
    const ex = items.find((row) => String((row && row.id) || "") === exerciseId);
    if (!ex || String(ex.universe || "") !== "custom") return;
    if ($("lib-add-id")) $("lib-add-id").value = exerciseId;
    if ($("lib-add-name")) $("lib-add-name").value = ex.name || "";
    const session = (ex.session_types || [])[0] || "legs";
    if ($("lib-add-session")) $("lib-add-session").value = session;
    if ($("lib-add-movement")) $("lib-add-movement").value = ex.movement || "compound";
    setSelectedMuscles("lib-add-muscle", ex.primary_muscles || []);
    setSelectedMuscles("lib-add-secondary", ex.secondary_muscles || []);
    setSelectedMuscles("lib-add-equipment", ex.equipment || []);
    const btn = $("lib-add-submit");
    if (btn) btn.textContent = "Save movement";
    const status = $("lib-add-status");
    if (status) status.textContent = "Editing custom movement";
  }

  async function submitLibraryAdd(ev) {
    ev.preventDefault();
    const status = $("lib-add-status");
    const name = $("lib-add-name") && $("lib-add-name").value.trim();
    const session = $("lib-add-session") && $("lib-add-session").value;
    const primary = selectedMuscleValues("lib-add-muscle");
    const primarySet = new Set(primary);
    const secondary = selectedMuscleValues("lib-add-secondary").filter(
      (muscle) => !primarySet.has(muscle)
    );
    const movement = $("lib-add-movement") && $("lib-add-movement").value;
    const editId = ($("lib-add-id") && $("lib-add-id").value.trim()) || "";
    const tagSel = $("lib-add-equipment");
    const equipment = tagSel
      ? Array.from(tagSel.selectedOptions || [])
          .map((opt) => String(opt.value || "").trim())
          .filter(Boolean)
      : [];
    const body = {
      name,
      session_types: session ? [session] : [],
      primary_muscles: primary,
      secondary_muscles: secondary,
      movement: movement || "compound",
      equipment,
      available: true,
    };
    if (editId) body.id = editId;
    try {
      const res = await fetch("/api/workout/exercise", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      if (status) status.textContent = editId ? "Updated movement" : "Added to library";
      showAlert(editId ? `Movement updated: ${name}` : `Movement added: ${name}`, "ok");
      resetLibraryAddForm();
      if (data.catalog && state && state.workout_store) {
        state.workout_store.catalog = data.catalog;
        renderExerciseCatalog(state.workout_store);
      }
      await loadDashboard(false);
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Add movement failed: ${e.message}`, "err");
    }
  }

  async function applyLibraryMembership(exerciseId, available) {
    const res = await fetch("/api/workout/exercise/available", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ id: exerciseId, available: !!available }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) throw new Error(data.error || res.status);
    if (data.catalog && state && state.workout_store) {
      state.workout_store.catalog = data.catalog;
    }
    await loadDashboard(false);
    return data;
  }

  function renderEquipmentInventory(store) {
    const list = $("equipment-list");
    if (!list) return;
    const items = ((store && store.equipment && store.equipment.items) || []).slice();
    items.sort((a, b) => String(a.name).localeCompare(String(b.name)));
    if (!items.length) {
      list.innerHTML = `<p class="muted">No access listed — add home owned gear and gym machines. Plans read the exercise library, then skip anything this list cannot load.</p>`;
      return;
    }
    let cards = "";
    items.forEach((g) => {
      const id = String(g.id || "").replace(/"/g, "&quot;");
      const name = String(g.name || "").replace(/"/g, "&quot;");
      const src = String(g.source || "owned") === "gym" ? "gym" : "home";
      const max =
        g.max_weight_lbs != null && g.max_weight_lbs !== ""
          ? `${g.max_weight_lbs} lb max`
          : "no load cap";
      cards += `<div class="inv-card" data-eq-id="${id}">
        <div class="inv-card-name">${g.name || g.tag || "Gear"}
          <span class="inv-action-badge inv-action-${src === "gym" ? "add" : "restock"}">${src}</span>
        </div>
        <div class="inv-card-meta muted">${g.tag || "—"} · ${max}${
        g.notes ? ` · ${String(g.notes).slice(0, 80)}` : ""
      }</div>
        <div class="actions inv-card-actions">
          <button type="button" class="btn-edit" data-eq-action="edit" data-id="${id}"
            data-name="${name}" data-tag="${String(g.tag || "").replace(/"/g, "&quot;")}"
            data-source="${src === "gym" ? "gym" : "owned"}"
            data-max="${g.max_weight_lbs != null ? g.max_weight_lbs : ""}">Edit</button>
          <button type="button" class="btn-remove" data-eq-action="remove" data-id="${id}" data-name="${name}">Remove</button>
        </div>
      </div>`;
    });
    list.innerHTML = `<div class="inv-cards">${cards}</div>`;
  }

  function renderWorkoutGoals(store) {
    const g = (store && store.goals) || {};
    if ($("wg-count")) $("wg-count").value = g.exercises_per_session ?? 5;
    if ($("wg-rest")) $("wg-rest").value = g.rest_if_recovery_below ?? 40;
    if ($("wg-split")) $("wg-split").value = g.split || "ppl";
  }

  /** Majors shown for a PPL day (weekly credits still track the full body). */
  const SESSION_MUSCLES = {
    push: ["chest", "delts", "triceps", "traps"],
    pull: ["mid_upper_back", "lats", "biceps", "traps"],
    legs: ["quads", "hamstrings", "glutes", "calves", "adductors", "abductors", "hip_flexors"],
  };

  function markForcedSessionButtons(sessionType) {
    const st = String(sessionType || "").toLowerCase();
    ["push", "pull", "legs"].forEach((key) => {
      const btn = $(`btn-force-session-${key}`);
      if (!btn) return;
      const on = st === key;
      btn.classList.toggle("is-active", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function renderVolumeBalance(volume, sessionType) {
    if (!volume || !Array.isArray(volume.muscles)) return "";
    const fw = volume.framework || {};
    const st = String(sessionType || "").toLowerCase();
    const sessionMuscles = SESSION_MUSCLES[st] || null;
    let pool = volume.muscles;
    // Train day: only muscles trained that session — not a mixed full-body list.
    // Rest day / unknown: full week overview for muscles with signal.
    if (sessionMuscles) {
      const allow = new Set(sessionMuscles);
      pool = volume.muscles.filter((m) => allow.has(String(m.muscle || "")));
    } else {
      pool = volume.muscles.filter(
        (m) =>
          (m.done || 0) > 0 ||
          (m.planned || 0) > 0 ||
          m.status === "under" ||
          m.status === "low" ||
          m.priority
      );
    }
    const show = (pool.length ? pool : volume.muscles).slice(0, 13);
    let chips = show
      .map((m) => {
        const label = String(m.muscle || "").replace(/_/g, " ");
        const done = m.done != null ? m.done : 0;
        const planned = m.planned != null ? m.planned : 0;
        const projected = m.projected != null ? m.projected : done + planned;
        const band = `${m.min}–${m.max}`;
        // Readable: done + plan → week total  |  weekly target band
        const proj =
          planned > 0
            ? `${done} done + ${planned} plan → ${projected}`
            : `${done} done`;
        const status = m.status || "ok";
        const statusHint =
          status === "under" || status === "low"
            ? "below weekly band"
            : status === "high" || status === "over"
              ? "above weekly band"
              : "in weekly band";
        return `<span class="vol-chip vol-${status}" title="${label}: ${done} hard sets logged this week + ${planned} in today’s plan → ${projected} projected (target ${band}) — ${statusHint}">
          <span class="vol-chip-m">${label}</span>
          <span class="vol-chip-v">${proj}</span>
          <span class="vol-chip-b">target ${band}</span>
        </span>`;
      })
      .join("");
    const focus = volume.focus || {};
    const focusMuscles = Array.isArray(focus.muscles) ? focus.muscles : [];
    const src = focus.source || "auto";
    const dayLabel = st
      ? st.charAt(0).toUpperCase() + st.slice(1)
      : "Week";
    const legendLine = `<p class="muted volume-balance-note"><strong>Chip legend:</strong> <em>done</em> = hard sets already logged this week · <em>plan</em> = hard sets in today’s prescription · <em>→ total</em> = projected week if you complete the plan · <em>target min–max</em> = weekly band. Amber = under · green = in range · red = high/over.</p>`;
    const scopeLine = sessionMuscles
      ? `<p class="muted volume-balance-note">Showing <strong>${dayLabel}</strong> muscles only (this session). Weekly hard-set credits still count everywhere.</p>`
      : `<p class="muted volume-balance-note">Full-week overview (≈4–8 hard sets/muscle/week w/ overlap).</p>`;
    const ramp = volume.priority_ramp || null;
    const rampLine =
      ramp && ramp.live && ramp.today_line
        ? `<p class="muted volume-balance-note">${phaseBaroEsc(ramp.today_line)}</p>`
        : "";
    const focusLine = rampLine
      ? rampLine
      : focusMuscles.length
      ? `<p class="muted volume-balance-note"><strong>${
          src === "auto" ? "Auto focus" : "Focus"
        }:</strong> ${focusMuscles
          .map((m) => String(m).replace(/_/g, " "))
          .join(", ")}${
          focus.reason ? ` — ${focus.reason}` : ""
        }. ${
          src === "auto"
            ? "Planner picked these as this week’s priority muscles (lagging vs the weekly hard-set band); other groups stay nearer maintenance."
            : "Manual priority muscles; others near maintenance."
        }</p>`
      : `<p class="muted volume-balance-note">Balanced volume (no priority muscles). Primary sets full credit; secondary partial.</p>`;
    // fw.label is already "Balanced volume (≈4–8…)" — no coach brand in heading.
    // Once the priority ramp is live the note below carries the real targets.
    const frameworkBit = ramp && ramp.live
      ? "Volume ramp"
      : (fw.label || "Balanced volume (≈4–8 / muscle)").replace(
          /^DeanT\s+/i,
          ""
        );
    return `<div class="volume-balance">
      <div class="volume-balance-title">Weekly Hard Sets · ${dayLabel} · ${frameworkBit}</div>
      <div class="volume-balance-chips">${chips}</div>
      ${legendLine}
      ${scopeLine}
      ${focusLine}
    </div>`;
  }

  function renderContinuityBanner(ctx) {
    const c = (ctx && ctx.training_continuity) || null;
    if (!c || !c.phase || c.phase === "normal") return "";
    const days =
      c.days_since != null ? `${c.days_since}d since last log` : "no recent logs";
    const cut =
      c.load_cut_pct != null ? `loads −${c.load_cut_pct}%` : "loads reduced";
    const ramp = c.volume_band_scale != null
      ? `volume ramp ~${Math.round(Number(c.volume_band_scale) * 100)}%`
      : "volume ramping";
    return `<div class="continuity-banner" role="status" style="margin:0.5rem 0 0.75rem;padding:0.65rem 0.75rem;border-radius:8px;border:1px solid rgba(240,180,41,0.45);background:rgba(240,180,41,0.1)">
      <strong>${c.label || "Return phase"}</strong>
      <span class="muted"> · ${days} · ${cut} · ${ramp}</span>
      <div class="muted" style="margin-top:0.25rem;font-size:0.85rem">${
        c.summary || "Re-establish pattern before chasing prior loads."
      }</div>
    </div>`;
  }

  function renderWorkoutPlan(plan) {
    const box = $("workout-plan-result");
    if (!box) return;
    if (!plan) {
      box.innerHTML = "";
      markForcedSessionButtons("");
      return;
    }
    const ctx0 = plan.context || {};
    let html = renderContinuityBanner(ctx0);
    html += `<p class="muted">${plan.message || ""}</p>`;
    if (plan.is_rest_day) {
      html += `<p><strong>Rest day</strong> — recovery below threshold.</p>`;
      html += renderVolumeBalance(plan.volume, null);
      markForcedSessionButtons("");
      box.innerHTML = html;
      return;
    }
    const stRaw = String(plan.session_type || "").toLowerCase();
    const st = stRaw.toUpperCase();
    const hard = (plan.context && plan.context.session_hard_sets) || null;
    html += `<p><strong>${st || "Session"}</strong> · ${(plan.exercises || []).length} lifts${
      hard != null ? ` · ${hard} hard sets` : ""
    }</p>`;
    html += renderVolumeBalance(plan.volume, stRaw);
    markForcedSessionButtons(stRaw);
    const items = plan.exercises || [];
    if (!items.length) {
      html += `<p class="muted">${
        plan.message ||
        "No accessible equipment can load a library lift for this session. Fix the equipment inventory."
      }</p>`;
    } else {
      html += `<ul class="session-list" style="margin-top:0.5rem">`;
      items.forEach((ex) => {
        const rx = ex.prescription || {};
        const numericLoad = rx.weight_lbs != null && rx.weight_lbs !== "" && Number(rx.weight_lbs) > 0;
        const isUnloggedLift =
          !numericLoad &&
          (rx.load_source === "unlogged" || ex.load_source === "unlogged" || !ex.last);
        const unitHint = rx.weight_unit_hint || ex.weight_unit_hint || catalogUnitHint(ex.name);
        const loadToken = numericLoad
          ? ""
          : isUnloggedLift
            ? "Set starting weight"
            : (rx.weight_text || ex.weight_text || "BW / choose load");
        const rxCore = formatRx(numericLoad ? rx.weight_lbs : null, rx.reps, rx.sets);
        const rxLabel = loadToken ? `${loadToken} \u00d7 ${rxCore}` : rxCore;
        const muscles = (ex.primary_muscles || []).join(", ");
        const last = ex.last
          ? `Last ${ex.last.date}: ${formatRx(ex.last.weight_lbs, ex.last.reps, ex.last.sets)}`
          : "No prior log";
        const credits = ex.set_credits
          ? Object.entries(ex.set_credits)
              .map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`)
              .join(", ")
          : "";
        html += `<li>
          <div class="title">${ex.name}</div>
          <div class="meta"><strong>${rxLabel}</strong>
            · ${ex.movement || ""} · ${muscles}</div>
          <div class="meta muted" style="font-size:0.85rem">${ex.rationale || last}${
          credits ? ` · credits: ${credits}` : ""
        }</div>${
          isUnloggedLift
            ? `<div class="inline-start-weight" data-start-wrap="${escQuest(ex.name || "")}">
                <button type="button" class="btn-set-start-weight" data-inline-start-weight
                  data-lift-name="${escQuest(ex.name || "")}"
                  data-lift-reps="${escQuest(String(rx.reps || ""))}"
                  data-lift-sets="${escQuest(String(rx.sets || ""))}"
                  data-unit-hint="${escQuest(unitHint)}">Set starting weight</button>
                <span class="unit-hint">(${escQuest(unitHint)})</span>
              </div>`
            : ""
        }
        </li>`;
      });
      html += `</ul>`;
    }
    const ctx = plan.context || {};
    if (ctx.last_session_type != null || ctx.days_since_last != null || ctx.training_continuity) {
      const phase = (ctx.training_continuity && ctx.training_continuity.phase) || "—";
      html += `<p class="muted" style="margin-top:0.75rem;font-size:0.85rem">
        Context: last=${ctx.last_session_type || "—"} · days since log=${ctx.days_since_last ?? "—"}
        · continuity=${phase}
        · catalog pool=${ctx.pool_for_session ?? "—"}
        · session cap=${ctx.session_working_set_cap ?? "—"} hard sets
      </p>`;
    }
    box.innerHTML = html;
  }

  function renderMealPlan(plan) {
    const box = $("meal-plan-result");
    if (!box) return;
    if (!plan) {
      box.innerHTML = "";
      return;
    }
    const meals = (plan.meals || []).filter((m) => mealEatAtIsUpcoming(m && m.eat_at));
    const pt = plan.planned_totals || {};
    const ra = plan.remaining_after_plan || {};
    const honesty = Array.isArray(plan.honesty) ? plan.honesty : [];
    const notes = plan.notes || {};
    let html = `<div class="meal-plan-panel">`;
    const remMacro = (plan && plan.remaining_before_plan) || (typeof state !== "undefined" && state && state.coach && state.coach.today && state.coach.today.nutrition && state.coach.today.nutrition.remaining) || null;
    if (remMacro && (remMacro.calories != null || remMacro.protein_g != null)) {
      html += `<p class="muted meal-remaining-note">Derived from remaining macros: ${fmtNum(remMacro.calories)} kcal · ${fmtNum(remMacro.protein_g)}g P · ${fmtNum(remMacro.carbs_g)}g C · ${fmtNum(remMacro.fat_g)}g F</p>`;
    }
    html += `<p class="muted" style="margin:0 0 0.5rem;font-size:0.85rem">${plan.message || ""}</p>`;
    if (plan.mode === "ingredient_fallback" && meals.length) {
      html += `<p class="meal-fallback-flag">Ingredient fallback — mixed pantry plate, not a library recipe.</p>`;
    }
    (plan.pantry_prompts || []).forEach((prompt) => {
      const name = (prompt && (prompt.name || prompt.id)) || "Item";
      html += `<p class="meal-pantry-prompt">Still have this? ${name}</p>`;
    });
    if (plan.serving_grams_nudge) {
      html += `<p class="meal-grams-nudge">${plan.serving_grams_nudge}</p>`;
    }
    if (honesty.length) {
      html += `<ul class="meal-honesty">`;
      honesty.forEach((h) => {
        const level = h && h.level === "warn" ? "warn" : "muted";
        const text = (h && h.text) || "";
        if (!text) return;
        html += `<li class="${level}">${text}</li>`;
      });
      html += `</ul>`;
    }
    html += `<div class="meal-plan-totals-row">
      <div class="meal-plan-totals compact">
        <div class="meal-plan-totals-label">Planned add</div>
        ${invMacroStrip(pt, true)}
      </div>
      <div class="meal-plan-totals remaining compact">
        <div class="meal-plan-totals-label">After plan remaining</div>
        ${invMacroStrip(ra, true)}
      </div>
    </div>`;
    html += mealPlanMicroVsTarget(plan);
    if (!meals.length) {
      const remB = plan.remaining_before_plan || {};
      const remCals = Number(remB.calories);
      const remP = Number(remB.protein_g);
      const emptyHonesty = (honesty.find((h) => h && h.kind === "empty_plan") || {}).text;
      if (emptyHonesty) {
        if (!html.includes(emptyHonesty)) {
          html += `<p class="meal-honesty-empty">${emptyHonesty}</p>`;
        }
      } else if (
        Number.isFinite(remCals) &&
        Number.isFinite(remP) &&
        remCals < 150 &&
        remP < 20
      ) {
        html += `<p class="muted">Day is essentially full (≈${fmtNumShort(
          remCals
        )} kcal / ${fmtNumShort(remP)}g protein left) — nothing useful to add from stock.</p>`;
      } else if (plan.pantry_dark || notes.empty_plan_reason === "pantry_unavailable") {
        if (!/Pantry unavailable/i.test(plan.message || "")) {
          html += `<p class="muted">Pantry unavailable</p>`;
        }
      } else if (plan.stocked_count === 0) {
        if (!/No in-stock/i.test(plan.message || "")) {
          html += `<p class="muted">No in-stock items</p>`;
        }
      }
    } else {
      // Vertical snap carousel: one meal bucket visible at a time (balances height vs Today so far)
      let mealSlides = "";
      meals.forEach((m, mi) => {
        const items = m.items || [];
        let slides = "";
        const mealItemHtml = (it) => {
          const serve = formatPlanPortion(it);
          return `<div class="inv-slide meal-item compact">
            <div class="meal-item-name">${it.name || "Item"}</div>
            <div class="meal-item-meta muted">${serve}</div>
            ${invMacroStrip(it, true)}
          </div>`;
        };
        let ii = 0;
        while (ii < items.length) {
          if (items[ii] && items[ii].group_id === "eggs") {
            const group = [];
            while (ii < items.length && items[ii] && items[ii].group_id === "eggs") {
              group.push(items[ii]);
              ii += 1;
            }
            const gLabel =
              (m.egg_pair && m.egg_pair.label) ||
              group[0].group_label ||
              "Whole eggs + egg whites";
            slides += `<div class="meal-egg-group" data-group="eggs">
              <div class="meal-egg-group-label">${gLabel}</div>
              ${group.map(mealItemHtml).join("")}
            </div>`;
          } else {
            slides += mealItemHtml(items[ii]);
            ii += 1;
          }
        }
        const cid = `meal-carousel-${mi}`;
        const clock = mealBucketClock(m);
        const clockBit = clock
          ? ` · <span class="meal-bucket-time">${clock}</span>`
          : "";
        const rec = m.recipe && isDish(m.recipe) ? m.recipe : null;
        const recipeId = rec ? rec.id || m.recipe_id || "" : m.recipe_id || "";
        const recipeName = rec ? rec.name || m.recipe_name || "" : m.recipe_name || "";
        const dishServings = Number(m.servings) || 1;
        let bodyHtml;
        if ((recipeName || recipeId) && typeof window.recipeMealCardHtml === "function") {
          bodyHtml = window.recipeMealCardHtml(Object.assign({ slot_index: mi }, m, rec ? { recipe: rec } : {}));
        } else if (rec && recipeName) {
          const dishMacros = rec.macros_per_serving || m.totals || {};
          const serveLabel =
            dishServings === 1 ? "1 serving" : `${dishServings} servings`;
          bodyHtml = `<button type="button" class="inv-slide meal-item compact meal-recipe-item" data-action="recipe-open" data-id="${invEscapeAttr(
            recipeId
          )}">
            <div class="meal-item-name">${recipeName}</div>
            <div class="meal-item-meta muted">${serveLabel}</div>
            ${invMacroStrip(dishMacros, true)}
            ${invMicroStrip(dishMacros, true)}
          </button>`;
        } else if (items.length) {
          bodyHtml = invCarouselShell(cid, slides, "No items");
        } else {
          bodyHtml = `<p class="muted" style="margin:0.35rem 0 0">No items.</p>`;
        }
        const countBit =
          rec && recipeName
            ? ""
            : ` · ${items.length} item${items.length === 1 ? "" : "s"}`;
        const headMacros =
          rec && recipeName ? "" : invMacroStrip(m.totals || {}, true);
        mealSlides += `<div class="meal-vslide meal-bucket" data-meal-idx="${mi}">
          <div class="meal-bucket-head">
            <div class="title">${m.label || "Meal"}${clockBit}${countBit}</div>
            ${headMacros}
          </div>
          ${bodyHtml}
        </div>`;
      });
      html += `<div class="meal-vcarousel-shell">
        <div class="meal-vcarousel-meta muted">
          <span id="meal-vcarousel-label">${meals.length} meal${
        meals.length === 1 ? "" : "s"
      } · one at a time</span>
        </div>
        <div class="meal-vcarousel-row">
          <button type="button" class="inv-carousel-nav meal-vcarousel-nav prev" data-action="carousel-nav" data-carousel="meal-plan-vcarousel" data-dir="-1" data-axis="y" aria-label="Previous meal">▴</button>
          <div class="meal-vcarousel" id="meal-plan-vcarousel" data-axis="y" tabindex="0" role="region" aria-label="Planned meals">
            <div class="meal-vcarousel-track">
              ${mealSlides}
            </div>
          </div>
          <button type="button" class="inv-carousel-nav meal-vcarousel-nav next" data-action="carousel-nav" data-carousel="meal-plan-vcarousel" data-dir="1" data-axis="y" aria-label="Next meal">▾</button>
        </div>
      </div>`;
    }
    html += `</div>`;
    box.innerHTML = html;
  }

  function liveFingerprint(data) {
    const rec = data.recovery || {};
    const health = data.health || {};
    const sleep = (health.sleep || []).slice(-1)[0] || {};
    const hydr = (health.hydration || []).slice(-1)[0] || {};
    const nut = (health.nutrition || []).slice(-1)[0] || {};
    const sessions = data.sessions || [];
    const last = sessions[0] || {};
    return JSON.stringify({
      recScore: rec.score,
      recLabel: rec.label,
      sleepH: sleep.sleep_hours,
      sleepD: sleep.date,
      hydrMl: hydr.water_ml,
      hydrD: hydr.date,
      cals: nut.calories,
      protein: nut.protein_g,
      nutD: nut.date,
      foodN: (health.food_logs || []).length,
      sessN: sessions.length,
      lastSess: `${last.date || ""}:${last.session_type || ""}`,
      healthErr: health.error || "",
    });
  }

  function render(data, opts) {
    const quiet = !!(opts && opts.quiet);
    state = data;
    try {
      if (window.FitDashBiomarkers) window.FitDashBiomarkers.render(data);
    } catch (_) {
      /* biomarkers tab must never break the dashboard */
    }
    if (!quiet) clearAlerts();

    const rec = data.recovery || {};
    // Battery first: it owns the #recovery-badge slot (right of the battery,
    // under the "full at wake" hint).
    renderSleepBatteryMini(
      (rec && rec.sleep_battery) || data.sleep_battery || null
    );
    if ($("recovery-badge")) {
      $("recovery-badge").innerHTML = recoveryBadgeInner(rec);
    }
    if ($("recovery-why")) {
      const why = rec.score == null ? recoveryMissingWhy(rec) : "";
      $("recovery-why").textContent = why;
    }
    try {
      if (window.FitDashTrainingDays) window.FitDashTrainingDays.render(data);
    } catch (_) {
      /* the training-days bar must never break the dashboard */
    }
    const reasons = $("recovery-reasons");
    if (reasons) {
      reasons.innerHTML = "";
      // Cap reasons so the mini battery does not force the card taller
      (rec.reasons || []).slice(0, 4).forEach((r) => {
        const li = document.createElement("li");
        li.textContent = r;
        reasons.appendChild(li);
      });
    }

    const meta = data.meta || {};
    const loadMs = meta.load_ms != null ? ` · ${meta.load_ms}ms` : "";
    const cache = meta.cache || {};
    const hCache = cache.health || {};
    const gCache = cache.github || {};
    const cacheBits = [];
    if (hCache.used_cache) {
      const age = hCache.age_sec != null ? `${Math.round(hCache.age_sec / 60)}m old` : "cached";
      cacheBits.push(`health ${age}`);
    } else if (hCache.refreshed) {
      cacheBits.push("health refreshed");
    }
    if (gCache.used_cache) {
      const age = gCache.age_sec != null ? `${Math.round(gCache.age_sec / 60)}m old` : "cached";
      cacheBits.push(`github ${age}`);
    } else if (gCache.refreshed) {
      cacheBits.push("github refreshed");
    }
    const ttlMin = meta.cache_ttl_sec ? Math.round(meta.cache_ttl_sec / 60) : 60;
    const cacheNote = cacheBits.length
      ? ` · cache: ${cacheBits.join(", ")} (ttl ${ttlMin}m; Refresh data forces pull)`
      : ` · cache ttl ${ttlMin}m`;
    const tzBit = meta.timezone ? ` · tz ${meta.timezone}` : "";
    const todayBit = meta.local_today ? ` · today ${meta.local_today}` : "";
    $("meta-line").textContent =
      `source=${meta.source || "?"} · generated ${meta.generated_at || ""}${loadMs}${cacheNote}${todayBit}${tzBit}`;

    // Colored macro tiles: left = today so far, right = daily target
    renderNutritionStatTiles(data.nutrition_store);
    // Full-width pacing (above chips) + in/out delta (below chips)
    renderCalorieBars(data);
    renderHydrationBars(data);
    renderCoachCard(data);
    // Mirror cache meta onto mobile admin card
    if ($("mobile-meta-line") && $("meta-line")) {
      $("mobile-meta-line").textContent = $("meta-line").textContent;
    }

    if (data.health && data.health.error) {
      const err = String(data.health.error || "");
      const needsAuth =
        /token|refresh|oauth|credentials|invalid_grant|401|403/i.test(err);
      // Auth toasts once per browser session — sticky toast every load was noisy
      // while cache still held an old HTTP 400 after a successful re-auth.
      const authKey = "fitdash_gh_auth_toast";
      if (needsAuth) {
        if (!sessionStorage.getItem(authKey)) {
          sessionStorage.setItem(authKey, "1");
          showAlert(
            "Google Health sign-in expired — More → Reconnect Google Health, then Refresh data.",
            "warn"
          );
        }
        $("health-note").textContent =
          "Google Health auth needs attention — More → Reconnect Google Health, then Refresh data. Cached health still shown.";
      } else {
        showAlert(`Google Health: ${err}`, "warn");
        $("health-note").textContent =
          "Some Google Health streams failed or need extra OAuth scopes (nutrition / activity). Recovery still uses available data.";
      }
    } else if (!(data.health && data.health.weight && data.health.weight.length)) {
      try {
        sessionStorage.removeItem("fitdash_gh_auth_toast");
      } catch (_) {
        /* ignore */
      }
      $("health-note").textContent = "No weight samples returned for the recent window.";
    } else {
      try {
        sessionStorage.removeItem("fitdash_gh_auth_toast");
      } catch (_) {
        /* ignore */
      }
      $("health-note").textContent = `Google Health connected · ${data.health.weight.length} weight pts, ${(data.health.sleep || []).length} sleep nights.`;
    }
    syncRecoveryNotes();
    if ($("nutrition-note")) {
      const note = $("nutrition-note");
      const n = ((data.health && data.health.nutrition) || []).length;
      const h = ((data.health && data.health.hydration) || []).length;
      const b = ((data.health && data.health.calories_burned) || []).length;
      const scaleMount = $("energy-scale-mount");
      if (!n && !h && !b) {
        note.innerHTML =
          `<p class="chart-summary-empty">No nutrition/hydration yet — re-connect Google Health to grant nutrition + activity scopes, and log food/water in Fitbit/Google Health.</p>`;
        if (scaleMount) scaleMount.innerHTML = "";
      } else {
        // Cumulative intake − burned over the same window as the chart.
        // Days with both series present only, so the sum matches the shaded bands.
        const spanDays = CAL_IN_OUT_SPAN_DAYS;
        const end = new Date();
        end.setHours(0, 0, 0, 0);
        const z = (x) => String(x).padStart(2, "0");
        const labels = [];
        for (let i = spanDays - 1; i >= 0; i--) {
          const d = new Date(end);
          d.setDate(d.getDate() - i);
          labels.push(
            `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}`
          );
        }
        // Today's open civil day (partial) is never paired as a full day,
        // and null kcal is missing, not 0 (Number(null) === 0).
        const fullDayRows = (rows) =>
          (rows || []).filter(
            (row) => row && !row.partial && row.calories != null && row.calories !== ""
          );
        const intakeBy = Object.fromEntries(
          fullDayRows(data.health && data.health.nutrition).map((row) => [
            String(row.date).slice(0, 10),
            Number(row.calories),
          ])
        );
        const burnedBy = Object.fromEntries(
          fullDayRows(data.health && data.health.calories_burned).map((row) => [
            String(row.date).slice(0, 10),
            Number(row.calories),
          ])
        );
        let cumDelta = 0;
        let pairDays = 0;
        let sumIn = 0;
        let sumOut = 0;
        const pairedNet = {};
        labels.forEach((day) => {
          const vin = intakeBy[day];
          const vout = burnedBy[day];
          if (
            vin == null ||
            vout == null ||
            Number.isNaN(vin) ||
            Number.isNaN(vout)
          ) {
            return;
          }
          sumIn += vin;
          sumOut += vout;
          cumDelta += vin - vout;
          pairedNet[day] = vin - vout;
          pairDays += 1;
        });
        const rounded = Math.round(cumDelta);
        let deltaClass = "chip-balance";
        let deltaLabel = "Balance";
        let deltaVal = "±0 kcal";
        if (pairDays > 0 && rounded > 0) {
          deltaClass = "chip-surplus";
          deltaLabel = "Cumulative surplus";
          deltaVal = `+${rounded.toLocaleString()} kcal`;
        } else if (pairDays > 0 && rounded < 0) {
          deltaClass = "chip-deficit";
          deltaLabel = "Cumulative deficit";
          deltaVal = `${rounded.toLocaleString()} kcal`;
        } else if (pairDays === 0) {
          deltaLabel = "Cumulative";
          deltaVal = "—";
        }
        const goalHint = [
          (data.nutrition_store && data.nutrition_store.targets && data.nutrition_store.targets.notes) ||
            "",
          (data.workout_store && data.workout_store.goals && data.workout_store.goals.goal) ||
            "",
          (data.workout_store && data.workout_store.goals && data.workout_store.goals.notes) ||
            "",
        ].join(" ");
        const align = energyWeightAlignment({
          cumDeltaKcal: pairDays > 0 ? cumDelta : null,
          pairDays,
          weights: (data.health && data.health.weight) || [],
          windowStart: labels[0],
          windowEnd: labels[labels.length - 1],
          goalHint,
        });
        const scaleExt = energyScaleExtension({
          labels,
          pairedNet,
          intakeRows: (data.health && data.health.nutrition) || [],
          burnedRows: (data.health && data.health.calories_burned) || [],
          foodLogRows: (data.health && data.health.food_logs) || [],
          weights: (data.health && data.health.weight) || [],
        });
        const scaleExtra = energyScaleExtra(scaleExt);

        let alignHtml = "";
        if (align) {
          const expSign = align.expectedLb >= 0 ? "+" : "";
          const actSign = align.actualLb >= 0 ? "+" : "";
          const statusLabel =
            align.status === "aligned"
              ? "Lines up"
              : align.status === "divergent"
                ? "Does not line up"
                : "Partial match";
          const statusClass =
            align.status === "aligned"
              ? "align-ok"
              : align.status === "divergent"
                ? "align-bad"
                : "align-warn";
          alignHtml = `
            <div class="energy-weight-insight ${statusClass}">
              <div class="ewi-header">
                <span class="ewi-title">Energy vs scale · ${spanDays}d</span>
                <span class="ewi-badge">${statusLabel}</span>
              </div>
              <div class="chart-summary-row ewi-metrics">
                <div class="chart-summary-chip">
                  <span class="chip-k">From calories</span>
                  <span class="chip-v">${expSign}${align.expectedLb.toFixed(1)} lb</span>
                  <span class="chip-s">expected · ~3,500 kcal/lb</span>
                </div>
                <div class="chart-summary-chip">
                  <span class="chip-k">On scale</span>
                  <span class="chip-v">${actSign}${align.actualLb.toFixed(1)} lb</span>
                  <span class="chip-s">${align.first.date} → ${align.last.date}</span>
                </div>
                <div class="chart-summary-chip">
                  <span class="chip-k">Gap</span>
                  <span class="chip-v">${align.residualLb >= 0 ? "+" : ""}${align.residualLb.toFixed(1)} lb</span>
                  <span class="chip-s">scale − expected</span>
                </div>
              </div>
              <div class="ewi-extra">${scaleExtra}</div>
              <ul class="ewi-advice">
                ${align.advice.map((a) => `<li>${a}</li>`).join("")}
              </ul>
            </div>
          `;
        } else if (pairDays >= 5) {
          alignHtml = `
            <div class="energy-weight-insight align-warn">
              <div class="ewi-header">
                <span class="ewi-title">Energy vs scale · ${spanDays}d</span>
                <span class="ewi-badge">Need weigh-ins</span>
              </div>
              <p class="chart-summary-meta" style="margin:0">
                Log at least two weigh-ins ≥5 days apart in this window to compare the cumulative calorie balance to scale change.
              </p>
              <div class="ewi-extra">${scaleExtra}</div>
            </div>
          `;
        } else if (scaleExtra) {
          alignHtml = `
            <div class="energy-weight-insight align-warn">
              <div class="ewi-header">
                <span class="ewi-title">Energy vs scale · ${spanDays}d</span>
                <span class="ewi-badge">Calibrating</span>
              </div>
              <div class="ewi-extra">${scaleExtra}</div>
            </div>
          `;
        }

        note.innerHTML = `
          <div class="chart-summary-row">
            <div class="chart-summary-chip chip-in">
              <span class="chip-k">Σ intake</span>
              <span class="chip-v">${
                pairDays > 0 ? Math.round(sumIn).toLocaleString() : "—"
              }</span>
              <span class="chip-s">kcal · ${spanDays}d window</span>
            </div>
            <div class="chart-summary-chip chip-out">
              <span class="chip-k">Σ burned</span>
              <span class="chip-v">${
                pairDays > 0 ? Math.round(sumOut).toLocaleString() : "—"
              }</span>
              <span class="chip-s">kcal · ${spanDays}d window</span>
            </div>
            <div class="chart-summary-chip ${deltaClass}">
              <span class="chip-k">${deltaLabel}</span>
              <span class="chip-v">${deltaVal}</span>
              <span class="chip-s">${
                pairDays > 0
                  ? `${pairDays} days with both in &amp; out`
                  : "Need paired intake + burned days"
              }</span>
            </div>
          </div>
          <p class="chart-summary-meta">
            Rolling ${spanDays}d · ${n} civil days · ${b} burned days · lines = 7-day avg · points = daily · green band = surplus · red band = deficit
          </p>
        `;
        if (scaleMount) scaleMount.innerHTML = alignHtml;
      }
    }

    if (meta.error) {
      showAlert(`Lift source note: ${meta.error}`, "warn", { persist: true });
    }

    renderCharts(data);
    // Steps chart (trends-steps.js) refreshes with each dashboard render.
    if (window.FitDashTrendsSteps) window.FitDashTrendsSteps.refresh();
    // Charts built while Trends is display:none measure wrong on phone — fix after paint
    requestAnimationFrame(() => {
      requestAnimationFrame(() => resizeAllCharts());
    });
    renderHistory(data.sessions || []);
    renderInventory(data.nutrition_store);
    renderInventorySuggestions(data.nutrition_store);
    renderInventoryRemovals(data.nutrition_store);
    renderRecipes(data.nutrition_store);
    renderTargetsAndRemaining(data.nutrition_store);
    renderFoodLogsToday(data.nutrition_store);
    // Auto meal plan is computed server-side on every dashboard load
    if (data.nutrition_store && data.nutrition_store.meal_plan) {
      renderMealPlan(data.nutrition_store.meal_plan);
    }
    renderFoodCoach(data.coach, data.nutrition_store);
    renderHsa(data.hsa);
    renderLabsPanel(data.nutrition_store);
    renderExerciseCatalog(data.workout_store);
    renderMuscleSuggestions(data.workout_store);
    renderEquipmentInventory(data.workout_store);
    renderWorkoutGoals(data.workout_store);
    if (data.workout_store && data.workout_store.plan) {
      renderWorkoutPlan(data.workout_store.plan);
    }
    renderTodayHub(data);
    renderGuardrails(data);
  }

  /** Civil day of the last successful /api/daily-tasks sync in this page. */
  let lastQuestSyncedDay = "";
  /** Last GT-backed quest payload — Refresh data must not wipe task ids. */
  let lastSyncedDailyTasks = null;
  /** Food-log fingerprint last written onto meal-plan GT items this page. */
  let lastSyncedFoodLogsFp = "";
  /** ms of the last successful /api/daily-tasks sync. A home-screen PWA stays
   * alive for hours, so a same-day payload must not stick forever (#1304). */
  let lastQuestSyncAt = 0;
  const QUEST_RESYNC_MS = 5 * 60 * 1000;

  function escQuest(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function questCardParts(it, label) {
    const item = it || {};
    const text = label == null ? String(item.title || "") : String(label || "");
    const slug = String(item.slug || "").toLowerCase();
    let nameLine = text;
    let subLine = "";
    let cueLine = "";
    if (slug === "train-session") {
      const parts = splitSessionTitle(item.title || text);
      nameLine = item.name || parts.name || text;
      subLine = parts.sub || "";
    } else if (slug.indexOf("ex-") === 0 || item.rx_text) {
      const split = splitLiftTitle(item.title || text);
      let rx = item.rx_text || (slug.indexOf("ex-") === 0 ? split.rx : "") || "";
      cueLine = item.cue || "";
      if (!cueLine && rx.indexOf(" \u00b7 ") !== -1) {
        const bits = rx.split(" \u00b7 ");
        rx = bits.shift() || "";
        cueLine = bits.join(" \u00b7 ");
      }
      nameLine = item.name || (rx ? split.name : text);
      subLine = rx;
    }
    const spoken = subLine ? `${nameLine}, ${subLine}` : text;
    const html = subLine
      ? `<span class="quest-card-text"><span class="quest-card-name">${escQuest(nameLine)}</span>` +
        `<span class="quest-card-sub">${escQuest(subLine)}</span>` +
        (cueLine ? `<span class="quest-card-sub quest-card-cue">${escQuest(cueLine)}</span>` : "") +
        `</span>`
      : `<span class="quest-card-text">${escQuest(nameLine)}</span>`;
    return { html: html, spoken: spoken };
  }

  function isFitdashOwnedQuestGroup(group) {
    const g = String(group || "").trim().toLowerCase();
    return (
      g === "training" ||
      g === "train" ||
      g === "cardio" ||
      g === "nutrition" ||
      g === "hydration" ||
      g === "shopping" ||
      g === "sleep" ||
      g === "recovery"
    );
  }

  function questGtSyncEnabled(daily) {
    const d =
      daily ||
      (typeof state !== "undefined" && state && state.daily_tasks) ||
      {};
    return d.quest_gt_sync !== false;
  }

  function questLeafIds(item, group, dailyListId, gtSyncOn) {
    const it = item || {};
    const g = group || {};
    const tid = String(it.task_id || it.id || "").trim();
    const lid = String(it.list_id || g.list_id || dailyListId || "").trim();
    const pid = String(g.task_id || g.id || "").trim();
    const slug = String(it.slug || "").trim();
    const grp = String((g && g.group) || it.group || "").trim();
    const syncOn = gtSyncOn !== false;
    const localReady = !syncOn && isFitdashOwnedQuestGroup(grp) && !!slug;
    return { tid, lid, pid, slug, group: grp, ready: !!(tid && lid) || localReady };
  }

  const QUEST_SYNC_FAIL = "Could not sync quests with Google Tasks";
  const QUEST_LOCAL_NOTE = "Local · complete here";
  let questSyncUi = { status: "idle", error: "" };
  let questSyncInFlight = null;

  function dailyHasReadyLeaf(daily) {
    const listId = (daily && daily.list_id) || "";
    const gtSyncOn = questGtSyncEnabled(daily);
    if (!gtSyncOn) {
      if (daily && (daily.ok === false || daily.error || daily.sync_failed)) return false;
      return true;
    }
    for (const g of (daily && daily.groups) || []) {
      for (const it of g.open_items || g.items || []) {
        if (it && !it.completed && questLeafIds(it, g, listId, gtSyncOn).ready) return true;
      }
    }
    return false;
  }

  function questFallbackActions() {
    return (
      (state && state.coach && state.coach.today && state.coach.today.actions) ||
      []
    );
  }

  /** Match server looks_like_lift_quest: training/ex-* leaves, not meals or session titles. */
  function looksLikeLiftQuest(group, title, slug) {
    const g = String(group || "").trim().toLowerCase();
    const slugL = String(slug || "").trim().toLowerCase();
    const titleS = String(title || "").trim();
    if (
      g === "nutrition" ||
      g === "hydration" ||
      g === "shopping" ||
      g === "sleep" ||
      g === "recovery" ||
      g === "other"
    ) {
      return false;
    }
    if (/^(already trained today|complete today|rest day|protect |cover remaining|eat through|eat:)/i.test(titleS)) {
      return false;
    }
    if (slugL.startsWith("ex-")) return true;
    if ((g === "training" || g === "train") && titleS) return true;
    return false;
  }

  /** Build quest body HTML (sync note + groups) — never includes the collapsible shell. */
  function buildDailyQuestBodyHtml(groups, { syncing, err, src, listId, failed, gtSyncOn }) {
    let html = "";
    const localMode = gtSyncOn === false;
    if (syncing) {
      html += localMode
        ? `<p class="muted quest-sync-note">Loading quests…</p>`
        : `<p class="muted quest-sync-note">Syncing with Google Tasks…</p>`;
    } else if ((failed || err) && gtSyncOn !== false) {
      html += `<p class="quest-sync-note quest-sync-error">${QUEST_SYNC_FAIL}</p>`;
      if (err && String(err) !== QUEST_SYNC_FAIL) {
        html += `<p class="muted quest-sync-note">${escQuest(err)}</p>`;
      }
      html += `<button type="button" class="quest-sync-retry" data-quest-retry>Retry sync</button>`;
    } else if (localMode) {
      html += `<p class="muted quest-sync-note">${QUEST_LOCAL_NOTE}</p>`;
    } else if (src === "google_tasks") {
      html += `<p class="muted quest-sync-note">Fitness list · complete here or in Google Tasks</p>`;
    }

    groups.forEach((g) => {
      const gDone = g.done || 0;
      const gTot = g.total || 0;
      const allItems = g.items || g.open_items || [];
      const open = allItems.filter((x) => !x.completed);
      const trainingGroup = String(g.group || "") === "training";
      const visible = allItems.filter((x) => {
        if (!x.completed) return true;
        if (String(x.slug || "").toLowerCase() === "train-session") return true;
        return looksLikeLiftQuest(g.group || x.group, x.title, x.slug);
      });
      const emoji = g.emoji || "✓";
      const groupCleared = trainingGroup
        ? !!g.completed
        : g.completed || !open.length;
      const isSleepStrip = String(g.group || "") === "sleep";
      html += `<div class="quest-group${groupCleared ? " is-done" : ""}${isSleepStrip ? " quest-group-sleep-strip" : ""}" data-group="${escQuest(g.group || "")}">
        <div class="quest-group-head">
          <span class="quest-group-emoji">${emoji}</span>
          <span class="quest-group-title">${escQuest(g.title || g.group || "Group")}</span>
          <span class="quest-group-prog">${gDone}/${gTot}</span>
        </div>`;
      if (trainingGroup) {
        const wPlan = (typeof state !== "undefined" && state && state.workout_store && state.workout_store.plan) || (typeof state !== "undefined" && state && state.coach && state.coach.today && state.coach.today.workout) || null;
        const stLabel = wPlan && wPlan.session_type ? String(wPlan.session_type).toUpperCase() : "";
        html += `<div class="today-training-merge-bar muted">
          <span>${stLabel ? `Today's ${escQuest(stLabel)} workout · one-tap logs to session store` : "Today's workout · one-tap logs to session store"}</span>
        </div>`;
      }
      if (!visible.length) {
        html += `<div class="quest-group-done">Cleared ✓</div>`;
      } else {
        // Bucket by meal_label for nutrition
        const byMeal = {};
        const noMeal = [];
        visible.forEach((it) => {
          if (it.meal_label) {
            (byMeal[it.meal_label] = byMeal[it.meal_label] || []).push(it);
          } else noMeal.push(it);
        });
        const renderCard = (it, g) => {
          const { tid, lid, pid, ready } = questLeafIds(it, g, listId, !localMode);
          const sessionUndo =
            String(g.group || "") === "training" &&
            String(it.slug || "").toLowerCase() === "train-session" &&
            !!g.completed;
          const done = !!it.completed || sessionUndo;
          const liftDone = done && looksLikeLiftQuest(g.group || it.group, it.title, it.slug);
          // Strip redundant "Next meal: " prefix if already under meal header
          let label = it.title || "";
          if (it.meal_label && label.startsWith(it.meal_label + ":")) {
            label = label.slice(it.meal_label.length + 1).trim();
          }
          const verb = liftDone ? "Uncheck" : "Complete";
          const card = questCardParts(it, label);
          // Leaf with task_id + list_id is a real control (never native disabled —
          // disabled buttons drop clicks so document delegation cannot bind them).
          const isUnloggedQuest =
            !done &&
            String(it.slug || "").indexOf("ex-") === 0 &&
            (it.load_source === "unlogged" || (it.rx && it.rx.weight_lbs == null));
          const qUnitHint = it.weight_unit_hint || (isUnloggedQuest ? catalogUnitHint(it.name || label) : "");
          const startBtnHtml = isUnloggedQuest
            ? `<div class="inline-start-weight" data-start-wrap="${escQuest(it.name || label)}">
                <button type="button" class="btn-set-start-weight" data-inline-start-weight
                  data-lift-name="${escQuest(it.name || label)}"
                  data-lift-reps="${escQuest(String((it.rx && it.rx.reps) || ""))}"
                  data-lift-sets="${escQuest(String((it.rx && it.rx.sets) || ""))}"
                  data-unit-hint="${escQuest(qUnitHint)}">Set starting weight</button>
                <span class="unit-hint">(${escQuest(qUnitHint)})</span>
              </div>`
            : "";
          return `<button type="button" class="quest-card${ready ? "" : " quest-card-pending"}${done ? " is-done" : ""}"
            data-task-id="${escQuest(tid)}" data-list-id="${escQuest(lid)}" data-parent-id="${escQuest(pid)}"
            data-group="${escQuest(g.group || "")}" data-title="${escQuest(it.title || "")}"
            data-slug="${escQuest(it.slug || "")}"
            ${ready ? "" : 'aria-disabled="true"'} aria-pressed="${done ? "true" : "false"}"
            aria-label="${verb}: ${escQuest(card.spoken)}">
            <span class="quest-card-mark" aria-hidden="true"></span>
            ${card.html}
          </button>${startBtnHtml}`;
        };
        Object.keys(byMeal).forEach((mealLab) => {
          html += `<div class="quest-meal-bucket">
            <div class="quest-meal-label">${mealLab}</div>
            <div class="quest-card-row">`;
          byMeal[mealLab].forEach((it) => {
            html += renderCard(it, g);
          });
          html += `</div></div>`;
        });
        if (noMeal.length) {
          html += `<div class="quest-card-row">`;
          noMeal.forEach((it) => {
            html += renderCard(it, g);
          });
          html += `</div>`;
        }
      }
      html += `</div>`;
    });
    return html;
  }

  /** Apply collapseOpen.quests to existing head/body without replacing the shell. */
  function applyQuestsCollapseDom(root) {
    const el = root || $("today-actions") || document;
    const head =
      el.querySelector?.('[data-collapse="quests"]') ||
      document.querySelector('[data-collapse="quests"]');
    const body =
      el.querySelector?.('[data-collapse-body="quests"]') ||
      document.querySelector('[data-collapse-body="quests"]');
    if (!head && !body) return;
    const open = collapseOpen.quests !== false;
    if (head) {
      head.setAttribute("aria-expanded", open ? "true" : "false");
      head.classList.toggle("is-collapsed", !open);
    }
    if (body) body.hidden = !open;
  }

  /**
   * Polished daily quests — tap cards, meal subgroups, async GT sync.
   * Critical: once the collapsible shell exists, never replace it on re-render
   * (async GT sync was forcing quests open by rewriting the whole block).
   */
  function renderDailyPlanTasks(daily, fallbackActions) {
    const box = $("today-actions");
    if (!box) return;
    const groups = (daily && daily.groups) || [];
    const sum = (daily && daily.summary) || {};
    const err = daily && daily.error;
    const src = (daily && daily.source) || "";
    const gtSyncOn = questGtSyncEnabled(daily);
    const failed = !!(daily && (daily.sync_failed || questSyncUi.status === "failed"));
    const showGtFail = gtSyncOn !== false && (failed || !!err);
    const syncing =
      gtSyncOn !== false &&
      !failed &&
      daily &&
      daily.needs_sync &&
      src !== "google_tasks";
    const existing = box.querySelector(".daily-quests");

    if (!groups.length) {
      const acts = fallbackActions || [];
      if (!acts.length) {
        // Keep shell if user already collapsed it — only swap body note / wipe once
        if (existing) {
          const body = existing.querySelector('[data-collapse-body="quests"]');
          if (body) {
            body.innerHTML = showGtFail
              ? `<p class="quest-sync-note quest-sync-error">${QUEST_SYNC_FAIL}</p>` +
                (err && String(err) !== QUEST_SYNC_FAIL
                  ? `<p class="muted quest-sync-note">${escQuest(err)}</p>`
                  : "") +
                `<button type="button" class="quest-sync-retry" data-quest-retry>Retry sync</button>`
              : syncing
                ? `<p class="muted quest-sync-note">${gtSyncOn === false ? "Loading quests…" : "Syncing with Google Tasks…"}</p>`
                : `<p class="muted quest-sync-note">No open quests.</p>`;
          }
          applyQuestsCollapseDom(existing);
          return;
        }
        box.innerHTML = showGtFail
          ? `<p class="quest-sync-note quest-sync-error">${QUEST_SYNC_FAIL}</p>` +
            `<button type="button" class="quest-sync-retry" data-quest-retry>Retry sync</button>`
          : syncing
            ? `<p class="muted" style="font-size:0.82rem;margin:0">Syncing quests…</p>`
            : "";
        return;
      }
    }

    const done = sum.done != null ? sum.done : 0;
    const total = sum.total != null ? sum.total : 0;
    const pct = total > 0 ? Math.round((done / total) * 100) : 0;
    const bodyHtml = buildDailyQuestBodyHtml(groups, {
      syncing,
      err,
      src,
      failed,
      gtSyncOn,
      listId: (daily && daily.list_id) || "",
    });

    // Re-render path: update meter/count/body only — head + open/closed stay put
    if (existing) {
      const count = existing.querySelector(".daily-quests-count");
      if (count) count.textContent = `${done}/${total}`;
      const fill = existing.querySelector(".daily-quests-meter-fill");
      if (fill) fill.style.width = `${pct}%`;
      const body = existing.querySelector('[data-collapse-body="quests"]');
      if (body) body.innerHTML = bodyHtml;
      existing.classList.toggle("is-syncing", !!syncing);
      existing.classList.toggle("is-sync-failed", !!showGtFail);
      applyQuestsCollapseDom(existing);
      return;
    }

    // First paint only — bake current preference into shell
    const questsOpen = collapseOpen.quests !== false;
    box.innerHTML = `<div class="daily-quests${syncing ? " is-syncing" : ""}${showGtFail ? " is-sync-failed" : ""}">
      <button type="button" class="daily-quests-head collapsible-head${questsOpen ? "" : " is-collapsed"}" data-collapse="quests" aria-expanded="${questsOpen ? "true" : "false"}">
        <span class="collapsible-title">⚔ Daily quests</span>
        <span class="daily-quests-meter" aria-hidden="true"><span class="daily-quests-meter-fill" style="width:${pct}%"></span></span>
        <span class="muted daily-quests-count">${done}/${total}</span>
        <span class="collapse-chevron">▾</span>
      </button>
      <div class="collapsible-body" data-collapse-body="quests"${questsOpen ? "" : " hidden"}>
        ${bodyHtml}
      </div>
    </div>`;
  }

  function applyDailyTasks(daily) {
    if (state && daily && typeof daily === "object") {
      state.daily_tasks = daily;
      if (state.coach && state.coach.today) state.coach.today.daily_tasks = daily;
      if (
        daily.source === "google_tasks" &&
        daily.ok &&
        !daily.needs_sync &&
        !daily.sync_failed
      ) {
        lastSyncedDailyTasks = daily;
      }
    }
    renderDailyPlanTasks(daily, questFallbackActions());
    applyManualLogSessionPrefill(state);
  }

  function markQuestSyncFailed(message, daily) {
    const err = message || QUEST_SYNC_FAIL;
    questSyncUi = { status: "failed", error: err };
    const base = daily && typeof daily === "object" ? daily : (state && state.daily_tasks) || {};
    applyDailyTasks({
      ...base,
      ok: false,
      error: err,
      needs_sync: false,
      sync_failed: true,
      source: (base && base.source) || "local_preview",
      groups: (base && base.groups) || [],
    });
  }

  async function syncDailyTasksFromServer() {
    const current = (state && state.daily_tasks) || {};
    if (!questGtSyncEnabled(current)) return false;
    if (questSyncInFlight) return questSyncInFlight;
    const run = (async () => {
      questSyncUi = { status: "syncing", error: "" };
      applyDailyTasks({
        ...current,
        needs_sync: true,
        sync_failed: false,
        error: null,
      });
      try {
        const res = await fetch("/api/daily-tasks", {
          credentials: "same-origin",
          cache: "no-store",
        });
        const data = await res.json().catch(() => ({}));
        const daily = data && data.daily_tasks;
        const gate = daily && typeof daily === "object" ? daily : current;
        if (!questGtSyncEnabled(gate)) {
          if (daily && typeof daily === "object") {
            questSyncUi = { status: "ok", error: "" };
            applyDailyTasks({
              ...daily,
              needs_sync: false,
              sync_failed: false,
              error: null,
            });
          }
          return false;
        }
        if (!res.ok || !daily || typeof daily !== "object") {
          markQuestSyncFailed((data && data.error) || QUEST_SYNC_FAIL, current);
          return false;
        }
        if (dailyHasReadyLeaf(daily)) {
          questSyncUi = { status: "ok", error: "" };
          applyDailyTasks({ ...daily, needs_sync: false, sync_failed: false, error: null });
          return true;
        }
        markQuestSyncFailed(daily.error || data.error || QUEST_SYNC_FAIL, daily);
        return false;
      } catch (e) {
        if (!questGtSyncEnabled((state && state.daily_tasks) || current)) return false;
        markQuestSyncFailed((e && e.message) || QUEST_SYNC_FAIL, current);
        return false;
      }
    })();
    questSyncInFlight = run;
    try {
      return await run;
    } finally {
      if (questSyncInFlight === run) questSyncInFlight = null;
    }
  }

  function unlockQuestCard(btn) {
    if (!btn) return;
    btn.disabled = false;
    btn.removeAttribute("aria-busy");
    btn.classList.remove("is-completing");
  }

  function patchLocalQuestCompleted(taskId, completed, keys) {
    const tid = String(taskId || "").trim();
    const slug = String((keys && keys.slug) || "").trim();
    const groupName = String((keys && keys.group) || "").trim();
    if (!tid && !(slug && groupName)) return;
    const seen = new Set();
    const synced =
      typeof lastSyncedDailyTasks !== "undefined" ? lastSyncedDailyTasks : null;
    for (const daily of [state && state.daily_tasks, synced]) {
      if (!daily || seen.has(daily)) continue;
      seen.add(daily);
      for (const g of daily.groups || []) {
        let found = false;
        const gName = String(g.group || "").trim();
        for (const key of ["items", "open_items"]) {
          for (const it of g[key] || []) {
            const sameId = tid && String(it.task_id || it.id || "").trim() === tid;
            const sameLocal =
              !tid &&
              slug &&
              groupName &&
              String(it.slug || "").trim() === slug &&
              String(gName || it.group || "").trim() === groupName;
            if (sameId || sameLocal) {
              it.completed = !!completed;
              found = true;
            }
          }
        }
        if (g.items) {
          g.open_items = g.items.filter((x) => !x.completed);
          g.done = g.items.filter((x) => x.completed).length;
          g.total = g.items.length;
          if (String(g.group || "") === "training") {
            if (!completed) g.completed = false;
          } else {
            g.completed = g.total > 0 && g.done === g.total;
          }
        } else if (found) {
          g.done = Math.max(0, (g.done || 0) + (completed ? 1 : -1));
          if (g.total) g.done = Math.min(g.done, g.total);
          if (String(g.group || "") === "training") {
            if (!completed) g.completed = false;
          } else {
            g.completed = g.total > 0 && g.done === g.total;
          }
          g.open_items = (g.open_items || []).filter((x) => !x.completed);
        }
      }
      if (daily.summary) {
        let done = 0;
        let total = 0;
        for (const g of daily.groups || []) {
          done += g.done || 0;
          total += g.total || 0;
        }
        daily.summary.done = done;
        daily.summary.total = total;
      }
    }
  }

  function paintQuestMeter(groupEl) {
    const daily =
      (state && state.daily_tasks) ||
      (typeof lastSyncedDailyTasks !== "undefined" ? lastSyncedDailyTasks : null);
    const s = daily && daily.summary;
    if (s) {
      const pct = s.total ? Math.round((s.done / s.total) * 100) : 0;
      const count = document.querySelector(".daily-quests-count");
      if (count) count.textContent = `${s.done}/${s.total}`;
      const fill = document.querySelector(".daily-quests-meter-fill");
      if (fill) fill.style.width = `${pct}%`;
    }
    const prog = groupEl && groupEl.querySelector(".quest-group-prog");
    if (prog && groupEl) {
      const gName = (groupEl.getAttribute && groupEl.getAttribute("data-group")) || "";
      const g = ((daily && daily.groups) || []).find((x) => (x.group || "") === gName);
      if (g) prog.textContent = `${g.done || 0}/${g.total || 0}`;
    }
  }

  function applyQuestUncheckToSessions(sessions, log, today) {
    const list = Array.isArray(sessions) ? sessions : [];
    if (!log || log.action !== "uncheck_remove") return list;
    const name = String(log.name || "").trim().toLowerCase();
    if (!name) return list;
    const day = String(today || "").slice(0, 10);
    return list.map((sess) => {
      const sDay = String((sess && sess.date) || "").slice(0, 10);
      if (day && sDay && sDay !== day) return sess;
      const exercises = (sess && sess.exercises) || [];
      const idx = exercises.findIndex((ex) => {
        if (String((ex && ex.name) || "").trim().toLowerCase() !== name) return false;
        return !!(ex && (ex.quest_seeded || String(ex.raw || "").startsWith("quest-seeded:")));
      });
      if (idx < 0) return sess;
      return { ...sess, exercises: exercises.filter((_, i) => i !== idx) };
    });
  }

  function plannedExercisesFromState(src) {
    const slots = [
      src && src.coach && src.coach.today && src.coach.today.workout,
      src && src.workout_store && src.workout_store.plan,
      src && src.workout,
    ];
    for (let i = 0; i < slots.length; i++) {
      const rows = slots[i] && slots[i].exercises;
      if (Array.isArray(rows) && rows.length) return rows;
    }
    return [];
  }

  function pplSessionTypeFromState(data) {
    const src = data || state || {};
    const slots = [
      src.coach && src.coach.today && src.coach.today.workout,
      src.workout_store && src.workout_store.plan,
      src.workout,
      src.workout_store,
    ];
    const pick = (key) => {
      for (let i = 0; i < slots.length; i++) {
        const w = slots[i];
        if (!w) continue;
        const st = String(w[key] || (w.context && w.context[key]) || "")
          .trim()
          .toLowerCase();
        if (st === "push" || st === "pull" || st === "legs") return st;
      }
      return "";
    };
    return pick("session_type") || pick("next_session_type");
  }

  /**
   * Manual-log letter for today (#895). Quest title, then today's plan
   * letter. A rest day or a missing quest returns "".
   */
  function questSessionLetter(data) {
    function isRestQuestTitle(title) {
      return /^rest\s*\/\s*recover today\b/i.test(String(title || "").trim());
    }
    function isTrainSessionTitle(title) {
      return /^(complete today's|easy |rest \/ recover today|already trained today|(?:push|pull|legs) session complete)\b/i.test(
        String(title || "").trim()
      );
    }
    function pplLetterFromQuestTitle(title) {
      const text = String(title || "");
      if (isRestQuestTitle(text)) return "";
      const already = text.match(/already trained today\s*\(\s*(push|pull|legs)\s*\)/i);
      if (already) return String(already[1] || "").toLowerCase();
      const easy = text.match(/^easy\s+(push|pull|legs)\b/i);
      if (easy) return String(easy[1] || "").toLowerCase();
      const complete = text.match(/complete today's\s+(push|pull|legs)\b/i);
      if (complete) return String(complete[1] || "").toLowerCase();
      const done = text.match(/^(push|pull|legs) session complete\b/i);
      if (done) return String(done[1] || "").toLowerCase();
      return "";
    }
    function trainingQuestTitleFrom(src) {
      const daily =
        src.daily_tasks ||
        (src.coach && src.coach.today && src.coach.today.daily_tasks) ||
        null;
      const groups = (daily && daily.groups) || [];
      for (let gi = 0; gi < groups.length; gi++) {
        const g = groups[gi];
        if (!g || String(g.group || "").toLowerCase() !== "training") continue;
        const items = g.items || [];
        for (let i = 0; i < items.length; i++) {
          const it = items[i] || {};
          const slug = String(it.slug || "").toLowerCase();
          const title = String(it.title || it.text || "");
          if (slug === "train-session" || isTrainSessionTitle(title)) return title;
        }
      }
      const actions =
        (src.coach && src.coach.today && src.coach.today.actions) || [];
      for (let i = 0; i < actions.length; i++) {
        const act = actions[i] || {};
        const id = String(act.id || "").toLowerCase();
        const title = String(act.text || act.title || "");
        if (id === "train-session" || isTrainSessionTitle(title)) return title;
      }
      return null;
    }
    function planSessionLetterFrom(src) {
      const slots = [
        src.coach && src.coach.today && src.coach.today.workout,
        src.workout,
        src.workout_store && src.workout_store.plan,
      ];
      for (let i = 0; i < slots.length; i++) {
        const w = slots[i];
        if (!w) continue;
        if (w.is_rest_day) return "";
        const st = String(w.session_type || "").trim().toLowerCase();
        if (st === "rest") return "";
        if (st === "push" || st === "pull" || st === "legs") return st;
      }
      return "";
    }
    const src = data || {};
    const title = trainingQuestTitleFrom(src);
    if (title != null) {
      if (isRestQuestTitle(title)) return "";
      const fromTitle = pplLetterFromQuestTitle(title);
      if (fromTitle) return fromTitle;
    }
    return planSessionLetterFrom(src);
  }

  /** Set the log dropdown from today's quest unless the athlete already changed it. */
  function applyManualLogSessionPrefill(data) {
    const el = typeof $ === "function" ? $("session_type") : null;
    if (!el || (el.dataset && el.dataset.userPick === "1")) return;
    // Same-day guard: a date that already has a PPL session keeps that
    // session's letter, so a second log that day does not open the
    // rotation's next letter. An explicit dropdown pick (userPick) wins.
    const dateEl = typeof $ === "function" ? $("log-date") : null;
    const logDate = dateEl && dateEl.value ? String(dateEl.value).slice(0, 10) : "";
    const sameDay = loggedLetterForDate(data, logDate);
    const letter = sameDay || questSessionLetter(data);
    el.value = letter || "";
  }

  /** PPL letter already logged on day (latest close wins), or "". */
  function loggedLetterForDate(data, day) {
    const target = String(day || "").slice(0, 10);
    if (!target) return "";
    const sessions = (data && (data.sessions || (data.workout_store && data.workout_store.sessions))) || [];
    let best = "";
    let bestStamp = null;
    (sessions || []).forEach((s) => {
      if (!s || String(s.date || "").slice(0, 10) !== target) return;
      const st = String(s.session_type || "").trim().toLowerCase();
      if (st !== "push" && st !== "pull" && st !== "legs") return;
      const stamp = String(s.closed_at || s.created_at || "");
      if (bestStamp === null || stamp >= bestStamp) {
        best = st;
        bestStamp = stamp;
      }
    });
    return best;
  }

  /** `^Already trained today` with no working volume. Stored rows stay; the log hides them (#1110). */
  function isZeroVolumeStatusLog(ex) {
    const name = String((ex && (ex.name || ex.exercise)) || "").trim();
    if (!/^Already trained today\b/i.test(name)) return false;
    const sets = ex && ex.sets;
    if (Array.isArray(sets)) {
      for (let i = 0; i < sets.length; i++) {
        const st = sets[i] || {};
        const w = Number(st.weight_lbs);
        const n = Number(st.sets);
        const r = Number(st.reps);
        if (w > 0 && n > 0 && r > 0) return false;
      }
      return true;
    }
    const w = Number(ex && ex.weight_lbs);
    const n = Number(ex && ex.sets);
    const r = Number(ex && ex.reps);
    if (w > 0 && n > 0 && r > 0) return false;
    const vol = ex && ex.volume;
    if (vol != null && vol !== "" && Number(vol) > 0) return false;
    return true;
  }

  function loggedExercisesForDay(sessions, day) {
    const d = String(day || "").slice(0, 10);
    const out = [];
    (sessions || []).forEach((sess) => {
      if (!sess) return;
      const sDay = String(sess.date || "").slice(0, 10);
      if (d && sDay && sDay !== d) return;
      (sess.exercises || []).forEach((ex) => {
        if (ex && String(ex.name || "").trim() && !isZeroVolumeStatusLog(ex)) {
          out.push(ex);
        }
      });
    });
    return out;
  }

  function applyQuestUpsertToSessions(sessions, log, today) {
    const list = Array.isArray(sessions) ? sessions : [];
    if (!log || (log.action !== "upsert" && log.action !== "dedupe")) return list;
    const exercise = log.exercise && typeof log.exercise === "object" ? log.exercise : null;
    const name = String((exercise && exercise.name) || log.name || "").trim();
    if (!name || isZeroVolumeStatusLog(exercise || { name })) return list;
    const day = String(today || "").slice(0, 10);
    const st = String(log.session_type || "").trim().toLowerCase();
    const row = exercise || {
      name,
      quest_seeded: true,
      sets: [],
      raw: "quest-seeded:movement",
    };
    let foundDay = false;
    const next = list.map((sess) => {
      const sDay = String((sess && sess.date) || "").slice(0, 10);
      const sType = String((sess && sess.session_type) || "").trim().toLowerCase();
      if (day && sDay && sDay !== day) return sess;
      if (st && sType && sType !== st) return sess;
      foundDay = true;
      const exercises = (sess && sess.exercises) || [];
      if (exercises.some((ex) => String((ex && ex.name) || "").trim().toLowerCase() === name.toLowerCase())) {
        return sess;
      }
      return { ...sess, exercises: exercises.concat([row]) };
    });
    if (foundDay) return next;
    if (!day) return list;
    return [
      {
        date: day,
        session_type: st || "push",
        exercises: [row],
        notes: "",
      },
    ].concat(list);
  }

  /** Every stored set group, not only the first (#963). */
  function loggedLiftDetail(ex) {
    const sets = ex && Array.isArray(ex.sets) ? ex.sets : [];
    const parts = [];
    sets.forEach((st) => {
      if (!st || st.sets == null || st.reps == null) return;
      parts.push(formatRx(st.weight_lbs, st.reps, st.sets));
    });
    return parts.join(", ") || "movement logged";
  }

  function renderTodayLoggedLifts(data) {
    const box = typeof $ === "function" ? $("today-logged-lifts") : null;
    if (!box) return;
    const src = data || state || {};
    // Training day, not the civil date: a 03:30 ET lift is on yesterday's row.
    const today = questLogDayISO(src);
    const lifts = loggedExercisesForDay(src.sessions || [], today);
    if (!lifts.length) {
      box.innerHTML =
        `<p class="muted" style="margin:0.15rem 0 0;font-size:0.82rem">No lifts logged today yet. Complete a training quest to auto-log.</p>`;
      return;
    }
    const rows = lifts
      .map((ex) => {
        const detail = loggedLiftDetail(ex);
        return `<li><div class="title">${escQuest(ex.name)}</div><div class="meta quest-card-sub">${escQuest(detail)}</div></li>`;
      })
      .join("");
    box.innerHTML =
      `<div class="today-subh" style="font-size:0.8rem;margin-bottom:0.3rem">Logged today</div>` +
      `<ul class="session-list" style="margin:0">${rows}</ul>`;
  }

  function applyWorkoutLogToLocalState(log) {
    if (!log || !state) return;
    if (log.action !== "uncheck_remove" && log.action !== "upsert" && log.action !== "dedupe") {
      return;
    }
    // Paint the row the server wrote (workout_log.date), else the training day.
    const logDay = String(log.date || "").slice(0, 10);
    const today = /^\d{4}-\d{2}-\d{2}$/.test(logDay) ? logDay : questLogDayISO(state);
    if (log.action === "uncheck_remove") {
      state.sessions = applyQuestUncheckToSessions(state.sessions || [], log, today);
    } else {
      state.sessions = applyQuestUpsertToSessions(state.sessions || [], log, today);
    }
    if (typeof renderHistory === "function") renderHistory(state.sessions);
    if (typeof renderTodayLoggedLifts === "function") renderTodayLoggedLifts(state);
  }

  async function onDailyQuestClick(ev) {
    const btn = ev.target.closest && ev.target.closest(".quest-card");
    if (!btn || btn.classList.contains("is-completing")) return;
    const taskId = (btn.getAttribute("data-task-id") || "").trim();
    const listId = (btn.getAttribute("data-list-id") || "").trim();
    const parentId = (btn.getAttribute("data-parent-id") || "").trim();
    const groupEl = btn.closest && btn.closest(".quest-group");
    const questGroup = (
      btn.getAttribute("data-group")
      || (groupEl && groupEl.getAttribute && groupEl.getAttribute("data-group"))
      || ""
    ).trim();
    const questTitle = (btn.getAttribute("data-title") || "").trim();
    const questSlug = (btn.getAttribute("data-slug") || "").trim();
    const isLift = looksLikeLiftQuest(questGroup, questTitle, questSlug);
    const isTrainSession = questSlug.toLowerCase() === "train-session";
    const wantCompleted = !btn.classList.contains("is-done");
    if (!wantCompleted && !isLift && !isTrainSession) return;
    const todayWo =
      (state && state.coach && state.coach.today && state.coach.today.workout) || {};
    const pplType = pplSessionTypeFromState(state);
    const localToday = String(
      (state && state.meta && state.meta.local_today) ||
        (state && state.coach && state.coach.today && state.coach.today.date) ||
        ""
    ).slice(0, 10);
    const localReady =
      !questGtSyncEnabled(state && state.daily_tasks) &&
      isFitdashOwnedQuestGroup(questGroup) &&
      !!questSlug;
    // Leaf with both ids is a real control even if a stale pending/disabled paint remains.
    // GT-less FitDash-owned leaves complete locally when GT sync is off (#593).
    if (!taskId || !listId) {
      if (!localReady) {
        if (btn.getAttribute("aria-disabled") === "true" || btn.classList.contains("quest-card-pending")) {
          showAlert((state && state.daily_tasks && state.daily_tasks.error) || "Quest is not synced to Google Tasks yet", "err");
        }
        return;
      }
    }
    ev.preventDefault();
    btn.classList.remove("quest-card-pending");
    btn.removeAttribute("aria-disabled");
    btn.disabled = true;
    btn.classList.add("is-completing");
    btn.setAttribute("aria-busy", "true");
    const remaining = groupEl
      ? Array.from(groupEl.querySelectorAll(".quest-card:not(.is-completing):not(.is-done)"))
      : [];
    const siblingAllDone =
      wantCompleted &&
      remaining.length === 0 &&
      questGroup.toLowerCase() !== "training";
    try {
      const res = await fetch("/api/daily-tasks/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({
          list_id: listId,
          task_id: taskId,
          completed: wantCompleted,
          parent_id: parentId || null,
          sibling_all_done: siblingAllDone,
          group: questGroup || null,
          title: questTitle || null,
          slug: questSlug || null,
          // Quest board day (GT / local leaf key) only. The server does not
          // use it as the log date; lifts land on training_day (4 AM ET).
          quest_day: localToday || null,
          training_day: questLogDayISO(state),
          session_type: pplType || todayWo.session_type || null,
          planned_exercises:
            typeof plannedExercisesFromState === "function"
              ? plannedExercisesFromState(state)
              : [],
          next_session_type:
            pplType ||
            todayWo.next_session_type ||
            (todayWo.context && todayWo.context.next_session_type) ||
            null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        unlockQuestCard(btn);
        const hint =
          res.status === 405
            ? "method_not_allowed"
            : res.status === 404
              ? "complete_not_found"
              : data.error || (wantCompleted ? "Could not complete quest" : "Could not uncheck quest");
        showAlert(hint, "err");
        return;
      }
      const log = data.workout_log || {};
      const stock = data.inventory_stock || {};
      patchLocalQuestCompleted(taskId, wantCompleted, {
        slug: questSlug,
        group: questGroup,
      });
      if (wantCompleted && stock.wrote && stock.inventory) {
        applyInventoryUpdate(stock.inventory);
      }
      if (wantCompleted) {
        btn.classList.add("is-done");
        btn.setAttribute("aria-pressed", "true");
        if (isLift || isTrainSession) {
          const label = questTitle || btn.textContent || "";
          btn.setAttribute("aria-label", `Uncheck: ${label}`);
          unlockQuestCard(btn);
          paintQuestMeter(groupEl);
          if (isLift) applyWorkoutLogToLocalState(log);
          if (
            isLift &&
            (log.ok === false ||
              (log.reason &&
                !log.wrote &&
                log.action !== "dedupe" &&
                log.action !== "ignore"))
          ) {
            showAlert(
              log.error || log.reason || "Quest checked, but today's log was not written",
              "warn"
            );
          }
        } else {
          if (
            stock.ok === false ||
            (stock.reason &&
              !stock.wrote &&
              stock.action !== "dedupe" &&
              stock.action !== "ignore")
          ) {
            showAlert(
              stock.error ||
                stock.reason ||
                "Quest checked, but pantry was not updated",
              "warn"
            );
          }
          btn.removeAttribute("aria-busy");
          setTimeout(() => {
            btn.remove();
            if (groupEl && !groupEl.querySelector(".quest-card")) {
              groupEl.classList.add("is-done");
              const doneEl = document.createElement("div");
              doneEl.className = "quest-group-done";
              doneEl.textContent = "Cleared ✓";
              groupEl.appendChild(doneEl);
            }
            paintQuestMeter(groupEl);
          }, 280);
        }
      } else {
        btn.classList.remove("is-done");
        btn.setAttribute("aria-pressed", "false");
        btn.setAttribute("aria-label", `Complete: ${questTitle || btn.textContent || ""}`);
        unlockQuestCard(btn);
        if (groupEl) groupEl.classList.remove("is-done");
        const doneNote = groupEl && groupEl.querySelector(".quest-group-done");
        if (doneNote) doneNote.remove();
        paintQuestMeter(groupEl);
        applyWorkoutLogToLocalState(log);
        if (isTrainSession && questGtSyncEnabled()) await syncDailyTasksFromServer();
      }
    } catch (e) {
      unlockQuestCard(btn);
      showAlert(String(e.message || e), "err");
    }
  }

  function bindDailyQuestClicks() {
    // Document-level so m-shell re-layouts / innerHTML quest rewrites never drop the handler.
    if (document.documentElement.dataset.questDelegated === "1") return;
    document.documentElement.dataset.questDelegated = "1";
    document.addEventListener("click", onDailyQuestClick);
    document.addEventListener("click", (ev) => {
      const btn = ev.target.closest && ev.target.closest("[data-quest-retry]");
      if (!btn) return;
      ev.preventDefault();
      syncDailyTasksFromServer();
    });
  }

  /** Event-delegated collapse — survives quest re-renders after GT sync. */
  function onCollapsibleHeadClick(ev) {
    if (ev.target.closest && ev.target.closest(".quest-card")) return;
    const head = ev.target.closest && ev.target.closest("[data-collapse]");
    if (!head) return;
    // Head is the control; ignore clicks that only bubble through from outside
    if (!head.contains(ev.target)) return;
    const key = head.getAttribute("data-collapse");
    if (!key) return;
    const root = $("today-hub") || document;
    const body =
      root.querySelector(`[data-collapse-body="${key}"]`) ||
      document.querySelector(`[data-collapse-body="${key}"]`);
    if (!body) return;
    ev.preventDefault();
    ev.stopPropagation();
    if (key.indexOf("more-") === 0) {
      const committed = commitMoreToggle(head, body, moreCollapseOpen);
      moreCollapseOpen = committed.state;
      persistMoreCollapse();
      return;
    }
    const open = head.getAttribute("aria-expanded") !== "false";
    const nextOpen = !open;
    head.setAttribute("aria-expanded", nextOpen ? "true" : "false");
    body.hidden = !nextOpen;
    head.classList.toggle("is-collapsed", !nextOpen);
    collapseOpen[key] = nextOpen;
    persistCollapseOpen();
  }

  function applyStaticCollapseState(root) {
    // Document-wide: Kitchen inventory/recipes live outside #today-hub.
    const el = document;
    el.querySelectorAll("[data-collapse]").forEach((head) => {
      const key = head.getAttribute("data-collapse");
      if (!key || key === "quests") return; // quests re-rendered with state baked in
      if (key.indexOf("more-") === 0) return; // More uses localStorage, default closed
      if (!(key in collapseOpen)) return;
      // Strict true only — default-closed keys stay shut unless the user
      // explicitly expanded them this session.
      const open = collapseOpen[key] === true;
      head.setAttribute("aria-expanded", open ? "true" : "false");
      head.classList.toggle("is-collapsed", !open);
      const body =
        el.querySelector(`[data-collapse-body="${key}"]`) ||
        document.querySelector(`[data-collapse-body="${key}"]`);
      if (body) body.hidden = !open;
    });
  }

  function bindCollapsibles(root) {
    // Document-level so re-parenting / partial hub rewrites never drop the handler
    if (document.documentElement.dataset.collapseDelegated === "1") {
      applyStaticCollapseState(root);
      applyMoreCollapseState();
      return;
    }
    document.documentElement.dataset.collapseDelegated = "1";
    document.addEventListener("click", onCollapsibleHeadClick);
    applyStaticCollapseState(root);
    applyMoreCollapseState();
  }

  function civilDay(value) {
    return String(value || "").slice(0, 10);
  }

  function hasLoggedMacros(c) {
    if (!c || typeof c !== "object") return false;
    return (
      c.calories != null ||
      c.protein_g != null ||
      c.carbs_g != null ||
      c.fat_g != null
    );
  }

  function lastNutritionDate(data) {
    const store = (data && data.nutrition_store) || {};
    if (store.last_nutrition_date) return civilDay(store.last_nutrition_date);
    const dates = [];
    (((data && data.health) || {}).nutrition || []).forEach((n) => {
      const d = civilDay(n.date);
      if (d) dates.push(d);
    });
    (store.food_logs || []).forEach((f) => {
      const d = civilDay(f.date);
      if (d) dates.push(d);
    });
    dates.sort();
    return dates.length ? dates[dates.length - 1] : "";
  }

  function loggedConsumedForToday(data) {
    const today = civilDay((data.meta && data.meta.local_today) || "");
    const store = (data && data.nutrition_store) || {};
    const coachCons = ((((data.coach || {}).today || {}).nutrition || {}).consumed) || null;
    const storeCons = store.today_consumed || null;
    const matchDay = (c) =>
      hasLoggedMacros(c) && (!today || !c.date || civilDay(c.date) === today);
    if (matchDay(storeCons)) return storeCons;
    if (matchDay(coachCons)) return coachCons;
    const day = (((data.health || {}).nutrition) || []).find(
      (n) => today && civilDay(n.date) === today
    );
    if (hasLoggedMacros(day)) return day;
    const logs = (store.food_logs_today || []).filter(
      (f) => !today || !f.date || civilDay(f.date) === today
    );
    if (!logs.length) return null;
    return {
      date: today,
      calories: logs.reduce((s, f) => s + (Number(f.calories) || 0), 0),
      protein_g: logs.reduce((s, f) => s + (Number(f.protein_g) || 0), 0),
      carbs_g: logs.reduce((s, f) => s + (Number(f.carbs_g) || 0), 0),
      fat_g: logs.reduce((s, f) => s + (Number(f.fat_g) || 0), 0),
      food_log_count: logs.length,
      source: "food_logs",
    };
  }

  function renderTodayLoggedFoods(data) {
    const box = $("today-logged-foods");
    const today = civilDay((data.meta && data.meta.local_today) || "");
    const store = (data && data.nutrition_store) || {};
    const all = (store.food_logs || []).length
      ? store.food_logs
      : ((((data.health || {}).food_logs) || []).length
          ? data.health.food_logs
          : (store.food_logs_recent || store.food_logs_today || []));
    let logs = today ? all.filter((f) => civilDay(f.date) === today) : (store.food_logs_today || []);
    let heading = "Logged today";
    if (!logs.length) {
      const last = lastNutritionDate(data) || "";
      if (last) {
        logs = all.filter((f) => civilDay(f.date) === last);
        if (logs.length) heading = `Logged ${last}`;
      }
    }
    if (!box) return logs;
    if (!logs.length) {
      box.textContent =
        `local_today=${today || "—"}; last_nutrition_date=${lastNutritionDate(data) || "—"}; food_log_count=${all.length || 0}`;
      return logs;
    }
    box.innerHTML =
      `<div class="today-subh" style="font-size:0.8rem;margin-bottom:0.3rem">${heading}</div>` +
      `<ul style="margin:0;padding-left:1.1rem">` +
      logs
        .map((f) => {
          const kcal = f.calories != null ? `${fmtNum(f.calories)} kcal` : "— kcal";
          const micro = microsLine(f);
          return `<li><strong>${f.name || "Food"}</strong> · ${kcal}${
            micro ? ` · ${micro}` : ""
          }</li>`;
        })
        .join("") +
      `</ul>`;
    return logs;
  }

  function phaseBaroEsc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function phaseBaroFromData(data) {
    return (
      (data && data.phase_barometer) ||
      (data && data.coach && data.coach.phase_barometer) ||
      (data && data.coach && data.coach.today && data.coach.today.phase_barometer) ||
      (data &&
        data.coach &&
        data.coach.weekly_review &&
        data.coach.weekly_review.phase_barometer) ||
      (data && data.nutrition_store && data.nutrition_store.phase_barometer) ||
      null
    );
  }

  function phaseBaroWidgetHtml(baro) {
    if (!baro || baro.available === false) {
      return `<p class="muted" style="margin:0;font-size:0.85rem">Phase barometer needs coach nutrition data.</p>`;
    }
    const tone = baro.tone === "red" ? "red" : baro.tone === "amber" ? "amber" : "green";
    const rec = baro.recommended || {};
    const recLine =
      rec.protein_g != null
        ? `${rec.protein_g} P / ${rec.carbs_g} C / ${rec.fat_g} F`
        : "";
    const defaults = {
      apply_recommended: "Apply coach recommended targets",
      switch_phase: "Switch phase to Bulk",
      dismiss: "Dismiss for 7d",
      log_labs: "Log new labs",
    };
    const actions = (baro.actions || [])
      .map((a) => {
        const id = a.id || "";
        const label = a.label || defaults[id] || id;
        const disabled = a.enabled === false ? "disabled" : "";
        const phase = a.phase ? ` data-phase="${phaseBaroEsc(a.phase)}"` : "";
        return `<button type="button" class="phase-baro-btn" data-phase-baro-action="${phaseBaroEsc(
          id
        )}"${phase} ${disabled}>${phaseBaroEsc(label)}</button>`;
      })
      .join("");
    const focus = (baro.focus_muscles || []).join(", ");
    return `
      <div class="phase-baro-card tone-${tone}">
        <div class="phase-baro-top">
          <span class="phase-baro-pill">${phaseBaroEsc(baro.phase_label || baro.phase || "—")}</span>
          <span class="phase-baro-status">${phaseBaroEsc(baro.status || "")}</span>
        </div>
        <p class="phase-baro-explain">${phaseBaroEsc(baro.explanation || "")}</p>
        ${
          recLine
            ? `<p class="muted phase-baro-rec">Coach recommended: ${phaseBaroEsc(recLine)}</p>`
            : ""
        }
        ${
          focus
            ? `<p class="muted phase-baro-focus">Focus muscles (DeanT 4–8): ${phaseBaroEsc(focus)}</p>`
            : `<p class="muted phase-baro-focus">Volume: DeanT 4–8 hard sets/muscle/week</p>`
        }
        <div class="phase-baro-actions">${actions}</div>
      </div>`;
  }

  function phaseBaroAlertHtml(baro) {
    const tone = baro.tone === "red" ? "red" : baro.tone === "amber" ? "amber" : "green";
    return `
      <div class="phase-baro-alert tone-${tone}">
        <span class="phase-baro-pill">${phaseBaroEsc(baro.phase_label || baro.phase || "—")}</span>
        <span class="phase-baro-status">${phaseBaroEsc(baro.status || "")}</span>
        <span class="phase-baro-why">${phaseBaroEsc(baro.explanation || "")}</span>
        <button type="button" class="phase-baro-btn" data-phase-baro-action="open_home">Review on More</button>
      </div>`;
  }

  function phaseBaroDismissedHtml(baro) {
    const until = baro && baro.dismissed_until ? baro.dismissed_until : "—";
    return `<p class="muted phase-baro-dismissed">Barometer dismissed until ${phaseBaroEsc(
      until
    )} <button type="button" class="phase-baro-btn" data-phase-baro-action="undismiss">Undo</button></p>`;
  }

  function renderPhaseBarometer(data) {
    const baro = phaseBaroFromData(data);
    const home = $("phase-barometer-targets");
    if (home) {
      if (!baro) home.innerHTML = "";
      else if (baro.dismissed_until) home.innerHTML = phaseBaroDismissedHtml(baro);
      else home.innerHTML = phaseBaroWidgetHtml(baro);
    }
    const banner = $("phase-barometer-banner");
    if (banner) {
      const showAlert =
        baro && baro.reading === "pivot" && !baro.dismissed_until && baro.available !== false;
      if (showAlert) {
        banner.hidden = false;
        banner.innerHTML = phaseBaroAlertHtml(baro);
      } else {
        banner.hidden = true;
        banner.innerHTML = "";
      }
    }
    // Weekly review card removed from Trends (2026-11-26). coach.weekly_review stays in the payload and agent feed.
    renderMuscleSets(data);
  }

  function muscleMapColor(rowOrState) {
    const raw = rowOrState && typeof rowOrState === "object" ? rowOrState.state : rowOrState;
    const states = {
      under: { state: "under", fill: "#f0b429", label: "under" },
      on: { state: "on", fill: "#5ce1a8", label: "on target" },
      over: { state: "over", fill: "#f07178", label: "over" },
      gap: { state: "gap", fill: "#5c6b82", label: "no programmed lift" },
    };
    return states[raw] || states.gap;
  }

  function muscleWindowReport(report, winMode) {
    const mode = winMode === "week" ? "week" : "rolling7d";
    const muscles = (report && report.muscle_sets) || {};
    const bodyMap =
      mode === "week" && Array.isArray(report && report.body_map_week)
        ? report.body_map_week
        : (report && report.body_map) || [];
    const setsFor = (id) => {
      const row = muscles[id] || {};
      if (mode === "week" && row.monday_to_date != null) return Number(row.monday_to_date) || 0;
      return Number(row.proper_sets) || 0;
    };
    return {
      mode,
      bodyMap,
      setsFor,
      windowObj: mode === "week" ? (report && report.week_window) : (report && report.window),
    };
  }

  function paintMuscleBodyMap(report) {
    const root = $("muscle-body-map");
    if (!root) return;
    const detail = $("muscle-map-detail");
    const ui = paintMuscleBodyMap.ui || (paintMuscleBodyMap.ui = { active: null, filter: null, window: "rolling7d", showZero: false });
    if (!ui.window) ui.window = "rolling7d";
    const winRep = typeof muscleWindowReport === "function" ? muscleWindowReport(report, ui.window) : { mode: "rolling7d", bodyMap: (report && report.body_map) || [], setsFor: (id) => Number(((report && report.muscle_sets && report.muscle_sets[id]) || {}).proper_sets) || 0, windowObj: report && report.window };
    const rows = winRep.bodyMap || [];
    const byId = {};
    rows.forEach((row) => {
      if (row && row.id) byId[row.id] = row;
    });
    const applyState = () => {
      // Always read the latest redraw's statuses: handlers bound on the
      // first draw must not keep stale colors after a data refresh.
      const current = ui.byId || byId;
      root.querySelectorAll(".body-region").forEach((node) => {
        if (!node.classList) return;
        const id = node.getAttribute("data-muscle");
        const state = muscleMapColor(current[id]).state;
        node.classList.toggle("is-active", ui.active === id);
        node.classList.toggle("is-dim", !!ui.filter && state !== ui.filter);
      });
      const list = $("muscle-sets-list");
      if (list && list.querySelectorAll && Array.isArray(ui.order)) {
        list.querySelectorAll("li").forEach((node, i) => {
          if (!node.classList) return;
          const id = ui.order[i];
          const state = muscleMapColor(current[id]).state;
          node.classList.toggle("is-active", ui.active === id);
          node.classList.toggle("is-dim", !!ui.filter && state !== ui.filter);
        });
      }
      if (root.querySelectorAll) {
        root.querySelectorAll("[data-muscle-filter]").forEach((chip) => {
          if (!chip.classList) return;
          const on = chip.getAttribute("data-muscle-filter") === ui.filter;
          chip.classList.toggle("is-active", on);
          chip.setAttribute("aria-pressed", on ? "true" : "false");
        });
      }
    };
    ui.byId = byId;
    ui.applyState = applyState;
    const regions = root.querySelectorAll(".body-region");
    regions.forEach((node) => {
      const id = node.getAttribute("data-muscle");
      const row = byId[id] || {};
      const color = muscleMapColor(row);
      node.setAttribute("class", "body-region map-" + color.state);
      node.style.fill = color.fill;
      // Fill intensity encodes progress toward the target floor (mockup).
      const sets = Number(row.sets);
      const lo = Number(row.target_min);
      node.style.fillOpacity =
        color.state === "under" && isFinite(sets) && isFinite(lo) && lo > 0
          ? String(0.52 + 0.48 * Math.min(1, Math.max(0, sets / lo)))
          : "0.96";
      node.setAttribute("tabindex", "0");
      node.setAttribute("role", "button");
      const text = row.detail || (row.label ? row.label + " · no programmed lift" : id);
      node.setAttribute("aria-label", text);
      if (!node.dataset.mapBound) {
        const show = () => {
          ui.active = node.getAttribute("data-muscle");
          if (detail) detail.textContent = node.getAttribute("aria-label") || "";
          (ui.applyState || applyState)();
        };
        node.addEventListener("click", (event) => {
          event.preventDefault();
          show();
        });
        node.addEventListener("keydown", (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            show();
          }
        });
        node.addEventListener("mouseenter", show);
        node.addEventListener("focus", show);
        node.dataset.mapBound = "1";
      }
    });
    if (!root.dataset || !root.dataset.muscleUiBound) {
      if (root.dataset) root.dataset.muscleUiBound = "1";
      if (root.querySelectorAll) {
        root.querySelectorAll("[data-muscle-filter]").forEach((chip) => {
          chip.addEventListener("click", () => {
            const f = chip.getAttribute("data-muscle-filter");
            ui.filter = ui.filter === f ? null : f;
            (ui.applyState || applyState)();
          });
        });
        root.querySelectorAll("[data-muscle-view]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const view = btn.getAttribute("data-muscle-view");
            root.querySelectorAll("[data-muscle-view]").forEach((b) => {
              b.setAttribute("aria-pressed", b === btn ? "true" : "false");
              if (b.classList) b.classList.toggle("is-active", b === btn);
            });
            root.querySelectorAll("[data-muscle-figure]").forEach((fig) => {
              const which = fig.getAttribute("data-muscle-figure");
              fig.hidden = view !== "both" && view !== which;
            });
            const views = root.querySelector ? root.querySelector(".muscle-body-map-views") : null;
            if (views && views.classList) views.classList.toggle("is-single", view !== "both");
          });
        });
        root.querySelectorAll("[data-muscle-window]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const win = btn.getAttribute("data-muscle-window") === "week" ? "week" : "rolling7d";
            ui.window = win;
            root.querySelectorAll("[data-muscle-window]").forEach((b) => {
              const on = b.getAttribute("data-muscle-window") === win;
              b.setAttribute("aria-pressed", on ? "true" : "false");
              if (b.classList) b.classList.toggle("active", on);
            });
            if (typeof renderMuscleSets === "function" && typeof state !== "undefined" && state) {
              renderMuscleSets(state);
            }
          });
        });
      }
    }
    applyState();
  }

  function renderMuscleSets(data) {
    const list = $("muscle-sets-list");
    const sub = $("muscle-sets-sub");
    const warning = $("muscle-sets-warning");
    if (!list) return;
    const report = data && data.muscle_sets;
    const muscles = report && report.muscle_sets;
    const budget = (report && report.budget) || {};
    const coach = (report && report.coach) || {};
    if (!muscles || !Object.keys(muscles).length) {
      list.innerHTML = "";
      if (warning) warning.textContent = "";
      return;
    }
    const labels = {
      chest: "chest",
      front_delts: "front delts",
      side_delts: "side delts",
      rear_delts: "rear delts",
      lats: "lats",
      mid_upper_back: "upper back",
      traps: "traps",
      biceps: "biceps",
      triceps: "triceps",
      quads: "quads",
      hamstrings: "hamstrings",
      glutes: "glutes",
      calves: "calves",
      abs: "abs",
      lower_back: "lower back",
      adductors: "adductors",
      abductors: "abductors",
    };
    const uiState = paintMuscleBodyMap.ui || (paintMuscleBodyMap.ui = { active: null, filter: null, window: "rolling7d", showZero: false });
    const winRep = typeof muscleWindowReport === "function" ? muscleWindowReport(report, uiState.window) : { mode: "rolling7d", bodyMap: (report && report.body_map) || [], setsFor: (id) => Number(((report && report.muscle_sets && report.muscle_sets[id]) || {}).proper_sets) || 0, windowObj: report && report.window };
    paintMuscleBodyMap(report);
    const mapById = {};
    (winRep.bodyMap || []).forEach((entry) => {
      if (entry && entry.id && !mapById[entry.id]) mapById[entry.id] = entry;
    });
    const order = Object.keys(labels).filter((id) => muscles[id]);
    // Progress bar: fill = sets, pale zone = target band, tick = 4w average.
    const barMax = 14;
    const pct = (n) => Math.min(100, Math.max(0, (Number(n) / barMax) * 100));
    const barHtml = (row, setsVal, mapRow, color) => {
      const lo = mapRow && mapRow.target_min != null ? Number(mapRow.target_min) : NaN;
      const hi = mapRow && mapRow.target_max != null ? Number(mapRow.target_max) : NaN;
      if (!isFinite(lo) || !isFinite(hi)) return "";
      const plus = /\+/.test(String(row.target || ""));
      const zoneWidth = plus ? 100 - pct(lo) : Math.max(1.6, pct(hi) - pct(lo));
      const avg = row.trend_4w == null ? "" :
        `<span class="muscle-bar-avg" style="left:${pct(row.trend_4w)}%" title="4-week average ${phaseBaroEsc(String(row.trend_4w))}"></span>`;
      return `<span class="muscle-bar" aria-hidden="true"><span class="muscle-bar-zone${plus ? " is-plus" : ""}" style="left:${pct(lo)}%;width:${zoneWidth}%"></span><span class="muscle-bar-fill map-${phaseBaroEsc(color.state)}" style="width:${pct(setsVal)}%;background:${color.fill}"></span>${avg}</span>`;
    };
    let zeroCount = 0;
    list.innerHTML = order
      .map((id) => {
        const row = muscles[id] || {};
        const setsVal = winRep.setsFor(id);
        const isZero = setsVal <= 0;
        if (isZero) zeroCount += 1;
        const color = muscleMapColor(mapById[id]);
        const trend = row.trend_4w == null ? "" : ` · 4w ${row.trend_4w}`;
        return `<li><span class="muscle-map-dot map-${phaseBaroEsc(color.state)}" style="background:${color.fill}" aria-label="${phaseBaroEsc(color.label)}"></span> ${phaseBaroEsc(labels[id] || id)} · ${phaseBaroEsc(String(setsVal))} · target ${phaseBaroEsc(String(row.target || ""))}${phaseBaroEsc(trend)}${barHtml(row, setsVal, mapById[id], color)}</li>`;
      })
      .join("");
    const zeroBar = $("muscle-sets-zero-bar");
    if (zeroBar) {
      if (zeroCount > 0) {
        zeroBar.innerHTML = `<button type="button" class="muscle-zero-toggle" data-muscle-zero-toggle aria-expanded="${uiState.showZero ? "true" : "false"}">${uiState.showZero ? "Hide" : "Show"} ${zeroCount} zero-set muscles</button>`;
        const zBtn = zeroBar.querySelector && zeroBar.querySelector("[data-muscle-zero-toggle]");
        if (zBtn) {
          zBtn.addEventListener("click", () => {
            uiState.showZero = !uiState.showZero;
            if (list.querySelectorAll) {
              list.querySelectorAll(".muscle-row-zero").forEach((el) => {
                el.hidden = !uiState.showZero;
              });
            }
            zBtn.setAttribute("aria-expanded", uiState.showZero ? "true" : "false");
            zBtn.textContent = `${uiState.showZero ? "Hide" : "Show"} ${zeroCount} zero-set muscles`;
          });
        }
      } else {
        zeroBar.innerHTML = "";
      }
    }
    // Hovering / focusing a row highlights the figure regions (and back).
    if (list.querySelectorAll) {
      const detail = $("muscle-map-detail");
      const ui0 = paintMuscleBodyMap.ui || (paintMuscleBodyMap.ui = { active: null, filter: null });
      ui0.order = order;
      list.querySelectorAll("li").forEach((node, i) => {
        node.setAttribute("tabindex", "0");
        if (winRep.setsFor(order[i]) <= 0) {
          if (node.classList) node.classList.add("muscle-row-zero");
          node.hidden = !uiState.showZero;
        }
        const show = () => {
          const id = order[i];
          const ui = paintMuscleBodyMap.ui || (paintMuscleBodyMap.ui = { active: null, filter: null });
          ui.active = id;
          const mapRow = mapById[id];
          if (detail && mapRow && mapRow.detail) detail.textContent = mapRow.detail;
          paintMuscleBodyMap(report);
        };
        node.addEventListener("mouseenter", show);
        node.addEventListener("focus", show);
        node.addEventListener("click", show);
      });
    }
    const summary = $("muscle-sets-summary");
    if (summary) {
      const counts = { under: 0, on: 0, over: 0 };
      let total = 0;
      order.forEach((id) => {
        const state = muscleMapColor(mapById[id]).state;
        if (counts[state] != null) counts[state] += 1;
        total += winRep.setsFor(id);
      });
      const totalLabel = String(Math.round(total * 100) / 100);
      summary.innerHTML =
        `<span class="muscle-sum-chip"><span class="muscle-map-dot map-under"></span><strong>${counts.under}</strong> under</span>` +
        `<span class="muscle-sum-chip"><span class="muscle-map-dot map-on"></span><strong>${counts.on}</strong> on target</span>` +
        `<span class="muscle-sum-chip"><span class="muscle-map-dot map-over"></span><strong>${counts.over}</strong> over</span>` +
        `<span class="muscle-sum-chip"><strong>${phaseBaroEsc(totalLabel)}</strong> total sets</span>`;
    }
    if (sub) {
      const cap = budget.cap == null ? "no cap yet" : `cap ${budget.cap}`;
      const win = report && report.window;
      const start = win && win.start;
      const end = win && win.end;
      const dates = start && end ? `${start}–${end} · ` : "";
      const week = report && report.week_window;
      const weekDates = week && week.start && week.end ? `${week.start}–${week.end} · ` : "";
      const weekBit =
        week && week.start && week.end
          ? ` · This week (Mon–Sun) ${week.start}–${week.end}`
          : "";
      sub.textContent =
        winRep.mode === "week"
          ? `This week (Mon–Sun) · ${weekDates}${cap}`
          : `Last 7 days · ${dates}${cap}${weekBit}`;
    }
    const lines = [];
    if (budget.warning) lines.push(budget.warning);
    if (coach.active && Array.isArray(coach.flags)) {
      coach.flags.forEach((flag) => {
        if (flag && flag.suggestion) lines.push(flag.suggestion);
      });
    }
    if (warning) warning.textContent = lines.join(" ");
  }

  async function phaseBaroAct(action, phase) {
    try {
      if (action === "apply_recommended") {
        await applyCoachTargets();
        return;
      }
      if (action === "open_home") {
        goMobileTab("more");
        openMoreTarget($("phase-barometer-targets"));
        return;
      }
      if (action === "log_labs") {
        goMobileTab("more");
        openMoreTarget($("labs-section"));
        return;
      }
      if (action === "undismiss") {
        const res = await fetch("/api/phase-barometer", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "undismiss" }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || res.status);
        showAlert("Phase barometer restored", "ok");
        await loadDashboard();
        return;
      }
      if (action === "dismiss") {
        const res = await fetch("/api/phase-barometer", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "dismiss" }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || res.status);
        showAlert("Phase barometer banner dismissed for 7 days", "ok");
        await loadDashboard();
        return;
      }
      if (action === "switch_phase") {
        const res = await fetch("/api/phase-barometer", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "switch_phase", phase: phase || "slow_bulk" }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || data.message || res.status);
        showAlert(`Phase switched to ${phase || data.targets && data.targets.phase || "bulk"}`, "ok");
        await loadDashboard();
      }
    } catch (e) {
      showAlert(`Phase barometer: ${e.message}`, "err");
    }
  }

  function renderGuardrails(data) {
    const root = $("guardrail-grid");
    if (!root) return;
    const guard = data && data.guardrails;
    const tiles = guard && Array.isArray(guard.tiles) ? guard.tiles : [];
    // FF-4 (2026-11-26): Phase check replaces the Progression (flag) tile on
    // screen only. guardrails.tiles / guardrails.flag stay in the payload for
    // agents and the export. No phase_check → no tile, never Progression.
    const shown = tiles.filter((tile) => !(tile && tile.id === "flag"));
    const phaseCheck = guardrailPhaseCheckHtml(data && data.coach_card && data.coach_card.phase_check);
    if (!shown.length && !phaseCheck) {
      root.innerHTML = '<p class="guardrail-note">Not enough data.</p>';
      return;
    }
    root.innerHTML = shown.map(guardrailTileHtml).join("") + phaseCheck;
  }

  function guardrailPhaseCheckHtml(pc) {
    const api = typeof FitDashPhaseCheck !== "undefined" ? FitDashPhaseCheck : null;
    if (!api || !pc) return "";
    return api.cardHtml(pc);
  }

  function guardrailTileHtml(tile) {
    const status = guardrailStatus(tile && tile.status);
    const title = guardrailTitle(tile && tile.id);
    if (tile && tile.id === "flag") return guardrailFlagHtml(tile, status, title);
    if (tile && tile.id === "lifts") return guardrailLiftsHtml(tile, status, title);
    const value = guardrailValue(tile);
    const arrow = guardrailArrow(tile);
    const spark = guardrailSpark(
      tile && tile.series,
      tile && tile.id === "tonnage" ? tile.baseline_daily_lb : null
    );
    const band = tile && tile.id === "scale" ? guardrailBand(tile.band) : "";
    const note = phaseBaroEsc((tile && tile.reason) || "Not enough data.");
    const rule = phaseBaroEsc((tile && tile.rule) || "");
    return `<article class="guardrail-tile" data-guardrail="${phaseBaroEsc(tile && tile.id)}">
      <p class="guardrail-title">${title}</p>
      <span class="guardrail-dot ${status}" aria-label="${status}"></span>
      <p class="guardrail-value">${value}${arrow}</p>
      ${spark}
      ${band}
      <p class="guardrail-note">${note}</p>
      <p class="guardrail-note">${rule}</p>
    </article>`;
  }

  function guardrailLiftsHtml(tile, status, title) {
    const lines = Array.isArray(tile.lines) ? tile.lines : [];
    const body = lines.length
      ? lines.map((line) => {
          const lineStatus = guardrailStatus(line.status);
          const label = line.label ? phaseBaroEsc(line.label) : "—";
          return `<div class="guardrail-line">
            <span>${phaseBaroEsc(line.name || line.role || "")}</span>
            ${guardrailSpark(line.series, null)}
            <span>${label} <span class="guardrail-dot ${lineStatus}" style="position:static;display:inline-block"></span></span>
          </div>`;
        }).join("")
      : '<p class="guardrail-note">Not enough data.</p>';
    return `<article class="guardrail-tile" data-guardrail="lifts">
      <p class="guardrail-title">${title}</p>
      <span class="guardrail-dot ${status}" aria-label="${status}"></span>
      <div class="guardrail-lines">${body}</div>
      <p class="guardrail-note">${phaseBaroEsc(tile.reason || "Not enough data.")}</p>
      <p class="guardrail-note">${phaseBaroEsc(tile.rule || "")}</p>
    </article>`;
  }

  function guardrailFlagHtml(tile, status, title) {
    const chips = Array.isArray(tile.chips) ? tile.chips : [];
    const chipHtml = chips
      .map((chip) => {
        const chipStatus = guardrailStatus(chip.status);
        return `<span class="guardrail-chip ${chipStatus}">${phaseBaroEsc(chip.label || chip.id || "")}</span>`;
      })
      .join("");
    return `<article class="guardrail-tile" data-guardrail="flag">
      <p class="guardrail-title">${title}</p>
      <span class="guardrail-flag-dot ${status}" aria-label="${status}"></span>
      <p class="guardrail-note">${phaseBaroEsc(tile.reason || tile.value || "Not enough data.")}</p>
      <div class="guardrail-chips">${chipHtml}</div>
      <p class="guardrail-note">${phaseBaroEsc(tile.rule || "")}</p>
    </article>`;
  }

  function guardrailTitle(id) {
    if (id === "tonnage") return "Tonnage";
    if (id === "lifts") return "Main lifts";
    if (id === "scale") return "Scale";
    if (id === "flag") return "Progression";
    return phaseBaroEsc(id || "Guardrail");
  }

  function guardrailStatus(status) {
    if (status === "green" || status === "yellow" || status === "red") return status;
    return "insufficient";
  }

  function guardrailValue(tile) {
    if (!tile || tile.value == null || tile.value === "") return "—";
    if (tile.id === "scale") {
      const n = Number(tile.value);
      if (!Number.isFinite(n)) return "—";
      const pct = tile.weekly_pct == null ? "" : ` · ${Number(tile.weekly_pct) > 0 ? "+" : ""}${Number(tile.weekly_pct).toFixed(2)}%`;
      return `${n.toFixed(1)} lb${pct}`;
    }
    if (tile.id === "tonnage") {
      const n = Number(tile.value);
      if (!Number.isFinite(n)) return "—";
      return `${Math.round(n).toLocaleString("en-US")} lb`;
    }
    return phaseBaroEsc(tile.value);
  }

  function guardrailArrow(tile) {
    if (!tile || !tile.arrow) return "";
    const glyph = tile.arrow === "up" ? "▲" : tile.arrow === "down" ? "▼" : "▬";
    const tone = tile.arrow_tone === "good" || tile.arrow_tone === "bad" ? tile.arrow_tone : "neutral";
    return `<span class="guardrail-arrow ${tone}">${glyph}</span>`;
  }

  function guardrailSpark(series, baseline) {
    const rows = Array.isArray(series) ? series : [];
    const vals = rows.map((row) => Number(row && (row.value != null ? row.value : row.weight_lbs)));
    const finite = vals.filter((v) => Number.isFinite(v));
    if (!finite.length) return "";
    const width = 88;
    const height = 28;
    const pad = 2;
    const base = Number(baseline);
    let max = Math.max(...finite, Number.isFinite(base) ? base : 0);
    let min = Math.min(...finite, Number.isFinite(base) ? base : finite[0]);
    if (max === min) {
      max += 1;
      min -= 1;
    }
    const xAt = (i) => pad + (i * (width - pad * 2)) / Math.max(vals.length - 1, 1);
    const yAt = (v) => pad + (1 - (v - min) / (max - min)) * (height - pad * 2);
    const path = vals
      .map((v, i) => `${i ? "L" : "M"}${xAt(i).toFixed(1)},${yAt(Number.isFinite(v) ? v : min).toFixed(1)}`)
      .join(" ");
    let line = "";
    if (Number.isFinite(base)) {
      const y = yAt(base).toFixed(1);
      line = `<line x1="${pad}" y1="${y}" x2="${width - pad}" y2="${y}" stroke="currentColor" stroke-dasharray="3 2" stroke-width="1" opacity="0.75"/>`;
    }
    return `<svg class="guardrail-spark" viewBox="0 0 ${width} ${height}" aria-hidden="true">${line}<path d="${path}" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>`;
  }

  function guardrailBand(band) {
    if (!band || band.marker == null || band.low == null || band.high == null) return "";
    const lo = -2;
    const hi = 2;
    const pos = (v) => Math.max(0, Math.min(100, ((Number(v) - lo) / (hi - lo)) * 100));
    const left = Math.min(pos(band.low), pos(band.high));
    const width = Math.max(Math.abs(pos(band.high) - pos(band.low)), 2);
    const mark = pos(band.marker);
    return `<div class="guardrail-band" aria-hidden="true"><span class="guardrail-band-zone" style="left:${left.toFixed(1)}%;width:${width.toFixed(1)}%"></span><span class="guardrail-band-mark" style="left:${mark.toFixed(1)}%"></span></div>`;
  }

  function formatShortMonthDay(iso) {
    const s = String(iso || "").trim();
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
    if (!m) return "";
    return `${Number(m[2])}/${Number(m[3])}`;
  }

  function formatSignedDelta(delta, unit) {
    const n = Math.round(Number(delta));
    if (!isFinite(n) || n === 0) return "0" + (unit || "");
    return `${n > 0 ? "+" : ""}${n.toLocaleString("en-US")}${unit || ""}`;
  }

  function renderTargetShiftBadge(data) {
    const el = $("today-target-shift-badge");
    if (!el) return;
    const nutStore = (data && data.nutrition_store) || {};
    const todayNut = (data && data.coach && data.coach.today && data.coach.today.nutrition) || {};
    const targets = nutStore.targets || todayNut.targets || {};
    const prior = targets && targets.prior_targets;
    if (!prior || prior.calories == null || targets.calories == null) {
      el.hidden = true;
      el.innerHTML = "";
      return;
    }
    const curCal = Math.round(Number(targets.calories));
    const oldCal = Math.round(Number(prior.calories));
    const calDelta = curCal - oldCal;
    const md = formatShortMonthDay(prior.changed_at || targets.applied_at || targets.updated_at);
    const dateBit = md ? ` ${md}` : "";
    const deltaBit = calDelta !== 0 ? ` (${formatSignedDelta(calDelta)})` : " (updated)";
    const summaryText = `Target updated${dateBit}: ${curCal.toLocaleString("en-US")} kcal${deltaBit}`;
    const fmtMacroShift = (label, oldVal, newVal, unit) => {
      if (oldVal == null || newVal == null) return "";
      const o = Math.round(Number(oldVal));
      const n = Math.round(Number(newVal));
      const d = n - o;
      return `<div class="target-shift-row"><span>${label}</span><span>${o.toLocaleString("en-US")}${unit} → <strong>${n.toLocaleString("en-US")}${unit}</strong> (${formatSignedDelta(d, unit)})</span></div>`;
    };
    const phaseRow =
      prior.phase || targets.phase
        ? `<div class="target-shift-row"><span>Phase</span><span>${escQuest(String(prior.phase || "—"))} → <strong>${escQuest(String(targets.phase || "—"))}</strong></span></div>`
        : "";
    const dateRow = (prior.changed_at || targets.applied_at || targets.updated_at)
      ? `<div class="target-shift-row"><span>Updated</span><span>${escQuest(String(prior.changed_at || targets.applied_at || targets.updated_at).slice(0, 10))}</span></div>`
      : "";
    el.hidden = false;
    el.innerHTML = `<button type="button" class="target-shift-pill" data-target-shift-toggle aria-expanded="false">
      <span>${escQuest(summaryText)}</span>
      <span aria-hidden="true">▾</span>
    </button>
    <div class="target-shift-detail" hidden>
      ${fmtMacroShift("Calories", prior.calories, targets.calories, " kcal")}
      ${fmtMacroShift("Protein", prior.protein_g, targets.protein_g, "g")}
      ${fmtMacroShift("Carbs", prior.carbs_g, targets.carbs_g, "g")}
      ${fmtMacroShift("Fat", prior.fat_g, targets.fat_g, "g")}
      ${phaseRow}
      ${dateRow}
      <div class="target-shift-note">Targets governed by Nourish rules.</div>
    </div>`;
  }

  function renderTodayHub(data) {
    renderTargetShiftBadge(data);
    const coach = data.coach || {};
    const today = coach.today || {};
    const adh = coach.adherence_7d || {};
    const nutStore = data.nutrition_store || {};
    renderPhaseBarometer(data);
    renderBfBanners(data && data.coach_card && data.coach_card.bf_phase);

    if ($("today-hub-date")) {
      const rec = today.recommendation || "—";
      $("today-hub-date").textContent =
        `${today.date || (data.meta && data.meta.local_today) || ""} · recommendation: ${rec}`;
    }
    if ($("today-headline")) {
      $("today-headline").textContent =
        today.headline ||
        (today.motivations && today.motivations.overview) ||
        "";
    }
    if ($("today-overview")) {
      $("today-overview").textContent =
        (today.motivations && today.motivations.overview) ||
        "Rebuilt each load from live logs, stock, recovery, and planners.";
    }

    // Daily quests: paint local plan immediately; GT ensure only on first
    // Today load of a new local date (or retry). Refresh data / quiet poll
    // / inventory meal rebuild must not re-run the rollover sweep.
    // Exception (#321): new food logs that force meal-plan regen re-sync so
    // prior meal-plan GT leaves can be purged+recreated. Not inventory.
    const incoming = today.daily_tasks || data.daily_tasks || null;
    const day = civilDay((data.meta && data.meta.local_today) || today.date || "");
    const alreadySyncedToday = !!(lastQuestSyncedDay && day && lastQuestSyncedDay === day);
    // Same day but stale: re-pull so a server plan fix (#1304) reaches a page
    // that stayed open. Paint the last payload meanwhile; no GT rollover risk
    // (ensure_daily_tasks is idempotent for the day).
    const questSyncStale = !!(
      alreadySyncedToday &&
      lastQuestSyncAt &&
      Date.now() - lastQuestSyncAt > QUEST_RESYNC_MS
    );
    const foodFp = String(((today.nutrition || {}).food_logs_fp) || "");
    const foodLogsForceMealRegen = !!(
      alreadySyncedToday &&
      foodFp &&
      lastSyncedFoodLogsFp &&
      foodFp !== lastSyncedFoodLogsFp
    );
    const daily =
      alreadySyncedToday && lastSyncedDailyTasks && !foodLogsForceMealRegen
        ? lastSyncedDailyTasks
        : incoming;
    // Bind collapse + quest delegation once (before/after quest re-renders)
    bindCollapsibles($("today-hub") || document);
    bindDailyQuestClicks();
    renderDailyPlanTasks(daily, today.actions || []);
    if (
      questGtSyncEnabled(daily) &&
      ((!alreadySyncedToday &&
        (!daily || daily.needs_sync || daily.source !== "google_tasks")) ||
        foodLogsForceMealRegen ||
        questSyncStale)
    ) {
      syncDailyTasksFromServer().then((ok) => {
        if (ok) lastQuestSyncAt = Date.now();
        if (ok && day) lastQuestSyncedDay = day;
        if (ok && foodFp) lastSyncedFoodLogsFp = foodFp;
      });
    }

    // Targets with motivations + progress
    if ($("today-targets")) {
      const rows = today.targets || [];
      if (!rows.length) {
        // Fallback from nutrition_store
        const t = nutStore.targets || {};
        const c = loggedConsumedForToday(data) || nutStore.today_consumed || {};
        $("today-targets").innerHTML = `
          <div class="today-target-row"><div class="today-target-top">
            <span>Calories</span><span>${fmtNum(c.calories)} / ${fmtNum(t.calories)}</span>
          </div></div>`;
      } else {
        $("today-targets").innerHTML = rows
          .map((r) => {
            const unit = r.unit === "kcal" ? "" : r.unit || "";
            const pct =
              r.pct != null ? ` · ${r.pct}%` : "";
            return `<div class="today-target-row">
              <div class="today-target-top">
                <span>${r.label || r.id}</span>
                <span>${fmtNum(r.consumed)}${unit ? " " + unit : ""} / ${fmtNum(r.target)}${
              unit ? " " + unit : ""
            }${pct}</span>
              </div>
              <div class="muted" style="font-size:0.78rem">${fmtNum(r.remaining)}${
              unit ? " " + unit : ""
            } left</div>
              ${
                r.motivation
                  ? `<div class="today-target-why">${r.motivation}</div>`
                  : ""
              }
            </div>`;
          })
          .join("");
      }
    }

    // One-line badge only — full Recovery + sleep-battery card lives above pacing on Today
    if ($("today-recovery")) {
      const r = today.recovery || data.recovery || {};
      const why = recoveryMissingWhy(r);
      $("today-recovery").innerHTML = `
        ${recoveryBadgeInner(r)}
        ${why ? `<p class="muted" style="font-size:0.8rem;margin:0.35rem 0 0">${why}</p>` : ""}
        ${r.motivation ? `<p class="muted" style="font-size:0.8rem;margin:0.35rem 0 0">${r.motivation}</p>` : ""}
      `;
    }
    if ($("today-adherence")) {
      const p = adh.protein || {};
      const s = adh.sleep || {};
      const h = adh.hydration || {};
      const c = adh.calories || {};
      // Prefer nested objects from adherence_7d; fall back to today.adherence flat pcts
      const flat = today.adherence_7d || {};
      const fmt = (block, label, flatKey) => {
        if (block && block.pct != null)
          return `${label} ${block.pct}% (${block.hits ?? "—"}/${block.days_logged ?? "—"})`;
        if (flat[flatKey] != null) return `${label} ${flat[flatKey]}%`;
        return `${label} —`;
      };
      const trainProg =
        (today.workout && today.workout.workout_progress) ||
        (data.workout_store &&
          data.workout_store.plan &&
          data.workout_store.plan.workout_progress) ||
        null;
      const trainLine =
        trainProg && trainProg.in_progress && trainProg.label
          ? `<br/>Training in progress · ${trainProg.label}`
          : "";
      $("today-adherence").innerHTML = `
        <strong>7-day adherence</strong><br/>
        ${fmt(p, "Protein", "protein_pct")} · ${fmt(c, "Calories", "calories_pct")}<br/>
        ${fmt(s, "Sleep", "sleep_pct")} · ${fmt(h, "Hydration", "hydration_pct")}
        ${trainLine}
      `;
    }

    // Meal plan from coach.today.meal (stock-only planner)
    if ($("today-meal")) {
      const meal = today.meal || {};
      const allMeals = meal.meals || [];
      const meals = allMeals.filter((bucket) => mealEatAtIsUpcoming(bucket && bucket.eat_at));
      const items = meal.items || [];
      let html = "";
      if (meal.empty || (!allMeals.length && !items.length)) {
        let copy = meal.message || "";
        if (meal.pantry_dark || meal.empty_reason === "pantry_unavailable") {
          copy = "Pantry unavailable";
        } else if (meal.stocked_count === 0 || meal.empty_reason === "no_in_stock") {
          copy = "No in-stock items";
        } else if (!copy) {
          copy = "No in-stock items";
        }
        html += `<p class="muted" style="margin:0 0 0.4rem;font-size:0.82rem">${copy}</p>`;
      } else if (meal.message) {
        html += `<p class="muted" style="margin:0 0 0.4rem;font-size:0.82rem">${meal.message}</p>`;
      }
      const honesty = Array.isArray(meal.honesty) ? meal.honesty : [];
      if (honesty.length) {
        html += `<ul class="meal-honesty">`;
        honesty.forEach((h) => {
          const text = (h && h.text) || "";
          if (!text) return;
          const level = h && h.level === "warn" ? "warn" : "muted";
          html += `<li class="${level}">${text}</li>`;
        });
        html += `</ul>`;
      }
      if (meals.length) {
        meals.forEach((bucket) => {
          const its = bucket.items || [];
          const clock = mealBucketClock(bucket);
          const clockBit = clock
            ? ` · <span class="today-meal-bucket-time">${clock}</span>`
            : "";
          html += `<div class="today-meal-bucket">
            <div class="today-meal-bucket-label">${bucket.label || "Meal"}${clockBit}</div>
            <ul style="margin:0;padding-left:1.1rem">`;
          its.forEach((it) => {
            const serve = formatPlanPortion(it);
            html += `<li><strong>${it.name || "Item"}</strong> · ${serve}
              · ${fmtNum(it.calories)} kcal · P${fmtNum(it.protein_g)}</li>`;
          });
          html += `</ul></div>`;
        });
      } else if (!allMeals.length && items.length) {
        html += `<ul style="margin:0;padding-left:1.1rem">`;
        items.forEach((it) => {
          html += `<li><strong>${it.name}</strong> · ${fmtNum(it.calories)} kcal · P${fmtNum(it.protein_g)}</li>`;
        });
        html += `</ul>`;
      }
      const pt = meal.planned_totals || {};
      if (pt.calories != null) {
        html += `<p class="muted" style="margin:0.45rem 0 0;font-size:0.82rem">
          Planned add: ${fmtNum(pt.calories)} kcal · P${fmtNum(pt.protein_g)}
          C${fmtNum(pt.carbs_g)} F${fmtNum(pt.fat_g)}
        </p>`;
      }
      $("today-meal").innerHTML = html;
    }

    if ($("today-purchases")) {
      const purchases = today.purchases || [];
      if (!purchases.length) {
        $("today-purchases").innerHTML =
          `<p class="muted" style="margin:0;font-size:0.82rem">No restock/add suggestions right now.</p>`;
      } else {
        $("today-purchases").innerHTML =
          `<div class="today-subh" style="font-size:0.8rem;margin-bottom:0.3rem">Buy / restock</div>` +
          purchases
            .slice(0, 6)
            .map((p) => {
              const badge =
                p.action === "restock"
                  ? `<span class="badge-restock">restock</span>`
                  : `<span class="badge-add">add</span>`;
              return `<div class="today-purchase">${badge} <strong>${
                p.name || "Item"
              }</strong>
                <div class="muted" style="font-size:0.78rem">${p.reason || ""}</div></div>`;
            })
            .join("");
      }
    }

    function todayAiNote(workout) {
      const msg = String((workout && (workout.generate_error || workout.message)) || "");
      const src = String((workout && workout.source) || "");
      const quota = src === "fallback_last" || src === "fallback_template" || msg.indexOf("AI plan unavailable (xAI credits)") !== -1;
      if (!quota) return "";
      if (msg.indexOf("AI plan unavailable (xAI credits)") === 0 && msg.indexOf("{") === -1) return msg;
      return "AI plan unavailable (xAI credits)";
    }

    function renderTodayWorkoutCard(el, workout) {
      if (!el) return;
      el.querySelectorAll(".ai-plan-fallback").forEach((node) => node.remove());
      const note = todayAiNote(workout);
      const retry = document.getElementById("btn-retry-ai-plan");
      if (retry) retry.hidden = !note;
      if (!note) return;
      const hold = document.createElement("div");
      hold.className = "ai-plan-fallback";
      const p = document.createElement("p");
      p.className = "ai-plan-unavailable";
      p.textContent = note;
      hold.appendChild(p);
      const names = [];
      const rows = (workout && (workout.exercises || workout.plan_exercises)) || [];
      rows.forEach((ex) => {
        if (ex && ex.name) names.push(String(ex.name));
      });
      if (names.length) {
        const ul = document.createElement("ul");
        ul.className = "session-list";
        names.forEach((name) => {
          const li = document.createElement("li");
          li.textContent = name;
          ul.appendChild(li);
        });
        hold.appendChild(ul);
      }
      el.appendChild(hold);
    }
    window.renderTodayWorkoutCard = renderTodayWorkoutCard;

    // Lead only — full exercise list lives in #workout-plan-result (single source)
    if ($("today-workout")) {
      const w =
        today.workout ||
        (data.workout_store && data.workout_store.plan) ||
        {};
      const focus = w.focus || {};
      const focusMuscles = Array.isArray(focus.muscles) ? focus.muscles : [];
      let focusLine = "";
      if (focusMuscles.length) {
        focusLine = `<p class="muted" style="font-size:0.82rem;margin:0.3rem 0">
          Focus: <strong>${focusMuscles
            .map((m) => String(m).replace(/_/g, " "))
            .join(", ")}</strong>${
          focus.reason ? ` — ${focus.reason}` : ""
        }</p>`;
      }
      const why = w.motivation
        ? `<p class="muted" style="font-size:0.8rem;margin:0.25rem 0 0.4rem">${w.motivation}</p>`
        : "";
      const rec = today.recommendation || w.recommendation || "train";
      if (w.is_rest_day || rec === "rest") {
        $("today-workout").innerHTML = `
          ${why}
          <p><strong>Rest day</strong> — ${w.message || "Recovery below threshold."}</p>
          ${focusLine}
        `;
      } else {
        const prog = w.workout_progress || {};
        const progressLine =
          prog.in_progress && prog.label
            ? `<p><strong>In progress</strong> · ${prog.label}</p>`
            : "";
        $("today-workout").innerHTML = `
          ${why}
          ${progressLine}
          <p class="muted" style="margin:0;font-size:0.85rem">
            Mode: <strong>${rec}</strong>
            · prescription below · use <em>Plan controls</em> to refresh or force session
          </p>
          ${focusLine}
        `;
      }
      renderTodayWorkoutCard($("today-workout"), w);
    }
    if (typeof renderTodayLoggedLifts === "function") renderTodayLoggedLifts(data);
    const loggedFoods = renderTodayLoggedFoods(data);
    if ($("today-macros")) {
      const n = today.nutrition || {};
      const cons = loggedConsumedForToday(data) || {};
      const rem = n.remaining || {};
      const localToday = civilDay((data.meta && data.meta.local_today) || today.date || "");
      const nLogs =
        cons.food_log_count != null
          ? cons.food_log_count
          : n.food_log_count != null
          ? n.food_log_count
          : loggedFoods.length;
      const pace =
        (today.calorie_bars && today.calorie_bars.pacing_summary) ||
        ((data.calorie_bars || {}).pacing || {}).summary ||
        "";
      const delta =
        (today.calorie_bars && today.calorie_bars.delta_summary) ||
        ((data.calorie_bars || {}).delta || {}).summary ||
        "";
      if (!hasLoggedMacros(cons)) {
        const last = lastNutritionDate(data) || "—";
        $("today-macros").innerHTML =
          `local_today=${localToday || "—"}; last_nutrition_date=${last}; food_log_count=${nLogs || 0}`;
      } else {
        const tgt = n.targets || nutStore.targets || {};
        const hasTargets = tgt.calories != null || tgt.protein_g != null;
        const hasRem =
          hasTargets &&
          (rem.calories != null ||
            rem.protein_g != null ||
            rem.carbs_g != null ||
            rem.fat_g != null);
        $("today-macros").innerHTML = `
        <strong>Logged today (calendar day)</strong>${
          nLogs !== "" && nLogs != null ? ` (${nLogs} meal log${nLogs === 1 ? "" : "s"})` : ""
        }: ${fmtNum(cons.calories)} kcal · P${fmtNum(cons.protein_g)}
        C${fmtNum(cons.carbs_g)} F${fmtNum(cons.fat_g)}
        ${
          microsLine(cons)
            ? `<br/><strong>Micros</strong>: ${microsLine(cons)}`
            : ""
        }
        ${
          hasRem
            ? `<br/><strong>Remaining</strong>: ${fmtNum(rem.calories)} kcal · P${fmtNum(
                rem.protein_g
              )} C${fmtNum(rem.carbs_g)} F${fmtNum(rem.fat_g)}`
            : ""
        }
        ${pace ? `<br/><span style="font-size:0.8rem">${pace}</span>` : ""}
        ${delta ? `<br/><span style="font-size:0.8rem">${delta}</span>` : ""}
      `;
      }
    }
  }

  function prefillsFromWorkoutPlan(plan) {
    if (!plan || plan.is_rest_day) return [];
    return (plan.exercises || []).map((ex) => ({
      name: ex.name,
      sets: [{ weight_lbs: "", sets: "", reps: "" }],
    }));
  }

  /* ---------- Mobile tab shell (≤720px) ---------- */
  /** Narrow phone density (CSS still uses 720px). Tab shell is always on. */
  const NARROW_MQ = "(max-width: 720px)";
  let mobileActiveTab = "today";

  function isNarrowViewport() {
    try {
      return window.matchMedia(NARROW_MQ).matches;
    } catch (_) {
      return false;
    }
  }

  /* Planet Fitness Club Pass — launch the app, do not deep-link check-in. */
  const PF_ANDROID_PACKAGE = "com.planetfitness";
  const PF_ANDROID_SCHEME = "planetfitness.app.link";
  const PF_PLAY_STORE =
    "https://play.google.com/store/apps/details?id=com.planetfitness";
  const PF_IOS_STORE = "https://apps.apple.com/app/id399857015";
  const PF_IOS_SCHEME = "planetfitness://";

  function planetFitnessLaunchHref(ua) {
    const agent = ua || "";
    if (/Android/i.test(agent)) {
      // Chrome only launches BROWSABLE activities. PF's is Branch
      // planetfitness.app.link://open — not planetfitness://, not MAIN/LAUNCHER.
      return (
        "intent://open#Intent;scheme=" +
        PF_ANDROID_SCHEME +
        ";package=" +
        PF_ANDROID_PACKAGE +
        ";S.browser_fallback_url=" +
        encodeURIComponent(PF_PLAY_STORE) +
        ";end"
      );
    }
    if (/iPhone|iPad|iPod/i.test(agent)) {
      return PF_IOS_SCHEME;
    }
    return "";
  }

  function planetFitnessIosStoreHref() {
    return PF_IOS_STORE;
  }

  function openPlanetFitnessApp(ua, nav, clock) {
    const agent =
      ua ||
      (typeof navigator !== "undefined" && navigator.userAgent) ||
      "";
    const href = planetFitnessLaunchHref(agent);
    const go =
      nav ||
      function (url) {
        if (url) window.location.href = url;
      };
    if (!href) return false;
    if (/^planetfitness:/i.test(href)) {
      const t = clock || {
        now: function () {
          return Date.now();
        },
        wait: function (fn, ms) {
          return window.setTimeout(fn, ms);
        },
        cancel: function (id) {
          window.clearTimeout(id);
        },
      };
      const started = t.now();
      const timer = t.wait(function () {
        if (t.now() - started < 2000) go(planetFitnessIosStoreHref());
      }, 900);
      if (typeof document !== "undefined" && document.addEventListener) {
        document.addEventListener(
          "visibilitychange",
          function () {
            if (document.hidden && timer != null && t.cancel) t.cancel(timer);
          },
          { once: true }
        );
      }
      go(href);
      return true;
    }
    go(href);
    return true;
  }

  function bindPlanetFitnessLaunch() {
    const btn = $("btn-planet-fitness");
    if (!btn) return;
    btn.addEventListener("click", function (ev) {
      if (ev && ev.preventDefault) ev.preventDefault();
      openPlanetFitnessApp();
    });
  }

  /** Unified tab shell on web + phone — same Today / Trends / Log / Kitchen / Labs / More. */
  function useTabShell() {
    return true;
  }

  /** @deprecated alias — kept so any residual callers keep working */
  function isMobileShell() {
    return useTabShell();
  }

  function goMobileTab(tab) {
    mobileActiveTab = tab || "today";
    document.body.classList.add("m-shell");
    document.body.dataset.mActive = mobileActiveTab;
    const bar = $("mobile-tabbar");
    if (bar) {
      bar.hidden = false;
      bar.querySelectorAll(".tab-btn").forEach((btn) => {
        const on = btn.getAttribute("data-m-tab") === mobileActiveTab;
        btn.classList.toggle("active", on);
        if (on) btn.setAttribute("aria-current", "page");
        else btn.removeAttribute("aria-current");
      });
    }
    // Connections (Google reconnect) lives under More via data-m-panel — no extra hide logic
    syncMacroStripVisibility();
    window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? "auto" : "smooth" });
    // After layout paints, resize charts that were built while hidden
    requestAnimationFrame(() => {
      requestAnimationFrame(() => resizeAllCharts());
    });
  }

  /** Map Lift/Meal/Targets pill → collapsible key in the hub grid. */
  const TODAY_PILL_COLLAPSE = {
    lift: "lift",
    meal: "meal-sum",
    targets: "targets",
  };

  function setPanelCollapse(key, open) {
    if (!key) return;
    const root = $("today-hub") || document;
    const head =
      root.querySelector(`[data-collapse="${key}"]`) ||
      document.querySelector(`[data-collapse="${key}"]`);
    const body =
      root.querySelector(`[data-collapse-body="${key}"]`) ||
      document.querySelector(`[data-collapse-body="${key}"]`);
    if (!head || !body) return;
    const next = !!open;
    head.setAttribute("aria-expanded", next ? "true" : "false");
    head.classList.toggle("is-collapsed", !next);
    body.hidden = !next;
    collapseOpen[key] = next;
    persistCollapseOpen();
  }

  function setTodayPill(name) {
    const pills = $("today-mobile-pills");
    if (!pills) return;
    pills.querySelectorAll(".pill").forEach((p) => {
      const on = p.getAttribute("data-today-pill") === name;
      p.classList.toggle("active", on);
      p.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll("#today-hub-grid .today-panel").forEach((panel) => {
      panel.classList.toggle(
        "today-panel-active",
        panel.getAttribute("data-today-panel") === name
      );
    });
    // When switching pills: force inactive sections collapsed so Meal/Targets
    // don't stay open from a previous visit. Active section keeps preference
    // (defaults all closed — user expands the subhead if they want content).
    Object.entries(TODAY_PILL_COLLAPSE).forEach(([pill, key]) => {
      if (pill === name) {
        setPanelCollapse(key, collapseOpen[key] === true);
      } else {
        // Leaving a pill always collapses it so the next visit starts closed
        setPanelCollapse(key, false);
      }
    });
  }

  function syncMobileShell() {
    const bar = $("mobile-tabbar");
    const pills = $("today-mobile-pills");
    document.body.classList.add("m-shell");
    if (bar) bar.hidden = false;
    if (pills) pills.hidden = false;
    goMobileTab(mobileActiveTab);
    const activePill = document.querySelector(
      "#today-hub-grid .today-panel.today-panel-active"
    );
    setTodayPill(
      (activePill && activePill.getAttribute("data-today-panel")) || "lift"
    );
  }

  function initMobileShell() {
    syncMobileShell();
    // Re-apply admin card visibility when crossing narrow breakpoint
    try {
      window.matchMedia(NARROW_MQ).addEventListener("change", syncMobileShell);
    } catch (_) {
      window.addEventListener("resize", syncMobileShell);
    }
    const bar = $("mobile-tabbar");
    if (bar) {
      bar.addEventListener("click", (ev) => {
        const btn = ev.target.closest("[data-m-tab]");
        if (!btn) return;
        goMobileTab(btn.getAttribute("data-m-tab"));
      });
    }
    const pills = $("today-mobile-pills");
    if (pills) {
      pills.addEventListener("click", (ev) => {
        const btn = ev.target.closest("[data-today-pill]");
        if (!btn) return;
        setTodayPill(btn.getAttribute("data-today-pill"));
      });
    }
    // More-tab admin mirrors desktop header buttons (phone only)
    if ($("btn-refresh-mobile")) {
      $("btn-refresh-mobile").addEventListener("click", () => loadDashboard(true));
    }
  }

  function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    // Only register on secure contexts / localhost / private IPs used over Tailscale
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").catch(() => {
        /* offline shell is best-effort */
      });
    });
  }

  /** True after auth/status says we may load personal APIs (signed in, or legacy no-auth). */
  let bootAllowsData = false;
  /** First blocking /api/dashboard has settled (ok or fail). Quiet polls never flip this. */
  let firstDashboardSettled = false;

  function setFirstLoadVisible(visible, message) {
    const shell = $("app-shell");
    const el = $("today-first-load");
    if (shell) shell.classList.toggle("is-first-loading", !!visible);
    if (el) {
      el.hidden = !visible;
      el.inert = !visible;
      el.setAttribute("aria-hidden", visible ? "false" : "true");
      el.setAttribute("aria-busy", visible ? "true" : "false");
    }
    const msg = $("today-first-load-msg");
    if (msg && message) msg.textContent = message;
  }

  function finishFirstDashboardLoad() {
    if (firstDashboardSettled) return;
    firstDashboardSettled = true;
    setFirstLoadVisible(false);
  }

  function showLoginGate(message) {
    bootAllowsData = false;
    finishFirstDashboardLoad();
    clearAlerts();
    const gate = $("auth-gate");
    const shell = $("app-shell");
    const tabbar = $("mobile-tabbar");
    if (gate) gate.hidden = false;
    if (shell) shell.hidden = true;
    if (tabbar) tabbar.hidden = true;
    const err = $("auth-gate-error");
    if (err) {
      const params = new URLSearchParams(window.location.search);
      err.textContent = message || params.get("auth_error") || "";
    }
  }

  function showAppShell(user) {
    const gate = $("auth-gate");
    const shell = $("app-shell");
    if (gate) gate.hidden = true;
    if (shell) shell.hidden = false;
    if (!firstDashboardSettled) setFirstLoadVisible(true, "Loading Today…");
    const line = $("auth-user-line");
    if (line && user) {
      line.textContent = user.email
        ? `Signed in as ${user.display_name || user.email} · ${user.email}`
        : `Signed in · ${user.display_name || user.id || ""}`;
    }
  }

  function isAuthRequiredError(res, data, errMsg) {
    if (res && res.status === 401) return true;
    if (data && (data.error === "auth_required" || data.error === "unauthorized")) return true;
    const m = String(errMsg || "");
    return /HTTP 401|auth_required|unauthorized|session expired/i.test(m);
  }

  async function checkAuthAndBoot() {
    try {
      const res = await fetch("/api/auth/status", { cache: "no-store", credentials: "same-origin" });
      const st = await res.json();
      if (!st.auth_required) {
        // Legacy mode: show app without Google login
        bootAllowsData = true;
        showAppShell({ display_name: "local", email: "" });
        refreshAskAuthStatus();
        loadDashboard(false);
        return;
      }
      if (!st.authenticated) {
        // Expected path when signed out — login only, no dashboard fetch
        showLoginGate();
        return;
      }
      bootAllowsData = true;
      showAppShell(st.user);
      refreshAskAuthStatus();
      loadDashboard(false);
    } catch (e) {
      showLoginGate(`Auth check failed: ${e.message}`);
    }
  }

  let quietLoadInFlight = false;
  let blockingLoadInFlight = false;
  let dashboardLoadGen = 0;
  let lastLiveFingerprint = "";
  const QUIET_POLL_MS = 3 * 60 * 1000;

  async function loadDashboard(forceRefresh = false, opts) {
    // Guard: if used as a raw click handler, first arg is an Event (truthy).
    if (forceRefresh && typeof forceRefresh !== "boolean") {
      forceRefresh = false;
    }
    const quiet = !!(opts && opts.quiet);
    // Never hit /api/dashboard until boot confirmed auth (avoids 401 toast on cold open)
    if (!bootAllowsData) {
      if (!quiet) showLoginGate();
      return;
    }
    if (quiet && (quietLoadInFlight || blockingLoadInFlight)) return;
    if (quiet) quietLoadInFlight = true;
    else {
      blockingLoadInFlight = true;
      dashboardLoadGen += 1;
    }
    const loadGen = dashboardLoadGen;
    if (!quiet && $("btn-refresh")) $("btn-refresh").disabled = true;
    // Don't wipe success toasts from inventory remove/add mid-action.
    const meta = $("meta-line");
    const started = Date.now();
    let tick = null;
    if (!quiet && !firstDashboardSettled) {
      setFirstLoadVisible(true, forceRefresh ? "Refreshing Today…" : "Loading Today…");
    }
    if (!quiet) {
      if (meta) {
        meta.textContent = forceRefresh
          ? "Refreshing Google Health (forced)…"
          : "Loading dashboard (local + cache)…";
      }
      tick = setInterval(() => {
        const sec = Math.round((Date.now() - started) / 1000);
        if (meta) {
          meta.textContent = forceRefresh
            ? `Refreshing data… ${sec}s`
            : `Loading… ${sec}s (uses ~1h cache for Health)`;
        }
        if (!firstDashboardSettled) {
          setFirstLoadVisible(
            true,
            forceRefresh ? `Refreshing Today… ${sec}s` : `Loading Today… ${sec}s`
          );
        }
      }, 500);
    }
    try {
      const url = forceRefresh === true ? "/api/dashboard?refresh=1" : "/api/dashboard";
      const res = await fetch(url, { cache: "no-store", credentials: "same-origin" });
      if (res.status === 401) {
        showLoginGate("Session expired — sign in again.");
        return;
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (isAuthRequiredError(res, data)) {
        showLoginGate("Session expired — sign in again.");
        return;
      }
      // Soft errors (partial data) live under meta.error — still render.
      if (data.error && !data.sessions && !data.meta) {
        throw new Error(data.error);
      }
      if (quiet && (blockingLoadInFlight || loadGen !== dashboardLoadGen)) return;
      const fp = liveFingerprint(data);
      if (quiet && fp === lastLiveFingerprint) {
        return;
      }
      lastLiveFingerprint = fp;
      render(data, { quiet });
      setLogDateFromTrainingDay(data);
      applyManualLogSessionPrefill(data);
      applyManualLogPlanPrefill(data);
      if (!quiet && data.meta && data.meta.error) {
        showAlert(`Partial load: ${data.meta.error}`, "warn", { persist: true });
      }
    } catch (e) {
      if (isAuthRequiredError(null, null, e && e.message)) {
        showLoginGate("Session expired — sign in again.");
        return;
      }
      if (quiet) return;
      clearAlerts();
      showAlert(`Failed to load dashboard: ${e.message}`, "err", { persist: true });
      if (meta) meta.textContent = `Load failed: ${e.message}`;
    } finally {
      if (tick) clearInterval(tick);
      if (!quiet && $("btn-refresh")) $("btn-refresh").disabled = false;
      if (quiet) quietLoadInFlight = false;
      else {
        blockingLoadInFlight = false;
        finishFirstDashboardLoad();
      }
    }
  }

  function startQuietPoll() {
    if (window.__fitdashQuietPoll) return;
    window.__fitdashQuietPoll = true;
    const tick = () => {
      if (document.visibilityState !== "visible") return;
      loadDashboard(false, { quiet: true });
    };
    setInterval(tick, QUIET_POLL_MS);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") tick();
    });
  }

  /** Drop saved rows so the next save is another set, not a second copy. */
  function resetManualLogExercises() {
    const wrap = $("exercise-rows");
    if (!wrap) return;
    wrap.innerHTML = "";
    if (wrap.dataset) {
      delete wrap.dataset.userTouched;
      delete wrap.dataset.planSeeded;
    }
    addExerciseRow();
  }

  async function submitWorkout(ev) {
    ev.preventDefault();
    const saveBtn = $("btn-save");
    if (saveBtn && saveBtn.dataset.inflight) return;
    const submissionId = newSubmissionId();
    if (saveBtn) saveBtn.dataset.inflight = submissionId;
    const status = $("log-status");
    const draft = manualLogDraftState();
    function releaseSave() {
      if (saveBtn) delete saveBtn.dataset.inflight;
    }
    if (draft.partial) {
      status.textContent = "";
      releaseSave();
      showAlert(
        "Finish weight, sets, and reps on every row you started. Empty rows are not saved.",
        "warn"
      );
      return;
    }
    if (!draft.exercises.length) {
      status.textContent = "";
      releaseSave();
      showAlert(
        "Enter weight, sets, and reps for at least one lift. Empty rows are not saved.",
        "warn"
      );
      return;
    }
    const unnamed = draft.exercises.some((ex) => !ex.name);
    if (unnamed) {
      status.textContent = "";
      releaseSave();
      showAlert("Pick an exercise for each row you filled.", "warn");
      return;
    }
    status.textContent = "Saving…";
    $("btn-save").disabled = true;
    const body = {
      // Current dropdown, including an explicit change after prefill (#895).
      session_type: $("session_type").value,
      // True only when the athlete changed the dropdown; the server's
      // same-day guard leaves an explicit pick alone.
      session_type_explicit: !!(
        $("session_type") &&
        $("session_type").dataset &&
        $("session_type").dataset.userPick === "1"
      ),
      date: $("log-date").value,
      notes: $("log-notes").value,
      exercises: draft.exercises,
      planned_exercises: plannedExercisesFromState(state),
      submission_id: submissionId,
      tz: (state && state.meta && state.meta.timezone) || "America/New_York",
      viewer_tz: Intl.DateTimeFormat().resolvedOptions().timeZone || "",
    };
    const wake =
      (state &&
        state.today &&
        state.today.wake_window &&
        state.today.wake_window.last_wake_at) ||
      (state && state.sleep_battery && state.sleep_battery.last_wake_at) ||
      "";
    if (wake) body.last_wake_at = wake;
    try {
      const res = await fetch("/api/workouts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        throw new Error(data.message || data.error || `HTTP ${res.status}`);
      }
      const prs = data.auto_prs || [];
      const prBit = prs.length ? ` · PRs: ${prs.join(", ")}` : "";
      const write = data.write || {};
      status.textContent = `Saved to ${write.path || "turso"} · verified=${write.verified_on_readback}${prBit}`;
      showAlert(
        prs.length
          ? `Workout saved. Auto-PR: ${prs.join(", ")}`
          : "Workout logged and re-read successfully.",
        "ok"
      );
      resetManualLogExercises();
      await loadDashboard(false);
    } catch (e) {
      status.textContent = "";
      showAlert(`Log failed: ${e.message}`, "err");
    } finally {
      if (saveBtn) {
        saveBtn.disabled = false;
        delete saveBtn.dataset.inflight;
      }
    }
  }

  async function finishWorkout() {
    const btn = $("btn-finish");
    const status = $("log-status");
    if (btn && btn.dataset.inflight) return;
    if (btn) btn.dataset.inflight = "1";
    const sessionType = ($("session_type") && $("session_type").value) || "";
    if (!sessionType) {
      if (btn) delete btn.dataset.inflight;
      showAlert("Pick a session before finishing.", "warn");
      return;
    }
    if (status) status.textContent = "Finishing…";
    if (btn) btn.disabled = true;
    try {
      const res = await fetch("/api/workouts/finish", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_type: sessionType,
          date: ($("log-date") && $("log-date").value) || logDayISO(),
          planned_exercises: plannedExercisesFromState(state),
          tz: (state && state.meta && state.meta.timezone) || "America/New_York",
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        throw new Error(data.message || data.error || `HTTP ${res.status}`);
      }
      const skipped = (data.skipped || []).length;
      if (status) status.textContent = skipped ? `Finished · ${skipped} skipped` : "Workout finished";
      showAlert(
        skipped
          ? `Workout finished. ${skipped} planned lift${skipped === 1 ? "" : "s"} skipped.`
          : "Workout finished.",
        "ok"
      );
      await loadDashboard(false);
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Finish failed: ${e.message}`, "err");
    } finally {
      if (btn) {
        btn.disabled = false;
        delete btn.dataset.inflight;
      }
    }
  }

  async function submitIngredient(ev) {
    ev.preventDefault();
    const status = $("ing-status");
    if (status) status.textContent = "Saving…";
    const servingGRaw = ($("ing-serving-g") && $("ing-serving-g").value.trim()) || "";
    const servingG = servingGRaw === "" ? null : Number(servingGRaw);
    const body = {
      name: $("ing-name").value.trim(),
      category: $("ing-category").value,
      serving_label: ($("ing-serving") && $("ing-serving").value.trim()) || "",
      calories: Number($("ing-cal").value),
      protein_g: Number($("ing-p").value),
      carbs_g: Number($("ing-c").value),
      fat_g: Number($("ing-f").value),
      stock: "in",
      in_stock: true,
    };
    const fiber = optionalMicroNumber($("ing-fiber") && $("ing-fiber").value);
    const sugar = optionalMicroNumber($("ing-sugar") && $("ing-sugar").value);
    const sodium = optionalMicroNumber($("ing-sodium") && $("ing-sodium").value);
    if (fiber != null) body.fiber_g = fiber;
    if (sugar != null) body.sugar_g = sugar;
    if (sodium != null) body.sodium_mg = sodium;
    // Prefer weighable grams; macros apply to this mass. Never invent grams.
    if (Number.isFinite(servingG) && servingG > 0) {
      body.serving_g = servingG;
      if (!body.serving_label) body.serving_label = `${Math.round(servingG)}g`;
    } else if (!body.serving_label) {
      body.serving_label = "1 serving";
    }
    const gramsErr = assertServingGramsOrExplain(body);
    if (gramsErr) {
      if (status) status.textContent = "";
      const gramsInput = $("ing-serving-g");
      if (gramsInput) gramsInput.focus();
      showAlert(gramsErr, "err");
      return;
    }
    try {
      const res = await fetch("/api/inventory/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      if (status) status.textContent = `Saved ${body.name}`;
      showAlert(`Inventory updated: ${body.name}`, "ok");
      $("ing-name").value = "";
      if ($("ing-serving-g")) $("ing-serving-g").value = "";
      if ($("ing-serving")) $("ing-serving").value = "";
      if ($("ing-fiber")) $("ing-fiber").value = "";
      if ($("ing-sugar")) $("ing-sugar").value = "";
      if ($("ing-sodium")) $("ing-sodium").value = "";
      if (data.inventory) {
        applyInventoryUpdate(data.inventory);
      }
      try {
        await generatePlan();
      } catch (_) {
        /* optional */
      }
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Inventory save failed: ${e.message}`, "err");
    }
  }

  function renderCoachTargetRec(coach) {
    const box = $("coach-targets-rec");
    const btn = $("btn-apply-coach-targets");
    if (!box) return;
    const rec = (coach && coach.nutrition_targets) || {};
    const recd = rec.recommended;
    if (!recd) {
      box.hidden = true;
      if (btn) btn.disabled = true;
      return;
    }
    const applied = rec.applied || {};
    const delta = rec.delta || {};
    const reasons = rec.reasons || [];
    const dCal = delta.calories || 0;
    const dSign = dCal > 0 ? "+" : "";
    box.hidden = false;
    box.innerHTML = `
      <p class="muted" style="margin:0 0 0.4rem;font-size:0.85rem">
        Coach recommendation · phase <strong>${rec.phase || "—"}</strong>
        ${rec.abstain ? " · <em>abstain calories (thin data)</em>" : ""}
      </p>
      <div class="chart-summary-row">
        <div class="chart-summary-chip">
          <span class="chip-k">Recommended</span>
          <span class="chip-v">${recd.calories} / ${recd.protein_g}P / ${recd.carbs_g}C / ${recd.fat_g}F${
            recd.fiber_g != null || recd.sugar_g != null || recd.sodium_mg != null
              ? ` · Fi ${recd.fiber_g != null ? recd.fiber_g : "—"}g / Su ${
                  recd.sugar_g != null ? recd.sugar_g : "—"
                }g / Na ${recd.sodium_mg != null ? recd.sodium_mg : "—"}mg`
              : ""
          }</span>
          <span class="chip-s">${dSign}${dCal} kcal vs applied ${applied.calories || "—"}</span>
        </div>
        <div class="chart-summary-chip">
          <span class="chip-k">TDEE hat</span>
          <span class="chip-v">${rec.tdee_kcal != null ? rec.tdee_kcal : "—"}</span>
          <span class="chip-s">${rec.tdee_days || 0} present days · wearable estimate</span>
        </div>
      </div>
      <ul class="reasons" style="margin:0.4rem 0 0;font-size:0.8rem">
        ${reasons.map((r) => `<li>${r}</li>`).join("")}
      </ul>
    `;
    if (btn) btn.disabled = !recd;
  }

  async function applyCoachTargets() {
    const status = $("targets-status");
    if (status) status.textContent = "Applying coach targets…";
    try {
      const res = await fetch("/api/targets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ apply_coach: true }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      const t = data.targets || {};
      hydrateTargetsForm(t);
      const msg = formatCoachAppliedMessage(t);
      if (status) status.textContent = msg;
      showAlert(msg, "ok");
      try {
        await loadDashboard();
      } catch (reloadErr) {
        showAlert(
          `Targets written; dashboard reload failed: ${reloadErr.message}`,
          "err"
        );
      } finally {
        hydrateTargetsForm(t);
      }
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Apply coach targets failed: ${e.message}`, "err");
    }
  }

  async function submitTargets(ev) {
    ev.preventDefault();
    const status = $("targets-status");
    if (status) status.textContent = "Saving…";
    const wgRaw = $("tgt-weight-goal") ? $("tgt-weight-goal").value : "";
    const phaseRaw = $("tgt-phase") ? $("tgt-phase").value : "";
    const fiberRaw = $("tgt-fiber") ? $("tgt-fiber").value : "";
    const sugarRaw = $("tgt-sugar") ? $("tgt-sugar").value : "";
    const sodiumRaw = $("tgt-sodium") ? $("tgt-sodium").value : "";
    const body = {
      calories: Number($("tgt-cal").value),
      protein_g: Number($("tgt-p").value),
      carbs_g: Number($("tgt-c").value),
      fat_g: Number($("tgt-f").value),
      fiber_g: fiberRaw === "" || fiberRaw == null ? null : Number(fiberRaw),
      sugar_g: sugarRaw === "" || sugarRaw == null ? null : Number(sugarRaw),
      sodium_mg: sodiumRaw === "" || sodiumRaw == null ? null : Number(sodiumRaw),
      // Empty string clears the goal; omit is not used so chart stays in sync
      weight_goal_lbs: wgRaw === "" || wgRaw == null ? null : Number(wgRaw),
      phase: phaseRaw || null,
    };
    try {
      const res = await fetch("/api/targets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      if (status) status.textContent = "Targets saved";
      showAlert("Daily targets saved", "ok");
      await loadDashboard();
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Targets save failed: ${e.message}`, "err");
    }
  }

  function setMealPlanBusy(busy) {
    const banner = $("meal-plan-refreshing");
    if (banner) banner.hidden = !busy;

    const btn = $("btn-generate-meal");
    if (btn) {
      btn.disabled = !!busy;
      if (busy) btn.setAttribute("aria-busy", "true");
      else btn.removeAttribute("aria-busy");
    }

    const el = $("meal-plan-result");
    if (!el) return;
    el.classList.toggle("is-refreshing", !!busy);
    if (busy) el.setAttribute("aria-busy", "true");
    else el.removeAttribute("aria-busy");
  }

  /** Rebuild rest-of-day meal plan after inventory add/edit/remove/stock. Meal only. */
  async function generatePlan() {
    const box = $("meal-plan-result");
    if (box && box.getAttribute("aria-busy") === "true") return;
    setMealPlanBusy(true);
    try {
      const res = await fetch("/api/meal-plan/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      renderMealPlan(data.plan);
    } catch (e) {
      showAlert(`Meal plan failed: ${e.message}`, "err");
    } finally {
      setMealPlanBusy(false);
    }
  }
  window.generateMealPlan = generatePlan;

  const WORKOUT_PLAN_TRIGGER_IDS = [
    "btn-generate-workout",
    "btn-force-session-push",
    "btn-force-session-pull",
    "btn-force-session-legs",
  ];
  const WORKOUT_PLAN_REFRESH_LABEL = "Refreshing plan…";
  const WORKOUT_PLAN_IDLE_LABEL = "Refresh plan";

  function setWorkoutPlanBusy(busy) {
    WORKOUT_PLAN_TRIGGER_IDS.forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.disabled = !!busy;
      if (busy) {
        el.setAttribute("aria-busy", "true");
        el.classList.add("is-refreshing");
      } else {
        el.removeAttribute("aria-busy");
        el.classList.remove("is-refreshing");
      }
      if (id !== "btn-generate-workout") return;
      if (busy) {
        if (el.dataset.idleLabel == null) el.dataset.idleLabel = el.textContent;
        el.textContent = WORKOUT_PLAN_REFRESH_LABEL;
      } else {
        el.textContent = el.dataset.idleLabel || WORKOUT_PLAN_IDLE_LABEL;
        delete el.dataset.idleLabel;
      }
    });

    const banner = $("workout-plan-refreshing");
    if (banner) banner.hidden = !busy;

    ["today-workout", "workout-plan-result"].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.classList.toggle("is-refreshing", !!busy);
      if (busy) el.setAttribute("aria-busy", "true");
      else el.removeAttribute("aria-busy");
    });
  }

  async function generateWorkoutPlan(sessionType) {
    const btn = $("btn-generate-workout");
    if (btn && btn.getAttribute("aria-busy") === "true") return;
    setWorkoutPlanBusy(true);
    try {
      const res = await fetch("/api/workout-plan/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(sessionType ? { session_type: sessionType } : {}),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      renderWorkoutPlan(data.plan);
      showAlert(
        data.plan && data.plan.is_rest_day
          ? "Rest day suggested"
          : `Workout plan: ${(data.plan && data.plan.session_type) || "session"}`,
        "ok"
      );
    } catch (e) {
      showAlert(`Workout plan failed: ${e.message}`, "err");
    } finally {
      setWorkoutPlanBusy(false);
    }
  }

  async function submitEquipmentInventory(ev) {
    ev.preventDefault();
    const status = $("eq-status");
    const maxRaw = $("eq-max") && $("eq-max").value;
    const body = {
      name: $("eq-name").value.trim(),
      tag: $("eq-tag").value,
      max_weight_lbs: maxRaw === "" || maxRaw == null ? null : Number(maxRaw),
      source: ($("eq-source") && $("eq-source").value) || "owned",
    };
    try {
      const res = await fetch("/api/equipment/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      if (status) status.textContent = "Saved";
      showAlert(`Gear saved: ${body.name}`, "ok");
      $("eq-name").value = "";
      $("eq-max").value = "";
      if (data.equipment && state && state.workout_store) {
        state.workout_store.equipment = data.equipment;
        renderEquipmentInventory(state.workout_store);
        renderExerciseCatalog(state.workout_store);
      }
      await loadDashboard(false);
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Gear save failed: ${e.message}`, "err");
    }
  }

  async function submitWorkoutGoals(ev) {
    ev.preventDefault();
    const status = $("workout-goals-status");
    const body = {
      split: $("wg-split").value,
      exercises_per_session: Number($("wg-count").value) || 5,
      rest_if_recovery_below: Number($("wg-rest").value) || 40,
      rotation: ["push", "pull", "legs"],
      prefer_compounds_first: true,
      progression: "double_progression",
    };
    try {
      const res = await fetch("/api/workout/goals", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      if (status) status.textContent = "Goals saved";
      showAlert("Training goals saved", "ok");
      await loadDashboard(false);
    } catch (e) {
      if (status) status.textContent = "";
      showAlert(`Goals save failed: ${e.message}`, "err");
    }
  }

  /** @type {{role: string, content: string}[]} */
  let askHistory = [];

  function formatAskContent(text, role) {
    const raw = text == null ? "" : String(text);
    // User messages stay plain text (no HTML injection from the input box).
    if (role === "user" || typeof marked === "undefined" || !marked.parse) {
      const div = document.createElement("div");
      div.className = "ask-body ask-body-plain";
      div.textContent = raw;
      return div;
    }
    const div = document.createElement("div");
    div.className = "ask-body ask-md";
    try {
      if (typeof marked.setOptions === "function") {
        marked.setOptions({ gfm: true, breaks: true });
      }
      // marked@12 exposes marked.parse; older builds used marked() as a function.
      const html =
        typeof marked.parse === "function" ? marked.parse(raw) : marked(raw);
      div.innerHTML = html;
    } catch (_) {
      div.className = "ask-body ask-body-plain";
      div.textContent = raw;
    }
    return div;
  }

  function renderAskMessages() {
    const box = $("ask-messages");
    if (!box) return;
    box.innerHTML = "";
    for (const turn of askHistory) {
      const el = document.createElement("div");
      el.className = `ask-msg ${turn.role === "user" ? "user" : "assistant"}`;
      const role = document.createElement("span");
      role.className = "ask-role";
      role.textContent = turn.role === "user" ? "You" : "Grok";
      const body = formatAskContent(turn.content, turn.role);
      el.appendChild(role);
      el.appendChild(body);
      box.appendChild(el);
    }
    box.scrollTop = box.scrollHeight;
  }

  async function refreshAskAuthStatus() {
    const el = $("ask-auth-status");
    if (!el) return;
    try {
      const res = await fetch("/api/ask/status");
      const data = await res.json();
      if (data.ok) {
        const src =
          data.source === "supergrok_session"
            ? "SuperGrok session"
            : data.source === "xai_api_key"
              ? "XAI_API_KEY"
              : data.source || "auth";
        const who = data.email ? ` (${data.email})` : "";
        el.textContent = `Ready · ${src}${who} · model ${data.model || "default"}`;
      } else {
        el.textContent = data.error || "Grok auth not ready — Connect SuperGrok in More";
      }
    } catch (e) {
      el.textContent = `Could not check Grok auth: ${e.message}`;
    }
  }

  function askErrorHint(message) {
    const msg = String(message || "");
    if (
      /expired|connect super|not connected|unauthorized|no super|session expired/i.test(
        msg
      )
    ) {
      return "\n\nIf SuperGrok expired, open More → Connect SuperGrok and retry.";
    }
    return "";
  }

  async function submitAsk(ev) {
    ev.preventDefault();
    const input = $("ask-question");
    const status = $("ask-status");
    const btn = $("btn-ask");
    const box = $("ask-messages");
    const question = (input && input.value || "").trim();
    if (!question) return;

    askHistory.push({ role: "user", content: question });
    renderAskMessages();
    if (box) box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    if (input) input.value = "";
    if (btn) btn.disabled = true;

    const started = Date.now();
    const tick = setInterval(() => {
      if (!status) return;
      const sec = Math.round((Date.now() - started) / 1000);
      status.textContent =
        `Thinking… ${sec}s — loading your fitness data, then Grok. ` +
        `Reply appears in the chat box above (usually 30–90s; up to ~2 min).`;
    }, 500);
    if (status) {
      status.textContent =
        "Thinking… 0s — loading your fitness data, then Grok. Reply appears in the chat box above.";
    }

    try {
      const res = await fetch("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question,
          history: askHistory.slice(0, -1).slice(-8),
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        throw new Error(data.error || `HTTP ${res.status}`);
      }
      askHistory.push({ role: "assistant", content: data.answer || "(empty reply)" });
      renderAskMessages();
      if (box) box.scrollIntoView({ behavior: "smooth", block: "nearest" });
      const sec = Math.round((Date.now() - started) / 1000);
      const bits = [`${sec}s`];
      if (data.model) bits.push(data.model);
      if (data.fallback_used) bits.push("fallback");
      if (data.auth_source) bits.push(data.auth_source);
      if (data.usage && data.usage.total_tokens != null) {
        bits.push(`${data.usage.total_tokens} tokens`);
      }
      // Local coach actions mutate targets/inventory/plans — refresh UI.
      if (data.action && data.action.ok) {
        bits.push("dashboard reloaded");
        try {
          await loadDashboard(false);
        } catch (_) {
          /* non-fatal */
        }
      }
      if (status) status.textContent = "Done · " + bits.join(" · ");
    } catch (e) {
      askHistory.push({
        role: "assistant",
        content: `Error: ${e.message}${askErrorHint(e.message)}`,
      });
      renderAskMessages();
      if (status) status.textContent = "";
      showAlert(`Ask failed: ${e.message}`, "err");
      await refreshAskAuthStatus();
    } finally {
      clearInterval(tick);
      if (btn) btn.disabled = false;
    }
  }

  function clearAskChat() {
    askHistory = [];
    renderAskMessages();
    const status = $("ask-status");
    if (status) status.textContent = "";
  }

  async function refreshGoogleAuth() {
    const btn = $("btn-google-auth");
    if (btn) btn.disabled = true;
    showAlert("Starting Google Health sign-in…", "ok");
    try {
      // Remote FitDash (Pi / Tailscale): localhost:8788 callback is unreachable from
      // the phone/Mac browser. Use the same public login OAuth (Health scopes) that
      // already redirects to FITDASH_PUBLIC_URL/api/auth/google/callback.
      const host = (location.hostname || "").toLowerCase();
      const isLocalHost =
        host === "localhost" || host === "127.0.0.1" || host === "::1";
      if (!isLocalHost) {
        showAlert(
          "Opening Google sign-in… you’ll return to FitDash over Tailscale HTTPS.",
          "ok"
        );
        window.location.assign("/api/auth/google/start");
        return;
      }
      const res = await fetch("/api/google-health/auth/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force: true }),
      });
      let data = {};
      try {
        data = await res.json();
      } catch (_) {
        data = {};
      }
      if (res.status === 404 || data.error === "not found") {
        throw new Error(
          "Auth API not found — restart the dashboard (Stop the old server, then run Start Resistance Dashboard) so it loads the new code."
        );
      }
      if (!res.ok || !data.ok) {
        throw new Error(data.error || data.message || `HTTP ${res.status}`);
      }
      // Server may force public login path (remote deploy)
      if (data.use_same_window || data.status === "use_login") {
        window.location.assign(data.auth_url || "/api/auth/google/start");
        return;
      }
      if (data.auth_url) {
        window.open(data.auth_url, "_blank", "noopener,noreferrer");
      }
      showAlert(
        data.message ||
          "Complete Google consent in the new tab. Waiting for authorization…",
        "ok"
      );
      // Poll until flow finishes (ok / error) or ~5 minutes.
      const deadline = Date.now() + 5 * 60 * 1000;
      while (Date.now() < deadline) {
        await new Promise((r) => setTimeout(r, 1500));
        const stRes = await fetch("/api/google-health/auth/status", {
          cache: "no-store",
        });
        const st = await stRes.json();
        const flow = (st && st.flow) || {};
        if (flow.status === "ok" || (st.token_ok && flow.status !== "pending")) {
          showAlert(
            flow.message || "Google Health authorized. Refreshing data…",
            "ok"
          );
          await loadDashboard(true);
          return;
        }
        if (flow.status === "error") {
          throw new Error(flow.message || flow.error || "Authorization failed");
        }
      }
      throw new Error(
        "Timed out waiting for Google consent. More → Reconnect Google Health to try again."
      );
    } catch (e) {
      showAlert(`Google auth failed: ${e.message}`, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function init() {
    bindCollapsibles(document);
    if ($("log-date")) {
      $("log-date").value = logDayISO();
      $("log-date").addEventListener("change", () => {
        if ($("log-date").dataset) $("log-date").dataset.userPick = "1";
        // Re-run the same-day guard for the newly picked date.
        applyManualLogSessionPrefill(state);
      });
    }
    if ($("exercise-rows") && !$("exercise-rows").children.length) addExerciseRow();
    bindInventoryListOnce();
    initMobileShell();
    bindPlanetFitnessLaunch();
    registerServiceWorker();
    if ($("btn-add-ex")) {
      $("btn-add-ex").addEventListener("click", () => {
        markManualLogUserTouched();
        addExerciseRow();
      });
    }
    if ($("log-form")) $("log-form").addEventListener("submit", submitWorkout);
    if ($("btn-finish")) $("btn-finish").addEventListener("click", finishWorkout);
    if ($("session_type")) {
      $("session_type").addEventListener("change", () => {
        const el = $("session_type");
        if (el && el.dataset) el.dataset.userPick = "1";
      });
    }
    if ($("session-list")) $("session-list").addEventListener("click", submitHistoryDate);
    if ($("btn-refresh")) $("btn-refresh").addEventListener("click", () => loadDashboard(true));
    if ($("btn-google-auth")) {
      $("btn-google-auth").addEventListener("click", () => refreshGoogleAuth());
    }
    if ($("btn-focus-log")) $("btn-focus-log").addEventListener("click", () => {
      goMobileTab("log");
      $("log-card").scrollIntoView({ behavior: "smooth", block: "start" });
      $("session_type").focus();
    });
    bindDailyQuestClicks();
    if ($("btn-scroll-workout-plan")) {
      $("btn-scroll-workout-plan").addEventListener("click", () => {
        // Training settings live under More; prescription is on Today Lift
        goMobileTab("more");
        openMoreTarget(
          $("training-settings-section") ||
            $("workout-goals-form") ||
            $("exercise-catalog-section")
        );
      });
    }
    if ($("btn-scroll-meal-plan")) {
      $("btn-scroll-meal-plan").addEventListener("click", () => {
        // Meal plan + today-so-far live on Today (Kitchen is setup only)
        goMobileTab("today");
        const el =
          $("meal-plan-card") ||
          $("meal-plan-result") ||
          $("today-so-far-card");
        if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }
    if ($("ingredient-form")) {
      $("ingredient-form").addEventListener("submit", submitIngredient);
    }
    bindRecipesOnce();
    document.addEventListener("fitdash-recipes-saved", async () => {
      try {
        const res = await fetch("/api/recipes");
        const data = await res.json().catch(() => ({}));
        if (data && data.ok && state && state.nutrition_store) {
          state.nutrition_store.recipes = data.recipes || [];
          renderRecipes(state.nutrition_store);
        }
      } catch (err) {
        /* Saved recipe stays stored even if the list refresh fails. */
      }
    });
    resetRecipeForm();
    if ($("targets-form")) {
      $("targets-form").addEventListener("submit", submitTargets);
    }
    if ($("hsa-settings-form")) {
      $("hsa-settings-form").addEventListener("submit", submitHsaSettings);
    }
    if ($("hsa-entry-form")) {
      $("hsa-entry-form").addEventListener("submit", submitHsaEntry);
    }
    if ($("hsa-csv-form")) {
      $("hsa-csv-form").addEventListener("submit", submitHsaCsv);
    }
    if ($("btn-hsa-csv-template") && $("hsa-csv-text")) {
      $("btn-hsa-csv-template").addEventListener("click", () => {
        $("hsa-csv-text").value = HSA_CSV_TEMPLATE;
      });
    }
    if ($("labs-upload-form")) {
      $("labs-upload-form").addEventListener("submit", submitLabsUpload);
    }
    if ($("btn-labs-delete")) {
      $("btn-labs-delete").addEventListener("click", submitLabsDelete);
    }
    if ($("btn-apply-coach-targets")) {
      $("btn-apply-coach-targets").addEventListener("click", applyCoachTargets);
    }
    if (!document.body.dataset.phaseBaroBound) {
      document.body.dataset.phaseBaroBound = "1";
      document.body.addEventListener("click", (ev) => {
        const btn = ev.target.closest("[data-phase-baro-action]");
        if (!btn || btn.disabled) return;
        const action = btn.getAttribute("data-phase-baro-action");
        const phase = btn.getAttribute("data-phase") || "";
        phaseBaroAct(action, phase);
      });
    }

    if ($("equipment-form")) {
      $("equipment-form").addEventListener("submit", submitEquipmentInventory);
    }
    if ($("library-add-form")) {
      $("library-add-form").addEventListener("submit", submitLibraryAdd);
    }
    const suggestBox = $("suggestions-list");
    if (suggestBox && !suggestBox.dataset.suggestBound) {
      suggestBox.dataset.suggestBound = "1";
      suggestBox.addEventListener("click", async (ev) => {
        const btn = ev.target.closest("button");
        if (!btn || btn.disabled) return;
        const addId = btn.getAttribute("data-suggest-add");
        const dismissId = btn.getAttribute("data-suggest-dismiss");
        const equipId = btn.getAttribute("data-equip-id");
        const choice = btn.getAttribute("data-equip-choice");
        let body = null;
        if (addId) {
          const pick = suggestBox.querySelector(`select[data-suggest-session="${addId}"]`);
          body = {
            action: "add",
            exercise_id: addId,
            group_id: btn.getAttribute("data-group") || "",
            session_type: pick ? pick.value : "",
          };
        } else if (dismissId) {
          body = {
            action: "dismiss",
            exercise_id: dismissId,
            group_id: btn.getAttribute("data-group") || "",
          };
        } else if (equipId && choice) {
          body = { action: "equipment", item_id: equipId, choice: choice };
        }
        if (!body) return;
        btn.disabled = true;
        try {
          const data = await postMuscleSuggestion(body);
          showAlert(data.message || "Updated", data.ok ? "ok" : "warn");
        } catch (e) {
          btn.disabled = false;
          showAlert(e.message || "Suggestion update failed", "err");
        }
      });
    }
    if (!document.body.dataset.libraryEditBound) {
      document.body.dataset.libraryEditBound = "1";
      document.body.addEventListener("click", (ev) => {
        const btn = ev.target.closest("button[data-library-edit]");
        if (!btn) return;
        const id = (btn.getAttribute("data-library-edit") || "").trim();
        if (!id) return;
        beginLibraryEdit(id);
      });
    }
    if (!document.body.dataset.libraryBound) {
      document.body.dataset.libraryBound = "1";
      document.body.addEventListener("click", async (ev) => {
        const btn = ev.target.closest("button[data-library-action]");
        if (!btn || btn.disabled) return;
        const action = btn.getAttribute("data-library-action");
        const id = (btn.getAttribute("data-id") || "").trim();
        if (!id || (action !== "add" && action !== "remove")) return;
        btn.disabled = true;
        try {
          await applyLibraryMembership(id, action === "add");
          showAlert(
            action === "add" ? `Added to library` : `Removed from library`,
            "ok"
          );
        } catch (e) {
          btn.disabled = false;
          showAlert(`Library update failed: ${e.message}`, "err");
        }
      });
    }
    const eqList = $("equipment-list");
    if (eqList && !eqList.dataset.eqBound) {
      eqList.dataset.eqBound = "1";
      eqList.addEventListener("click", async (ev) => {
        const btn = ev.target.closest("button[data-eq-action]");
        if (!btn) return;
        const action = btn.getAttribute("data-eq-action");
        const id = (btn.getAttribute("data-id") || "").trim();
        const name = (btn.getAttribute("data-name") || "").trim();
        if (action === "edit") {
          if ($("eq-name")) $("eq-name").value = name;
          if ($("eq-tag") && btn.getAttribute("data-tag")) {
            $("eq-tag").value = btn.getAttribute("data-tag");
          }
          if ($("eq-max")) $("eq-max").value = btn.getAttribute("data-max") || "";
          if ($("eq-source") && btn.getAttribute("data-source")) {
            $("eq-source").value = btn.getAttribute("data-source");
          }
          $("eq-name") && $("eq-name").focus();
          return;
        }
        if (action !== "remove") return;
        btn.disabled = true;
        try {
          const res = await fetch("/api/equipment/remove", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id, name }),
          });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error(data.error || res.status);
          showAlert(`Removed ${name || id}`, "ok");
          if (data.equipment && state && state.workout_store) {
            state.workout_store.equipment = data.equipment;
            renderEquipmentInventory(state.workout_store);
            renderExerciseCatalog(state.workout_store);
          }
          await loadDashboard(false);
        } catch (e) {
          showAlert(`Remove failed: ${e.message}`, "err");
        } finally {
          btn.disabled = false;
        }
      });
    }
    if ($("workout-goals-form")) {
      $("workout-goals-form").addEventListener("submit", submitWorkoutGoals);
    }
    if ($("btn-generate-workout")) {
      $("btn-generate-workout").addEventListener("click", () => generateWorkoutPlan());
    }
    if ($("btn-force-session-push")) {
      $("btn-force-session-push").addEventListener("click", () => generateWorkoutPlan("push"));
    }
    if ($("btn-force-session-pull")) {
      $("btn-force-session-pull").addEventListener("click", () => generateWorkoutPlan("pull"));
    }
    if ($("btn-force-session-legs")) {
      $("btn-force-session-legs").addEventListener("click", () => generateWorkoutPlan("legs"));
    }
    if ($("ask-form")) {
      $("ask-form").addEventListener("submit", submitAsk);
    }
    if ($("btn-ask-clear")) {
      $("btn-ask-clear").addEventListener("click", clearAskChat);
    }
    startQuietPoll();
    // Auth gate first — do not fetch /api/dashboard or /api/ask/* until signed in
    checkAuthAndBoot();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
  document.addEventListener("click", async (ev) => {
    const tBtn = ev.target && ev.target.closest ? ev.target.closest("[data-target-shift-toggle]") : null;
    if (tBtn) {
      const wrap = tBtn.closest(".target-shift-badge");
      const detail = wrap && wrap.querySelector(".target-shift-detail");
      if (detail) {
        const open = detail.hidden;
        detail.hidden = !open;
        tBtn.setAttribute("aria-expanded", open ? "true" : "false");
      }
      return;
    }
    const swBtn = ev.target && ev.target.closest ? ev.target.closest("[data-inline-start-weight]") : null;
    if (swBtn) {
      ev.preventDefault();
      ev.stopPropagation();
      const wrap = swBtn.closest(".inline-start-weight");
      if (!wrap || wrap.querySelector(".inline-start-form")) return;
      const liftName = swBtn.getAttribute("data-lift-name") || "";
      const liftReps = swBtn.getAttribute("data-lift-reps") || "8";
      const liftSets = swBtn.getAttribute("data-lift-sets") || "3";
      const unitHint = swBtn.getAttribute("data-unit-hint") || "lbs";
      const form = document.createElement("form");
      form.className = "inline-start-form";
      form.innerHTML = `<input type="number" class="inline-start-input" min="0.5" step="0.5" inputmode="decimal" required placeholder="${escQuest(unitHint)}" aria-label="Starting weight for ${escQuest(liftName)} (${escQuest(unitHint)})" />
        <button type="submit" class="primary">Save</button>
        <button type="button" class="inline-start-cancel">Cancel</button>`;
      form.querySelector(".inline-start-cancel").addEventListener("click", () => form.remove());
      form.addEventListener("submit", async (subEv) => {
        subEv.preventDefault();
        const val = Number(form.querySelector(".inline-start-input").value);
        if (!isFinite(val) || val <= 0) return;
        try {
          const day = (state && state.meta && state.meta.local_today) || "";
          const res = await fetch("/api/workouts", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              date: day,
              exercises: [{
                name: liftName,
                sets: [{ weight_lbs: val, reps: Number(liftReps) || 8, sets: Number(liftSets) || 3 }],
              }],
            }),
          });
          const out = await res.json().catch(() => ({}));
          if (!res.ok || out.ok === false) throw new Error(out.error || `HTTP ${res.status}`);
          showAlert(`Logged starting weight for ${liftName}: ${val} ${unitHint}`, "ok");
          form.remove();
          await loadDashboard();
        } catch (err) {
          showAlert(`Could not save starting weight: ${err.message}`, "err");
        }
      });
      wrap.appendChild(form);
      form.querySelector(".inline-start-input").focus();
      return;
    }
  });
})();
