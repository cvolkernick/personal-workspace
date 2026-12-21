// Minimal DOM + fake timer harness for scrumban.js silent auto-refresh tests.
"use strict";
const fs = require("fs");
const vm = require("vm");
const path = require("path");

const SRC = fs.readFileSync(path.join(__dirname, "..", "scrumban.js"), "utf8");

function payload(tag) {
  return {
    ok: true,
    generated_at: new Date().toISOString(),
    repos: [{ repo: "cvolkernick/a", short: "a" }],
    columns: [{ id: "ready", title: "Ready" }, { id: "in_progress", title: "In Progress" }],
    lanes: [{ id: "forge", title: "Forge" }],
    needs_chris: [],
    cards: [{ id: "c1", title: "Card " + tag, repo: "cvolkernick/a", repo_short: "a", number: 1, lane: "forge", column: "ready", labels: [], state: "open" }],
    kpi: { columns: {}, budgets: {}, total_parked: 0, total_needs_chris: 0 },
    repo_errors: {},
    cache: { hit: false, age_seconds: 0 },
  };
}

function makeEnv(opts) {
  opts = opts || {};
  let now = 1_000_000;
  let tid = 0;
  let timers = [];
  const listeners = {};
  const calls = [];
  let fetchImpl = opts.fetchImpl;

  class El {
    constructor(tag) {
      this.tag = tag; this.id = ""; this._html = ""; this.textContent = "";
      this.scrollLeft = 0; this.scrollTop = 0; this.hidden = false;
      this.value = ""; this.checked = false; this.selectionStart = 0; this.selectionEnd = 0;
      this.kids = [];
    }
    set innerHTML(v) {
      this._html = String(v);
      this.kids = [];
      const re = /<(\w+)([^>]*)>/g; let m;
      while ((m = re.exec(this._html))) {
        const attrs = m[2];
        const el = new El(m[1]);
        const id = /\sid="([^"]+)"/.exec(attrs); if (id) el.id = id[1];
        const cls = /\sclass="([^"]+)"/.exec(attrs); el.cls = cls ? cls[1].split(/\s+/) : [];
        const val = /\svalue="([^"]*)"/.exec(attrs); if (val) el.value = val[1];
        el.checked = /\schecked/.test(attrs);
        this.kids.push(el);
      }
      if (document.activeElement && document.activeElement !== document.body && !this.kids.includes(document.activeElement)) {
        // element replaced by re-render loses focus (as in a real browser)
        if (this === root) document.activeElement = document.body;
      }
    }
    get innerHTML() { return this._html; }
    contains(el) { return this.kids.includes(el); }
    querySelectorAll(sel) {
      if (sel[0] === "#") return this.kids.filter((k) => k.id === sel.slice(1));
      if (sel[0] === ".") return this.kids.filter((k) => (k.cls || []).includes(sel.slice(1)));
      return [];
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    focus() { document.activeElement = this; }
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  }

  const root = new El("div");
  const body = new El("body");
  const document = {
    body,
    activeElement: body,
    visibilityState: "visible",
    getElementById(id) { return id === "scrumban-root" ? root : root.querySelector("#" + id); },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
  };

  const win = {
    scrollX: 0, scrollY: 0,
    scrollTo(x, y) { this.scrollX = x; this.scrollY = y; },
  };

  const ctx = {
    document,
    window: win,
    location: { search: opts.search || "" },
    URLSearchParams,
    console,
    Date: class extends Date { static now() { return now; } },
    setTimeout(fn, ms) { const id = ++tid; timers.push({ id, fn, at: now + (ms || 0) }); return id; },
    clearTimeout(id) { timers = timers.filter((t) => t.id !== id); },
    fetch(url, init) {
      calls.push({ url, method: (init && init.method) || "GET" });
      return fetchImpl(url, init, calls.length);
    },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(SRC, ctx);

  async function flush() { for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r)); }
  async function advance(ms) {
    const target = now + ms;
    for (;;) {
      timers.sort((a, b) => a.at - b.at);
      const t = timers[0];
      if (!t || t.at > target) break;
      timers.shift(); now = t.at; t.fn(); await flush();
    }
    now = target; await flush();
  }
  async function fireVisibility(state) {
    document.visibilityState = state;
    for (const fn of listeners.visibilitychange || []) fn();
    await flush();
  }
  return {
    ctx, win, document, root, calls, advance, flush, fireVisibility,
    listeners,
    setFetch(f) { fetchImpl = f; },
    now: () => now,
    timerCount: () => timers.length,
    auto: () => win.__scrumbanAutoRefresh,
  };
}

function okResponse(tag) { return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(payload(tag)) }); }

const results = [];
function check(name, cond, detail) { results.push({ name, ok: !!cond, detail: detail || "" }); }

(async () => {
  // 1. constants + wiring
  {
    const env = makeEnv({ fetchImpl: () => okResponse("a") });
    env.win.loadScrumbanBoard(false); await env.flush();
    const a = env.auto();
    check("interval is 60000ms", a && a.intervalMs === 60000);
    check("debounce is 15000ms", a && a.debounceMs === 15000);
    check("visibilitychange listener registered", (env.listeners.visibilitychange || []).length === 1);
    check("initial load is GET /api/scrumban", env.calls.length === 1 && env.calls[0].url === "/api/scrumban" && env.calls[0].method === "GET", JSON.stringify(env.calls));
    check("timer scheduled after load", env.timerCount() === 1);
  }

  // 2. silent poll every 60s, no loading flash, freshness updated, state preserved
  {
    let n = 0;
    const env = makeEnv({ fetchImpl: () => okResponse("v" + (++n)) });
    env.win.loadScrumbanBoard(false); await env.flush();
    // user sets filters + scroll + focus
    const repo = env.root.querySelector("#sb-filter-repo");
    env.root.querySelector("#sb-filter-search").oninput({ target: { value: "card", selectionStart: 2 } });
    env.root.querySelector("#sb-toggle-done").onchange({ target: { checked: false } });
    const matrix = env.root.querySelector(".sb-matrix-scroll");
    matrix.scrollLeft = 120; matrix.scrollTop = 45;
    env.win.scrollX = 0; env.win.scrollY = 300;
    const search = env.root.querySelector("#sb-filter-search");
    search.focus(); search.selectionStart = 2; search.selectionEnd = 2;
    const before = env.root.innerHTML;
    check("filter applied before poll", before.includes('value="card"') && before.includes("sb-hide-done"));

    let sawLoading = false;
    const origSet = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(env.root), "innerHTML").set;
    // detect loading flash by watching innerHTML writes
    const writes = [];
    Object.defineProperty(env.root, "innerHTML", {
      get() { return this._html; },
      set(v) { writes.push(String(v)); origSet.call(this, v); },
    });
    const freshBefore = env.root.querySelector("#sb-freshness") ? before : "";
    await env.advance(59999);
    check("no poll before 60s", env.calls.length === 1, String(env.calls.length));
    await env.advance(1);
    check("poll at 60s uses GET /api/scrumban", env.calls.length === 2 && env.calls[1].method === "GET" && env.calls[1].url === "/api/scrumban", JSON.stringify(env.calls));
    sawLoading = writes.some((w) => w.includes("Loading 2D Scrumban"));
    check("silent poll causes no loading flash", !sawLoading && writes.length === 1, JSON.stringify(writes.map((w) => w.slice(0, 40))));
    const after = env.root.innerHTML;
    check("silent poll re-renders new data", after.includes("Card v2"));
    check("filters preserved after silent poll", after.includes('value="card"') && after.includes("sb-hide-done"));
    const m2 = env.root.querySelector(".sb-matrix-scroll");
    check("matrix scroll preserved", m2.scrollLeft === 120 && m2.scrollTop === 45, m2.scrollLeft + "," + m2.scrollTop);
    check("window scroll preserved", env.win.scrollY === 300, String(env.win.scrollY));
    const s2 = env.root.querySelector("#sb-filter-search");
    check("search focus + caret preserved", env.document.activeElement === s2 && s2.selectionStart === 2);
    check("freshness element present", after.includes('id="sb-freshness"'));
    check("freshness shows Updated timestamp", /Updated \d/.test(after), after.slice(after.indexOf("sb-freshness"), after.indexOf("sb-freshness") + 160));
    check("refresh button not disabled during silent poll", !after.includes("Refreshing…"));
    await env.advance(60000);
    check("polls again after another 60s", env.calls.length === 3);
  }

  // 3. hidden tab: no polling; returning triggers debounced quiet refresh
  {
    let n = 0;
    const env = makeEnv({ fetchImpl: () => okResponse("h" + (++n)) });
    env.win.loadScrumbanBoard(false); await env.flush();
    await env.fireVisibility("hidden");
    check("hidden clears timer", env.timerCount() === 0);
    await env.advance(180000);
    check("no polls while hidden", env.calls.length === 1, String(env.calls.length));
    await env.fireVisibility("visible");
    check("return after >15s triggers quiet GET refresh", env.calls.length === 2 && env.calls[1].method === "GET", JSON.stringify(env.calls));
    check("timer restarted on return", env.timerCount() === 1);
    await env.fireVisibility("hidden");
    await env.advance(5000);
    await env.fireVisibility("visible");
    check("return within debounce window does not double-fire", env.calls.length === 2, String(env.calls.length));
    await env.advance(60000);
    check("polling resumes 60s after return", env.calls.length === 3, String(env.calls.length));
  }

  // 4. in-flight guard: slow fetch is not overlapped
  {
    let release;
    let n = 0;
    const env = makeEnv({ fetchImpl: (url, init, i) => {
      n++;
      if (i === 2) return new Promise((res) => { release = () => res({ ok: true, status: 200, json: () => Promise.resolve(payload("slow")) }); });
      return okResponse("n" + n);
    } });
    env.win.loadScrumbanBoard(false); await env.flush();
    await env.advance(60000); // starts slow poll
    check("slow poll started", env.calls.length === 2);
    await env.advance(60000); // next tick while slow poll in flight
    check("no overlapping fetch while in flight", env.calls.length === 2, String(env.calls.length));
    await env.fireVisibility("hidden"); await env.fireVisibility("visible");
    check("visibility refresh skipped while in flight", env.calls.length === 2);
    release(); await env.flush();
    check("slow poll rendered", env.root.innerHTML.includes("Card slow"));
  }

  // 5. transient failure keeps board
  {
    let n = 0;
    const env = makeEnv({ fetchImpl: (url, init, i) => {
      if (i === 2) return Promise.reject(new Error("network down"));
      if (i === 3) return Promise.resolve({ ok: false, status: 503, json: () => Promise.resolve({ ok: false, error: "HTTP 503" }) });
      return okResponse("ok" + (++n));
    } });
    env.win.loadScrumbanBoard(false); await env.flush();
    await env.advance(60000);
    let html = env.root.innerHTML;
    check("network failure keeps board", html.includes("Card ok1") && !html.includes("Unable to load"), html.slice(0, 120));
    check("network failure marks auto-refresh failed", html.includes("auto-refresh failed"));
    await env.advance(60000);
    html = env.root.innerHTML;
    check("5xx failure keeps board", html.includes("Card ok1") && !html.includes("Unable to load"));
    await env.advance(60000);
    html = env.root.innerHTML;
    check("recovery clears failure marker", html.includes("Card ok") && !html.includes("auto-refresh failed"));
  }

  // 6. manual refresh button still POSTs /api/scrumban/refresh and resets timer/debounce
  {
    let n = 0;
    const env = makeEnv({ fetchImpl: () => okResponse("m" + (++n)) });
    env.win.loadScrumbanBoard(false); await env.flush();
    await env.advance(50000);
    const btn = env.root.querySelector("#sb-btn-refresh");
    check("manual refresh button exists", !!btn && typeof btn.onclick === "function");
    btn.onclick(); await env.flush();
    check("manual refresh POSTs /api/scrumban/refresh", env.calls.length === 2 && env.calls[1].url === "/api/scrumban/refresh" && env.calls[1].method === "POST", JSON.stringify(env.calls));
    await env.fireVisibility("hidden"); await env.fireVisibility("visible");
    check("visibility right after manual refresh is debounced", env.calls.length === 2, String(env.calls.length));
    await env.advance(50000);
    check("manual refresh reset the 60s timer (no poll at old tick)", env.calls.length === 2, String(env.calls.length));
    await env.advance(10000);
    check("poll 60s after manual refresh", env.calls.length === 3 && env.calls[2].method === "GET", JSON.stringify(env.calls));
  }

  // 7. fixture mode never auto-refreshes
  {
    const env = makeEnv({ search: "?fixture=1", fetchImpl: () => okResponse("f") });
    env.win.loadScrumbanBoard(false); await env.flush();
    check("fixture initial load", env.calls.length === 1 && env.calls[0].url.includes("fixture=1"), JSON.stringify(env.calls));
    check("fixture mode schedules no timer", env.timerCount() === 0);
    await env.advance(300000);
    await env.fireVisibility("hidden"); await env.fireVisibility("visible");
    await env.advance(300000);
    check("fixture mode never polls", env.calls.length === 1, String(env.calls.length));
  }

  const failed = results.filter((r) => !r.ok);
  for (const r of results) console.log((r.ok ? "PASS " : "FAIL ") + r.name + (r.ok ? "" : " :: " + r.detail));
  console.log("TOTAL " + results.length + " FAILED " + failed.length);
  process.exit(failed.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
