(function () {
  "use strict";

  const state = {
    data: null,
    loading: false,
    swarmToggling: false,
    error: "",
    filters: {
      repo: "",
      budget: "",
      priority: "",
      search: "",
      showDone: true,
      showParked: false,
    },
  };

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function isFixtureMode() {
    try {
      const p = new URLSearchParams(location.search);
      return p.get("fixture") === "1" || p.get("fixture") === "true";
    } catch (_) {
      return false;
    }
  }

  function apiUrl(refresh) {
    const params = new URLSearchParams();
    if (refresh) params.set("refresh", "1");
    if (isFixtureMode()) params.set("fixture", "1");
    const qs = params.toString();
    return "/api/scrumban" + (qs ? "?" + qs : "");
  }

  // --- Silent live auto-updates -------------------------------------------
  const AUTO_REFRESH_INTERVAL_MS = 60000; // matches server 60s ETag cache TTL
  const VISIBILITY_DEBOUNCE_MS = 15000; // skip return-to-tab refresh if fetched recently

  const auto = {
    inFlight: false, // any fetch (initial, manual, silent) currently running
    lastFetchAt: 0, // ms timestamp when the last fetch started/finished
    timer: null,
    started: false,
    pendingManual: false,
    lastSuccessAt: null, // client time of last successful load/refresh
    silentError: "",
  };

  function isVisible() {
    return typeof document.visibilityState === "undefined" || document.visibilityState === "visible";
  }

  function autoRefreshAllowed() {
    return isVisible() && !isFixtureMode();
  }

  function clearAutoTimer() {
    if (auto.timer != null) {
      clearTimeout(auto.timer);
      auto.timer = null;
    }
  }

  function scheduleAutoRefresh() {
    clearAutoTimer();
    if (!auto.started || !autoRefreshAllowed()) return;
    auto.timer = setTimeout(onAutoTick, AUTO_REFRESH_INTERVAL_MS);
  }

  function onAutoTick() {
    auto.timer = null;
    if (autoRefreshAllowed()) {
      silentRefresh();
    }
    scheduleAutoRefresh();
  }

  function silentRefresh() {
    if (!auto.started || !autoRefreshAllowed()) return Promise.resolve(false);
    if (auto.inFlight || state.loading) return Promise.resolve(false); // never overlap fetches
    return fetchScrumban(false, { silent: true });
  }

  function onVisibilityChange() {
    if (!auto.started) return;
    if (!isVisible()) {
      clearAutoTimer(); // no background polling while hidden
      return;
    }
    if (isFixtureMode()) return;
    const sinceLast = Date.now() - auto.lastFetchAt;
    if (!auto.inFlight && sinceLast >= VISIBILITY_DEBOUNCE_MS) {
      silentRefresh();
    }
    scheduleAutoRefresh(); // reset the 60s interval cleanly
  }

  const SCROLL_SELECTORS = [".sb-matrix-scroll", ".sb-chris"];

  function captureUiState() {
    const root = document.getElementById("scrumban-root");
    const snap = {
      winX: window.scrollX || 0,
      winY: window.scrollY || 0,
      scrolls: [],
      focusId: null,
      selStart: null,
      selEnd: null,
    };
    if (!root) return snap;
    for (const sel of SCROLL_SELECTORS) {
      const nodes = root.querySelectorAll(sel);
      for (let i = 0; i < nodes.length; i++) {
        snap.scrolls.push({ sel: sel, idx: i, left: nodes[i].scrollLeft || 0, top: nodes[i].scrollTop || 0 });
      }
    }
    const active = document.activeElement;
    if (active && active.id && root.contains && root.contains(active)) {
      snap.focusId = active.id;
      if (typeof active.selectionStart === "number") {
        snap.selStart = active.selectionStart;
        snap.selEnd = active.selectionEnd;
      }
    }
    return snap;
  }

  function restoreUiState(snap) {
    const root = document.getElementById("scrumban-root");
    if (!snap || !root) return;
    for (const s of snap.scrolls) {
      const nodes = root.querySelectorAll(s.sel);
      const el = nodes[s.idx];
      if (el) {
        el.scrollLeft = s.left;
        el.scrollTop = s.top;
      }
    }
    if (snap.focusId) {
      const el = root.querySelector("#" + snap.focusId);
      if (el && el.focus) {
        try { el.focus({ preventScroll: true }); } catch (_) { el.focus(); }
        if (snap.selStart != null && el.setSelectionRange) {
          try { el.setSelectionRange(snap.selStart, snap.selEnd); } catch (_) {}
        }
      }
    }
    if (window.scrollTo && (window.scrollX !== snap.winX || window.scrollY !== snap.winY)) {
      window.scrollTo(snap.winX, snap.winY);
    }
  }

  function formatClock(ms) {
    try {
      return new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch (_) {
      return new Date(ms).toLocaleTimeString();
    }
  }

  async function fetchScrumban(refresh, opts) {
    const silent = Boolean(opts && opts.silent);
    if (auto.inFlight) {
      // Coalesce: never stack concurrent fetches. A manual click during a
      // background poll is replayed once the in-flight fetch finishes.
      if (refresh && !silent) auto.pendingManual = true;
      return false;
    }
    auto.inFlight = true;
    auto.lastFetchAt = Date.now();
    const snap = silent ? captureUiState() : null;
    if (!silent) {
      state.loading = true;
      state.error = "";
      renderScrumban();
    }
    let ok = false;
    try {
      let res;
      if (refresh && !silent && !isFixtureMode()) {
        res = await fetch("/api/scrumban/refresh", { method: "POST" });
      } else {
        res = await fetch(apiUrl(false));
      }
      const json = await res.json();
      if (!res.ok || !json.ok) {
        throw new Error(json.error || "HTTP " + res.status);
      }
      state.data = json;
      state.error = "";
      auto.silentError = "";
      auto.lastSuccessAt = Date.now();
      ok = true;
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      if (silent && state.data) {
        // Keep the currently rendered board intact on transient failures.
        auto.silentError = msg;
      } else {
        state.error = msg;
      }
    } finally {
      auto.inFlight = false;
      auto.lastFetchAt = Date.now();
      if (!silent) state.loading = false;
      // Silent paths never show the loading state; re-render the (unchanged on
      // failure) board data and restore scroll/focus so nothing jumps.
      renderScrumban();
      if (snap) restoreUiState(snap);
      if (!silent) scheduleAutoRefresh(); // manual/initial refresh resets the 60s timer
      if (auto.pendingManual) {
        auto.pendingManual = false;
        fetchScrumban(true);
      }
    }
    return ok;
  }

  function freshnessText(data) {
    const cache = data.cache || {};
    let txt = cache.fixture
      ? "Fixture mode"
      : (cache.hit ? "Cache hit (" + cache.age_seconds + "s)" : "Live fetch") +
        (cache.etag_hits ? " · " + cache.etag_hits + " ETag 304" : "");
    if (auto.lastSuccessAt) txt += " · Updated " + formatClock(auto.lastSuccessAt);
    if (auto.silentError) txt += " · auto-refresh failed";
    return txt;
  }

  function matchesFilters(card) {
    const f = state.filters;
    if (!f.showParked && card.parked && card.column !== "done") return false;
    if (!f.showDone && card.column === "done") return false;
    if (f.repo && card.repo !== f.repo) return false;
    if (f.budget && card.budget !== f.budget) return false;
    if (f.priority && card.priority !== f.priority) return false;
    if (f.search) {
      const q = f.search.toLowerCase();
      const hay = (
        card.title +
        " " +
        card.repo +
        " " +
        card.repo_short +
        " #" +
        card.number +
        " " +
        (card.labels || []).join(" ")
      ).toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  }

  function renderNeedsChris(items) {
    if (!items || items.length === 0) {
      return (
        '<section class="sb-chris sb-chris-empty" aria-label="Needs Chris">' +
        '<span class="sb-chris-ok">✓ 0 items need Chris</span>' +
        '<span class="sb-cache-meta">All decisions clear across configured repos</span>' +
        "</section>"
      );
    }
    const cardsHtml = items
      .map((it) => {
        const prioBadge = it.priority
          ? '<span class="sb-badge sb-prio-' + esc(it.priority) + '">' + esc(it.priority) + "</span>"
          : "";
        const riskBadge = it.risk_dangerous
          ? '<span class="sb-badge sb-risk" title="risk:dangerous">⚠ risk</span>'
          : "";
        const reason = it.reason
          ? '<div class="sb-chris-reason" title="' + esc(it.reason) + '">' + esc(it.reason) + "</div>"
          : "";
        return (
          '<a class="sb-chris-item" href="' + esc(it.url) + '" target="_blank" rel="noopener noreferrer">' +
          '<div class="sb-chris-item-top">' +
          prioBadge +
          '<span class="sb-repo-tag">' + esc(it.repo_short) + "</span>" +
          '<span class="sb-card-ref">#' + esc(it.number) + "</span>" +
          riskBadge +
          "</div>" +
          '<div class="sb-chris-item-title">' + esc(it.title) + "</div>" +
          reason +
          "</a>"
        );
      })
      .join("");

    return (
      '<section class="sb-chris" aria-label="Needs Chris">' +
      '<div class="sb-chris-head">' +
      '<div class="sb-chris-title">Needs Chris <span class="sb-chris-count">' + items.length + "</span></div>" +
      '<span class="sb-cache-meta">Sorted P0 → P2 · direct GitHub links</span>' +
      "</div>" +
      '<div class="sb-chris-list">' + cardsHtml + "</div>" +
      "</section>"
    );
  }

  async function toggleSwarm() {
    if (state.swarmToggling || isFixtureMode()) return;
    const current = (state.data && state.data.swarm) || {};
    const targetPaused = !Boolean(current.paused);
    state.swarmToggling = true;
    renderScrumban();
    try {
      const res = await fetch("/api/scrumban/swarm/toggle", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paused: targetPaused }),
      });
      const json = await res.json();
      if (res.ok && json && json.ok && state.data) {
        state.data.swarm = json;
      }
    } catch (_) {
      // keep existing UI state on transient toggle error
    } finally {
      state.swarmToggling = false;
      renderScrumban();
    }
  }

  function renderSwarmStrip(data) {
    const sw = data.swarm;
    if (!sw) return "";
    const active = Boolean(sw.active);
    const reason = sw.pause_reason || "";
    const missingToken = reason === "missing_agent_mail_token";
    const badgeCls = active ? "sb-swarm-badge sb-swarm-active" : "sb-swarm-badge sb-swarm-paused";
    const badgeTxt = active ? "● Swarm: Active" : "❚❚ Swarm: Paused";
    const badgeTitle = missingToken
      ? "Paused fail-closed: Agent Mail bearer token not configured on server"
      : active
      ? "Autonomous pull-loop active (polling every " + (sw.interval_sec || 120) + "s)"
      : "Swarm paused by operator";

    const wip = sw.wip || {};
    const pools = ["x-ultra", "muse", "antigravity"];
    const poolPills = pools
      .map((p) => {
        const info = wip[p] || { current: 0, cap: 2, claims: 0 };
        const over = info.current > info.cap;
        const claims = Number(info.claims || 0);
        return (
          '<span class="sb-kpi-pill sb-pool-' + esc(p) + (over ? " over" : "") + '" data-swarm-pool="' + esc(p) + '">' +
          esc(p) +
          ' <span class="sb-num">' + info.current + "/" + info.cap + "</span>" +
          ' <span class="sb-claim-count">· ' + claims + (claims === 1 ? " claim" : " claims") + "</span>" +
          "</span>"
        );
      })
      .join("");

    const hintHtml = missingToken
      ? '<span class="sb-swarm-hint" title="' + esc(sw.agent_mail_token_source || "") + '">Agent Mail token missing</span>'
      : "";
    const btnLabel = state.swarmToggling
      ? "Updating…"
      : sw.paused
      ? "▶ Resume Swarm"
      : "❚❚ Pause Swarm";

    return (
      '<section class="sb-swarm-strip" id="sb-swarm-strip" aria-label="Autonomous Swarm Controls">' +
      '<div class="sb-swarm-left">' +
      '<span class="' + badgeCls + '" id="sb-swarm-badge" title="' + esc(badgeTitle) + '">' + badgeTxt + "</span>" +
      hintHtml +
      '<div class="sb-kpi-group">' + poolPills + "</div>" +
      "</div>" +
      '<div class="sb-swarm-right">' +
      '<button type="button" class="sb-btn-swarm" id="sb-btn-swarm-toggle"' +
      (state.swarmToggling || isFixtureMode() ? " disabled" : "") +
      ">" + btnLabel + "</button>" +
      "</div>" +
      "</section>"
    );
  }

  function renderKpiStrip(data) {
    const kpi = data.kpi || {};
    const cols = kpi.columns || {};
    const budgets = kpi.budgets || {};

    const wipDefs = [
      { id: "ready", label: "Ready" },
      { id: "in_progress", label: "In Progress" },
      { id: "pending_review", label: "Pending Review" },
      { id: "blocked", label: "Blocked" },
    ];
    const colPills = wipDefs
      .map((d) => {
        const info = cols[d.id] || { count: 0, limit: null, over: false };
        const txt = info.limit != null ? info.count + "/" + info.limit : String(info.count);
        return (
          '<span class="sb-kpi-pill' + (info.over ? " over" : "") + '">' +
          esc(d.label) +
          ' <span class="sb-num">' + esc(txt) + "</span></span>"
        );
      })
      .join("");

    const pools = ["x-ultra", "muse", "antigravity"];
    const budgetPills = pools
      .map((p) => {
        const info = budgets[p] || { count: 0, limit: 2, over: false };
        return (
          '<span class="sb-kpi-pill sb-pool-' + esc(p) + (info.over ? " over" : "") + '">' +
          esc(p) +
          ' <span class="sb-num">(' + info.count + "/" + info.limit + ")</span></span>"
        );
      })
      .join("");

    return (
      '<section class="sb-kpi-strip" aria-label="WIP and Execution Budgets">' +
      '<div class="sb-kpi-group"><span class="sb-kpi-label">WIP</span>' + colPills + "</div>" +
      '<div class="sb-kpi-group"><span class="sb-kpi-label">Pools</span>' + budgetPills + "</div>" +
      "</section>"
    );
  }

  function renderFilters(data) {
    const f = state.filters;
    const repos = data.repos || [];
    const repoOpts =
      '<option value="">All repos (' + repos.length + ")</option>" +
      repos
        .map((r) => {
          const sel = f.repo === r.repo ? " selected" : "";
          return '<option value="' + esc(r.repo) + '"' + sel + ">" + esc(r.short) + " · " + esc(r.repo.split("/")[1] || r.repo) + "</option>";
        })
        .join("");

    const budgetOpts = [
      ["", "All budgets"],
      ["x-ultra", "budget:x-ultra"],
      ["muse", "budget:muse"],
      ["antigravity", "budget:antigravity"],
    ]
      .map(([v, lbl]) => '<option value="' + esc(v) + '"' + (f.budget === v ? " selected" : "") + ">" + esc(lbl) + "</option>")
      .join("");

    const prioOpts = [
      ["", "All priorities"],
      ["P0", "P0"],
      ["P1", "P1"],
      ["P2", "P2"],
    ]
      .map(([v, lbl]) => '<option value="' + esc(v) + '"' + (f.priority === v ? " selected" : "") + ">" + esc(lbl) + "</option>")
      .join("");

    const cacheInfo = freshnessText(data);

    return (
      '<section class="sb-filters" aria-label="Board filters">' +
      '<select id="sb-filter-repo" aria-label="Filter by repo">' + repoOpts + "</select>" +
      '<select id="sb-filter-budget" aria-label="Filter by budget">' + budgetOpts + "</select>" +
      '<select id="sb-filter-priority" aria-label="Filter by priority">' + prioOpts + "</select>" +
      '<input id="sb-filter-search" type="search" placeholder="Search issues, #num, labels…" value="' + esc(f.search) + '" />' +
      '<label class="sb-chk"><input type="checkbox" id="sb-toggle-done"' + (f.showDone ? " checked" : "") + " /> Done (7d)</label>" +
      '<label class="sb-chk"><input type="checkbox" id="sb-toggle-parked"' + (f.showParked ? " checked" : "") + " /> Parked (" + (data.kpi ? data.kpi.total_parked : 0) + ")</label>" +
      '<div class="sb-filters-right">' +
      '<span class="sb-cache-meta" id="sb-freshness">' + esc(cacheInfo) + "</span>" +
      '<button type="button" class="sb-btn-refresh" id="sb-btn-refresh"' + (state.loading ? " disabled" : "") + ">" +
      (state.loading ? "Refreshing…" : "↻ Refresh") +
      "</button>" +
      "</div>" +
      "</section>"
    );
  }

  function renderCard(card) {
    const badges = [];
    if (card.priority) {
      badges.push('<span class="sb-badge sb-prio-' + esc(card.priority) + '">' + esc(card.priority) + "</span>");
    }
    if (card.budget) {
      badges.push('<span class="sb-badge sb-budget-' + esc(card.budget) + '">' + esc(card.budget) + "</span>");
    }
    if (card.estimate) {
      badges.push('<span class="sb-badge sb-est">' + esc(card.estimate) + "</span>");
    }
    if (card.risk_dangerous) {
      badges.push('<span class="sb-badge sb-risk" title="risk:dangerous">⚠</span>');
    }
    if (card.parked) {
      badges.push('<span class="sb-badge sb-parked">parked</span>');
    }
    if (card.age_warning) {
      const lvl = card.age_warning.level === "red" ? "sb-age-red" : "sb-age-amber";
      badges.push(
        '<span class="sb-badge ' + lvl + '" title="' + esc(card.age_warning.reason) + '">⏱ ' + esc(card.age_warning.label) + "</span>"
      );
    }

    const prs = card.linked_prs || [];
    const prsHtml = prs.length
      ? '<div class="sb-prs">' +
        prs
          .map((pr) => {
            const ci = pr.ci_state || "unknown";
            const draft = pr.draft ? " draft" : "";
            return (
              '<a class="sb-pr-link" href="' + esc(pr.url) + '" target="_blank" rel="noopener noreferrer" title="' + esc(pr.title) + ' (CI: ' + esc(ci) + ')">' +
              '<span class="sb-ci-dot sb-ci-' + esc(ci) + '"></span>' +
              "PR #" + esc(pr.number) + draft +
              "</a>"
            );
          })
          .join("") +
        "</div>"
      : "";

    const cls =
      "sb-card" +
      (card.parked ? " sb-card-parked" : "") +
      (card.needs_chris ? " sb-card-chris" : "");

    return (
      '<article class="' + cls + '">' +
      '<div class="sb-card-head">' +
      '<a class="sb-card-ref" href="' + esc(card.url) + '" target="_blank" rel="noopener noreferrer">' +
      '<span class="sb-repo-tag">' + esc(card.repo_short) + "</span>" +
      "#" + esc(card.number) +
      "</a>" +
      "</div>" +
      '<a class="sb-card-title" href="' + esc(card.url) + '" target="_blank" rel="noopener noreferrer" title="' + esc(card.title) + '">' +
      esc(card.title) +
      "</a>" +
      (badges.length ? '<div class="sb-badges">' + badges.join("") + "</div>" : "") +
      prsHtml +
      "</article>"
    );
  }

  function renderMatrix(data) {
    const f = state.filters;
    const allCols = data.columns || [];
    const cols = f.showDone ? allCols : allCols.filter((c) => c.id !== "done");
    const lanes = data.lanes || [];
    const filteredCards = (data.cards || []).filter(matchesFilters);

    const byCell = new Map();
    const colTotals = {};
    const laneTotals = {};
    for (const c of cols) colTotals[c.id] = 0;
    for (const l of lanes) laneTotals[l.id] = 0;

    for (const card of filteredCards) {
      const key = card.lane + "::" + card.column;
      if (!byCell.has(key)) byCell.set(key, []);
      byCell.get(key).push(card);
      if (colTotals[card.column] != null) colTotals[card.column] += 1;
      if (laneTotals[card.lane] != null) laneTotals[card.lane] += 1;
    }

    const kpiCols = (data.kpi && data.kpi.columns) || {};
    const headCells =
      '<th class="sb-col-lane">Swimlane</th>' +
      cols
        .map((col) => {
          const info = kpiCols[col.id] || {};
          const over = info.over ? " over" : "";
          const cnt = colTotals[col.id] || 0;
          const lbl = info.limit != null ? cnt + "/" + info.limit : String(cnt);
          return (
            '<th><div class="sb-th-inner"><span>' +
            esc(col.title) +
            '</span><span class="sb-th-count' + over + '">' +
            esc(lbl) +
            "</span></div></th>"
          );
        })
        .join("");

    const rowsHtml = lanes
      .filter((lane) => lane.id !== "unassigned" || (laneTotals[lane.id] || 0) > 0)
      .map((lane) => {
        const laneTotal = laneTotals[lane.id] || 0;
        const cells = cols
          .map((col) => {
            const list = byCell.get(lane.id + "::" + col.id) || [];
            const cellCls =
              "sb-cell" +
              (col.id === "done" ? " sb-cell-done" : "") +
              (col.id === "blocked" ? " sb-cell-blocked" : "");
            if (!list.length) {
              return '<td class="' + cellCls + '"><div class="sb-cell-empty">—</div></td>';
            }
            return (
              '<td class="' + cellCls + '"><div class="sb-cards">' +
              list.map(renderCard).join("") +
              "</div></td>"
            );
          })
          .join("");

        return (
          "<tr>" +
          '<td class="sb-col-lane sb-lane-cell">' +
          '<div class="sb-lane-name">' + esc(lane.title) + "</div>" +
          '<div class="sb-lane-id">' + esc(lane.id) + "</div>" +
          '<div class="sb-lane-total">' + laneTotal + (laneTotal === 1 ? " issue" : " issues") + "</div>" +
          "</td>" +
          cells +
          "</tr>"
        );
      })
      .join("");

    return (
      '<div class="sb-matrix-scroll">' +
      '<table class="sb-table' + (f.showDone ? "" : " sb-hide-done") + '">' +
      "<thead><tr>" + headCells + "</tr></thead>" +
      "<tbody>" + rowsHtml + "</tbody>" +
      "</table>" +
      "</div>"
    );
  }

  function bindEvents(root) {
    const repoSel = root.querySelector("#sb-filter-repo");
    const budgetSel = root.querySelector("#sb-filter-budget");
    const prioSel = root.querySelector("#sb-filter-priority");
    const searchInp = root.querySelector("#sb-filter-search");
    const doneChk = root.querySelector("#sb-toggle-done");
    const parkedChk = root.querySelector("#sb-toggle-parked");
    const refreshBtn = root.querySelector("#sb-btn-refresh");
    const swarmBtn = root.querySelector("#sb-btn-swarm-toggle");

    if (repoSel) repoSel.onchange = (e) => { state.filters.repo = e.target.value; renderScrumban(); };
    if (budgetSel) budgetSel.onchange = (e) => { state.filters.budget = e.target.value; renderScrumban(); };
    if (prioSel) prioSel.onchange = (e) => { state.filters.priority = e.target.value; renderScrumban(); };
    if (searchInp) {
      searchInp.oninput = (e) => {
        const pos = e.target.selectionStart;
        state.filters.search = e.target.value;
        renderScrumban();
        const nextInp = root.querySelector("#sb-filter-search");
        if (nextInp) {
          nextInp.focus();
          try { nextInp.setSelectionRange(pos, pos); } catch (_) {}
        }
      };
    }
    if (doneChk) doneChk.onchange = (e) => { state.filters.showDone = e.target.checked; renderScrumban(); };
    if (parkedChk) parkedChk.onchange = (e) => { state.filters.showParked = e.target.checked; renderScrumban(); };
    if (refreshBtn) refreshBtn.onclick = () => fetchScrumban(true); // manual force-refresh: POST /api/scrumban/refresh
    if (swarmBtn) swarmBtn.onclick = () => toggleSwarm();
  }

  function renderScrumban() {
    const root = document.getElementById("scrumban-root");
    if (!root) return;

    if (state.error && !state.data) {
      root.innerHTML =
        '<div class="sb-warn-bar">Unable to load 2D Scrumban board: ' +
        esc(state.error) +
        ' <button type="button" class="sb-btn-refresh" id="sb-btn-retry" style="margin-left:0.5rem">Retry</button></div>';
      const retry = root.querySelector("#sb-btn-retry");
      if (retry) retry.onclick = () => fetchScrumban(true);
      return;
    }

    if (!state.data) {
      root.innerHTML = '<div class="empty">Loading 2D Scrumban board across repos…</div>';
      return;
    }

    const data = state.data;
    const errEntries = Object.entries(data.repo_errors || {});
    const errHtml = errEntries.length
      ? '<div class="sb-warn-bar">Partial repo fetch warning: ' +
        errEntries.map(([r, msg]) => esc(r) + " (" + esc(msg) + ")").join(" · ") +
        "</div>"
      : "";

    const tabBadge = document.getElementById("board-tab-count");
    if (tabBadge && data.kpi) {
      const n = data.kpi.total_needs_chris || 0;
      tabBadge.textContent = String(n);
      tabBadge.hidden = n <= 0;
    }

    root.innerHTML =
      '<div class="sb-wrap">' +
      renderNeedsChris(data.needs_chris) +
      renderSwarmStrip(data) +
      renderKpiStrip(data) +
      renderFilters(data) +
      errHtml +
      renderMatrix(data) +
      "</div>";

    bindEvents(root);
  }

  window.loadScrumbanBoard = function loadScrumbanBoard(forceRefresh) {
    startAutoRefresh();
    if (state.loading || auto.inFlight) return;
    if (!state.data || forceRefresh) {
      fetchScrumban(Boolean(forceRefresh));
    } else {
      renderScrumban();
    }
  };

  function startAutoRefresh() {
    if (auto.started) return;
    auto.started = true;
    if (typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }
    scheduleAutoRefresh();
  }

  // Exposed for tests / debugging (config + manual trigger).
  window.__scrumbanAutoRefresh = {
    intervalMs: AUTO_REFRESH_INTERVAL_MS,
    debounceMs: VISIBILITY_DEBOUNCE_MS,
    silentRefresh: silentRefresh,
    state: auto,
  };
})();
