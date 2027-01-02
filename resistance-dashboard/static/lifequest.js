/* FitDash Life Quest view. Read-only: GET /api/lifequest. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[c]));

  function statusLabel(card) {
    if (card.status === "locked") return "Locked";
    if (card.status === "done") return "Done";
    if (card.status === "needs_data") return "Needs data";
    if (card.status === "upcoming") return "Upcoming";
    if (card.status === "display") return "Display only";
    return "Open";
  }

  function campaignTitle(id) {
    if (id === "road") return "The $150 Road";
    if (id === "iron") return "Iron Body";
    return id || "";
  }

  function questHtml(card) {
    const locked = card.status === "locked";
    const cls = [
      "lq-quest",
      card.status === "done" ? "is-done" : "",
      locked ? "is-locked" : "",
    ]
      .filter(Boolean)
      .join(" ");
    const lock = card.lock_reason
      ? `<div class="lq-lock">${esc(card.lock_reason)}</div>`
      : "";
    const detail = card.detail ? `<div class="lq-meta">${esc(card.detail)}</div>` : "";
    return `<article class="${cls}" data-quest="${esc(card.id)}">
      <div class="lq-title">${esc(card.title)}</div>
      <div class="lq-meta">${esc(statusLabel(card))}${card.campaign ? " · " + esc(campaignTitle(card.campaign)) : ""}</div>
      ${detail}${lock}
    </article>`;
  }

  function bossHtml(card) {
    const locked = card.status === "locked";
    const lock = card.lock_reason
      ? `<div class="lq-lock">${esc(card.lock_reason)}</div>`
      : "";
    return `<article class="lq-boss${locked ? " is-locked" : ""}" data-boss="${esc(card.id)}">
      <div class="lq-title">${esc(card.title)}</div>
      <div class="lq-meta">${esc(card.date || "")} · ${esc(statusLabel(card))}${card.campaign ? " · " + esc(campaignTitle(card.campaign)) : ""}</div>
      ${card.detail ? `<div class="lq-meta">${esc(card.detail)}</div>` : ""}
      ${lock}
    </article>`;
  }

  function badgeHtml(card) {
    const locked = card.status === "locked" || !card.unlocked;
    const lock = card.lock_reason
      ? `<div class="lq-lock">${esc(card.lock_reason)}</div>`
      : "";
    const date = card.date ? `<div class="lq-meta">${esc(card.date)}</div>` : "";
    return `<article class="lq-badge${card.unlocked ? " is-unlocked" : " is-locked"}" data-badge="${esc(card.id)}">
      <div class="lq-title">${esc(card.title)}</div>
      <div class="lq-meta">${card.unlocked ? "Unlocked" : "Locked"}</div>
      ${date}${lock}
    </article>`;
  }

  function campaignHtml(card) {
    return `<article class="lq-campaign" data-campaign="${esc(card.id)}">
      <div class="lq-title">${esc(card.title || campaignTitle(card.id))}</div>
    </article>`;
  }

  function gigFreshness(gig) {
    if (gig && gig.lock_reason) return gig.lock_reason;
    if (!gig || gig.needs_data) return "Gig data: needs data";
    const bits = [];
    if (gig.avg_as_of) bits.push("as of " + gig.avg_as_of);
    if (gig.avg_source) bits.push(gig.avg_source);
    if (gig.has_instacart_column) bits.push("Instacart column present");
    else bits.push("Instacart column missing");
    return bits.length ? "Gig sync: " + bits.join(" · ") : "Gig sync: inbox present";
  }

  function render(view) {
    const root = $("lifequest-body");
    if (!root || !view) return;
    const prog = view.progress || {};
    const pct = Math.round((Number(prog.progress) || 0) * 100);
    const gig = view.gig || {};
    const avg =
      gig.avg_28d == null
        ? gig.needs_data
          ? "needs data"
          : "—"
        : `$${Number(gig.avg_28d).toFixed(2)}`;
    const campaigns = (view.campaigns && view.campaigns.length)
      ? view.campaigns
      : [
          { id: "road", title: "The $150 Road" },
          { id: "iron", title: "Iron Body" },
        ];
    const rampRows = (view.ramp || [])
      .map(
        (r) =>
          `<tr><td>${esc(r.week_start)}</td><td>$${Number(r.daily).toFixed(0)}</td><td>$${Number(r.weekly_gate).toFixed(0)}</td><td>${r.scored ? "scored" : "display only"}</td></tr>`
      )
      .join("");
    root.innerHTML = `
      <div class="lq-head">
        <div>
          <div class="lq-xp">${esc(view.xp)} XP · Level ${esc(view.level)}</div>
          <div class="lq-meta">${esc(prog.xp_into_level)} / ${esc(prog.xp_for_next)} to next level</div>
        </div>
        <div class="lq-meta">28-day gig avg: ${esc(avg)}${gig.avg_as_of ? " · " + esc(gig.avg_as_of) : ""}</div>
      </div>
      <div class="lq-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><span style="width:${pct}%"></span></div>
      <p class="lq-meta lq-gig-freshness">${esc(gigFreshness(gig))}</p>
      <p class="lq-meta">Campaigns: The $150 Road · Iron Body. XP is derived from verified sources. Launch ${esc(view.launch)}.</p>
      <div class="lq-campaigns">${campaigns.map(campaignHtml).join("")}</div>
      <div class="lq-block"><h3>Today</h3><div class="lq-list">${(view.today_quests || []).map(questHtml).join("")}</div></div>
      <div class="lq-block"><h3>This week</h3><div class="lq-list">${(view.weekly_quests || []).map(questHtml).join("")}</div></div>
      <div class="lq-block"><h3>Bosses</h3><div class="lq-list">${(view.bosses || []).map(bossHtml).join("")}</div></div>
      <div class="lq-block"><h3>Badges</h3><div class="lq-badges">${(view.badges || []).map(badgeHtml).join("")}</div></div>
      <div class="lq-block"><h3>Ramp</h3>
        <table class="lq-ramp"><thead><tr><th>Week</th><th>Daily</th><th>Gate</th><th></th></tr></thead><tbody>${rampRows}</tbody></table>
      </div>`;
  }

  async function load() {
    const root = $("lifequest-body");
    if (!root) return;
    try {
      const res = await fetch("/api/lifequest", { credentials: "same-origin" });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || res.status);
      render(data.lifequest || data);
    } catch (err) {
      root.innerHTML = `<p class="muted">Life Quest unavailable: ${esc(err && err.message ? err.message : err)}</p>`;
    }
  }

  function showGate(message) {
    const gate = $("auth-gate");
    const shell = $("lifequest-shell");
    if (gate) gate.hidden = false;
    if (shell) shell.hidden = true;
    const err = $("auth-gate-error");
    if (err && message) err.textContent = message;
  }

  function showShell() {
    const gate = $("auth-gate");
    const shell = $("lifequest-shell");
    if (gate) gate.hidden = true;
    if (shell) shell.hidden = false;
  }

  async function boot() {
    if (!$("auth-gate")) {
      load();
      return;
    }
    try {
      const res = await fetch("/api/auth/status", { cache: "no-store", credentials: "same-origin" });
      const st = await res.json();
      if (st.auth_required && !st.authenticated) {
        showGate();
        return;
      }
      showShell();
      load();
    } catch (err) {
      showGate(err && err.message ? err.message : "Auth check failed");
    }
  }

  window.FitDashLifeQuest = { render, load, boot };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
