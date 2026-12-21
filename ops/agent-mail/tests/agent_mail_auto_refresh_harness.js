// Minimal DOM + fake timer harness for the injected Agent Mail auto-refresh script.
"use strict";
const fs = require("fs");
const vm = require("vm");

const SRC = fs.readFileSync(process.argv[2], "utf8");

function decodeEntities(s) {
  return String(s)
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&");
}

class TextNode {
  constructor(text) {
    this.nodeType = 3;
    this.nodeValue = text;
    this.textContent = text;
    this.parentNode = null;
  }
}

class CommentNode {
  constructor(text) {
    this.nodeType = 8;
    this.nodeValue = text;
    this.textContent = text;
    this.parentNode = null;
  }
}

class El {
  constructor(tag, owner) {
    this.nodeType = 1;
    this.tagName = String(tag).toUpperCase();
    this.ownerDocument = owner || null;
    this.attrs = {};
    this.childNodes = [];
    this.parentNode = null;
    this.scrollTop = 0;
    this.scrollLeft = 0;
    this.hidden = false;
    this.isContentEditable = false;
    this._open = false;
  }
  get id() { return this.attrs.id || ""; }
  set id(v) { this.attrs.id = String(v); }
  get innerHTML() { return serialize(this.childNodes); }
  set innerHTML(html) {
    this.childNodes = parseFragment(String(html), this.ownerDocument, this);
  }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get open() { return this._open || this.attrs.open != null; }
  set open(v) { this._open = !!v; if (v) this.attrs.open = ""; else delete this.attrs.open; }
  getAttribute(name) {
    const v = this.attrs[String(name).toLowerCase()];
    return v == null ? null : v;
  }
  setAttribute(name, value) {
    this.attrs[String(name).toLowerCase()] = String(value);
  }
  appendChild(node) {
    if (node.parentNode) node.parentNode.removeChild(node);
    node.parentNode = this;
    this.childNodes.push(node);
    return node;
  }
  insertBefore(node, ref) {
    if (node.parentNode) node.parentNode.removeChild(node);
    node.parentNode = this;
    const i = this.childNodes.indexOf(ref);
    if (i < 0) this.childNodes.push(node);
    else this.childNodes.splice(i, 0, node);
    return node;
  }
  removeChild(node) {
    this.childNodes = this.childNodes.filter((c) => c !== node);
    node.parentNode = null;
    return node;
  }
  contains(el) {
    if (el === this) return true;
    return this.childNodes.some((c) => c.contains && c.contains(el));
  }
  closest(sel) {
    let n = this;
    while (n && n.nodeType === 1) {
      if (matches(n, sel)) return n;
      n = n.parentNode;
    }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    walk(this, (n) => { if (n !== this && matches(n, sel)) out.push(n); });
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  getClientRects() { return this.hidden ? [] : [{ width: 1, height: 1 }]; }
  focus() {
    if (this.ownerDocument) this.ownerDocument.activeElement = this;
  }
}

function walk(node, fn) {
  if (!node) return;
  if (node.nodeType === 1) fn(node);
  for (const c of node.childNodes || []) walk(c, fn);
}

function matches(el, sel) {
  if (!el || el.nodeType !== 1) return false;
  if (sel === "*") return true;
  const parts = sel.split(",").map((s) => s.trim()).filter(Boolean);
  if (parts.length > 1) return parts.some((p) => matches(el, p));
  if (sel[0] === "#") return el.id === sel.slice(1);
  const attrOpen = /^dialog\[open\]$/i.exec(sel);
  if (attrOpen) return el.tagName === "DIALOG" && el.open;
  const attrEq = /^\[([^=\]]+)="([^"]*)"\]$/.exec(sel);
  if (attrEq) return el.getAttribute(attrEq[1]) === attrEq[2];
  const attrPresent = /^\[([^\]=]+)\]$/.exec(sel);
  if (attrPresent) return el.getAttribute(attrPresent[1]) != null;
  return el.tagName === sel.toUpperCase();
}

function serialize(nodes) {
  return (nodes || []).map((n) => {
    if (n.nodeType === 3) return n.nodeValue;
    if (n.nodeType === 8) return "<!--" + n.nodeValue + "-->";
    const attrs = Object.keys(n.attrs).map((k) => {
      if (n.attrs[k] === "") return " " + k;
      return " " + k + '="' + n.attrs[k] + '"';
    }).join("");
    const tag = n.tagName.toLowerCase();
    if (tag === "input" || tag === "img" || tag === "br" || tag === "meta" || tag === "link") {
      return "<" + tag + attrs + ">";
    }
    return "<" + tag + attrs + ">" + serialize(n.childNodes) + "</" + tag + ">";
  }).join("");
}

function parseAttrs(raw) {
  const attrs = {};
  const re = /([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;
  let m;
  while ((m = re.exec(raw))) {
    attrs[m[1].toLowerCase()] = m[2] != null ? m[2] : m[3] != null ? m[3] : m[4] != null ? m[4] : "";
  }
  return attrs;
}

function parseFragment(html, owner, parent) {
  const nodes = [];
  const re = /<!--([\s\S]*?)-->|<([a-zA-Z][\w:-]*)([^>]*)\/>|<([a-zA-Z][\w:-]*)([^>]*)>|<\/([a-zA-Z][\w:-]*)>|([^<]+)/g;
  const stack = [{ childNodes: nodes, ownerDocument: owner }];
  let m;
  while ((m = re.exec(html))) {
    const cur = stack[stack.length - 1];
    if (m[1] != null) {
      const c = new CommentNode(m[1]);
      c.parentNode = cur === stack[0] ? parent || null : cur;
      cur.childNodes.push(c);
    } else if (m[2]) {
      const el = new El(m[2], owner);
      Object.assign(el.attrs, parseAttrs(m[3] || ""));
      if (el.attrs.contenteditable != null && el.attrs.contenteditable !== "false") el.isContentEditable = true;
      el.parentNode = cur === stack[0] ? parent || null : cur;
      cur.childNodes.push(el);
    } else if (m[4]) {
      const tag = m[4].toLowerCase();
      const el = new El(m[4], owner);
      Object.assign(el.attrs, parseAttrs(m[5] || ""));
      if (el.attrs.contenteditable != null && el.attrs.contenteditable !== "false") el.isContentEditable = true;
      if (el.attrs.open != null) el._open = true;
      el.parentNode = cur === stack[0] ? parent || null : cur;
      cur.childNodes.push(el);
      const voidTags = { input: 1, img: 1, br: 1, meta: 1, link: 1, hr: 1 };
      if (!voidTags[tag]) stack.push(el);
      if (tag === "script" || tag === "style") {
        const close = "</" + tag + ">";
        const idx = html.toLowerCase().indexOf(close, re.lastIndex);
        if (idx >= 0) {
          const text = html.slice(re.lastIndex, idx);
          if (text) el.appendChild(new TextNode(text));
          re.lastIndex = idx + close.length;
          stack.pop();
        }
      }
    } else if (m[6]) {
      if (stack.length > 1) stack.pop();
    } else if (m[7]) {
      const t = new TextNode(decodeEntities(m[7]));
      t.parentNode = cur === stack[0] ? parent || null : cur;
      cur.childNodes.push(t);
    }
  }
  return nodes;
}

function parseDocument(html) {
  const doc = makeDocumentShell();
  const htmlEl = new El("html", doc);
  const head = new El("head", doc);
  const body = new El("body", doc);
  htmlEl.appendChild(head);
  htmlEl.appendChild(body);
  doc.documentElement = htmlEl;
  doc.head = head;
  doc.body = body;
  doc.childNodes = [htmlEl];

  const lower = html.toLowerCase();
  const bodyOpen = lower.search(/<body\b[^>]*>/);
  const bodyClose = lower.lastIndexOf("</body>");
  let bodyHtml = html;
  if (bodyOpen >= 0) {
    const start = html.indexOf(">", bodyOpen) + 1;
    bodyHtml = html.slice(start, bodyClose >= 0 ? bodyClose : html.length);
  }
  body.innerHTML = bodyHtml;
  const main = body.querySelector("main");
  doc.querySelector = function (sel) {
    if (matches(htmlEl, sel)) return htmlEl;
    if (matches(head, sel)) return head;
    if (matches(body, sel)) return body;
    return htmlEl.querySelector(sel);
  };
  doc.querySelectorAll = function (sel) {
    const out = [];
    walk(htmlEl, (n) => { if (matches(n, sel)) out.push(n); });
    return out;
  };
  doc.getElementById = function (id) {
    let found = null;
    walk(htmlEl, (n) => { if (!found && n.id === id) found = n; });
    return found;
  };
  doc._main = main;
  return doc;
}

function makeDocumentShell() {
  return {
    hidden: false,
    visibilityState: "visible",
    activeElement: null,
    addEventListener() {},
    importNode(node, deep) { return cloneNode(node, deep); },
  };
}

function cloneNode(node, deep) {
  if (node.nodeType === 3) return new TextNode(node.nodeValue);
  if (node.nodeType === 8) return new CommentNode(node.nodeValue);
  const el = new El(node.tagName, node.ownerDocument);
  el.attrs = Object.assign({}, node.attrs);
  el.hidden = node.hidden;
  el.isContentEditable = node.isContentEditable;
  el._open = node._open;
  el.scrollTop = node.scrollTop;
  el.scrollLeft = node.scrollLeft;
  if (deep) {
    for (const c of node.childNodes) el.appendChild(cloneNode(c, true));
  }
  return el;
}

function htmlResponse(html, status) {
  return Promise.resolve({
    ok: (status || 200) >= 200 && (status || 200) < 300,
    status: status || 200,
    headers: { get(name) { return String(name).toLowerCase() === "content-type" ? "text/html; charset=utf-8" : null; } },
    text: () => Promise.resolve(html),
  });
}

function makeEnv(opts) {
  opts = opts || {};
  let now = 1_000_000;
  let tid = 0;
  let timers = [];
  const listeners = { visibilitychange: [], focus: [] };
  const calls = [];
  let fetchImpl = opts.fetchImpl;
  const selection = { isCollapsed: true, text: "" };

  const document = parseDocument(opts.html || defaultHtml("Inbox"));
  document.activeElement = document.body;
  document.hidden = false;
  document.visibilityState = "visible";
  document.addEventListener = function (type, fn) {
    (listeners[type] = listeners[type] || []).push(fn);
  };
  document.importNode = function (node, deep) {
    const copy = cloneNode(node, deep !== false);
    reown(copy, document);
    return copy;
  };

  const win = {
    scrollX: 0,
    scrollY: 0,
    location: { href: opts.href || "https://mail.example/mail" },
    scrollTo(x, y) { this.scrollX = x; this.scrollY = y; },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    getSelection() {
      return {
        isCollapsed: selection.isCollapsed,
        toString() { return selection.text; },
      };
    },
  };

  const ctx = {
    document,
    window: win,
    location: win.location,
    console,
    DOMParser: class {
      parseFromString(html) { return parseDocument(String(html)); }
    },
    Date: class extends Date { static now() { return now; } },
    setInterval(fn, ms) { const id = ++tid; timers.push({ id, fn, at: now + (ms || 0), every: ms || 0 }); return id; },
    clearInterval(id) { timers = timers.filter((t) => t.id !== id); },
    setTimeout(fn, ms) { const id = ++tid; timers.push({ id, fn, at: now + (ms || 0), every: 0 }); return id; },
    clearTimeout(id) { timers = timers.filter((t) => t.id !== id); },
    fetch(url, init) {
      calls.push({ url, init: init || {} });
      return fetchImpl(url, init, calls.length);
    },
  };
  ctx.globalThis = ctx;
  ctx.window = win;
  win.document = document;
  vm.createContext(ctx);
  vm.runInContext(SRC, ctx);

  async function flush() { for (let i = 0; i < 30; i++) await new Promise((r) => setImmediate(r)); }
  async function advance(ms) {
    const target = now + ms;
    for (;;) {
      timers.sort((a, b) => a.at - b.at);
      const t = timers[0];
      if (!t || t.at > target) break;
      now = t.at;
      t.fn();
      if (t.every) t.at = now + t.every;
      else timers.shift();
      await flush();
    }
    now = target;
    await flush();
  }
  async function fire(type, extra) {
    if (type === "visibilitychange") {
      document.visibilityState = extra;
      document.hidden = extra === "hidden";
    }
    for (const fn of listeners[type] || []) fn();
    await flush();
  }
  return {
    ctx, win, document, calls, advance, flush, fire, listeners, selection,
    setFetch(f) { fetchImpl = f; },
    now: () => now,
    timerCount: () => timers.length,
    auto: () => win.__agentMailAutoRefresh,
    mainHtml: () => {
      const m = document.querySelector("main");
      return m ? m.innerHTML : document.body.innerHTML;
    },
  };
}

function reown(node, doc) {
  if (!node) return;
  node.ownerDocument = doc;
  for (const c of node.childNodes || []) reown(c, doc);
}

function defaultHtml(label) {
  return (
    "<!doctype html><html><head><title>Mail</title></head><body>" +
    "<main id=\"inbox\"><h1>" + label + "</h1><div id=\"list\">msg-1</div></main>" +
    "<script id=\"agent-mail-autorefresh\">/* keep */</script>" +
    "</body></html>"
  );
}

const results = [];
function check(name, cond, detail) { results.push({ name, ok: !!cond, detail: detail || "" }); }

(async () => {
  // 1. constants + wiring
  {
    const env = makeEnv({ fetchImpl: () => htmlResponse(defaultHtml("Inbox")) });
    const a = env.auto();
    check("interval is 60000ms", a && a.intervalMs === 60000);
    check("debounce is 8000ms", a && a.debounceMs === 8000);
    check("visibilitychange listener registered", (env.listeners.visibilitychange || []).length === 1);
    check("focus listener registered", (env.listeners.focus || []).length === 1);
    check("interval timer scheduled", env.timerCount() === 1);
    check("no fetch on boot", env.calls.length === 0);
  }

  // 2. silent poll every 60s, fetch options, in-place main swap, scroll preserved
  {
    let n = 0;
    const env = makeEnv({
      fetchImpl: () => htmlResponse(defaultHtml("Inbox v" + (++n + 1))),
    });
    env.win.scrollX = 4;
    env.win.scrollY = 220;
    const list = env.document.querySelector("#list");
    list.scrollTop = 40;
    await env.advance(59999);
    check("no poll before 60s", env.calls.length === 0, String(env.calls.length));
    await env.advance(1);
    check("poll at 60s fetches location.href", env.calls.length === 1 && env.calls[0].url === env.win.location.href, JSON.stringify(env.calls));
    const init = env.calls[0].init || {};
    check("fetch uses cache no-store", init.cache === "no-store", JSON.stringify(init));
    check("fetch uses same-origin credentials", init.credentials === "same-origin", JSON.stringify(init));
    check("main swapped to new markup", env.mainHtml().includes("Inbox v2"), env.mainHtml());
    check("window scroll preserved", env.win.scrollY === 220 && env.win.scrollX === 4, env.win.scrollX + "," + env.win.scrollY);
    const list2 = env.document.querySelector("#list");
    check("inner scroll preserved by id", list2 && list2.scrollTop === 40, list2 ? String(list2.scrollTop) : "missing");
    check("auto-refresh script still present after swap", !!env.document.getElementById("agent-mail-autorefresh"));
    await env.advance(60000);
    check("polls again after another 60s", env.calls.length === 2);
  }

  // 3. unchanged markup is not swapped
  {
    const env = makeEnv({ fetchImpl: () => htmlResponse(defaultHtml("Inbox")) });
    const before = env.mainHtml();
    let writes = 0;
    const main = env.document.querySelector("main");
    const desc = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(main), "innerHTML");
    Object.defineProperty(main, "innerHTML", {
      get() { return desc.get.call(this); },
      set(v) { writes += 1; desc.set.call(this, v); },
    });
    await env.advance(60000);
    check("unchanged markup skips swap", writes === 0 && env.mainHtml() === before, "writes=" + writes);
  }

  // 4. hidden tab skips ticks; return after debounce refreshes; short return does not
  {
    let n = 0;
    const env = makeEnv({ fetchImpl: () => htmlResponse(defaultHtml("H" + (++n))) });
    await env.fire("visibilitychange", "hidden");
    await env.advance(180000);
    check("no polls while hidden", env.calls.length === 0, String(env.calls.length));
    await env.fire("visibilitychange", "visible");
    check("return after >8s triggers refresh", env.calls.length === 1, String(env.calls.length));
    await env.fire("visibilitychange", "hidden");
    await env.advance(3000);
    await env.fire("visibilitychange", "visible");
    check("return within debounce window does not double-fire", env.calls.length === 1, String(env.calls.length));
    await env.advance(9000);
    await env.fire("focus");
    check("focus after debounce triggers refresh", env.calls.length === 2, String(env.calls.length));
  }

  // 5. skip when input/textarea/select/contenteditable focused, dialog open, or text selected
  {
    const env = makeEnv({
      html: (
        "<!doctype html><html><body>" +
        "<main><h1>Inbox</h1></main>" +
        "<input id=\"q\"><textarea id=\"t\"></textarea><select id=\"s\"><option>a</option></select>" +
        "<div id=\"ed\" contenteditable=\"true\">note</div>" +
        "<dialog id=\"dlg\"><p>modal</p></dialog>" +
        "<script id=\"agent-mail-autorefresh\"></script>" +
        "</body></html>"
      ),
      fetchImpl: () => htmlResponse(defaultHtml("Changed")),
    });
    env.document.querySelector("#q").focus();
    await env.advance(60000);
    check("skip when input focused", env.calls.length === 0, String(env.calls.length));
    env.document.activeElement = env.document.body;
    env.document.querySelector("#t").focus();
    await env.advance(60000);
    check("skip when textarea focused", env.calls.length === 0);
    env.document.activeElement = env.document.body;
    env.document.querySelector("#s").focus();
    await env.advance(60000);
    check("skip when select focused", env.calls.length === 0);
    env.document.activeElement = env.document.body;
    env.document.querySelector("#ed").focus();
    await env.advance(60000);
    check("skip when contenteditable focused", env.calls.length === 0);
    env.document.activeElement = env.document.body;
    env.document.querySelector("#dlg").open = true;
    await env.advance(60000);
    check("skip when dialog open", env.calls.length === 0);
    env.document.querySelector("#dlg").open = false;
    env.selection.isCollapsed = false;
    env.selection.text = "selected mail";
    await env.advance(60000);
    check("skip when text selected", env.calls.length === 0);
    env.selection.isCollapsed = true;
    env.selection.text = "";
    await env.advance(60000);
    check("refresh resumes once user is idle", env.calls.length === 1, String(env.calls.length));
  }

  // 6. transient network / HTTP errors are swallowed; board stays put
  {
    let n = 0;
    const env = makeEnv({
      fetchImpl: (url, init, i) => {
        if (i === 1) return Promise.reject(new Error("network down"));
        if (i === 2) return htmlResponse("nope", 503);
        return htmlResponse(defaultHtml("Recovered"));
      },
    });
    const before = env.mainHtml();
    await env.advance(60000);
    check("network failure keeps current markup", env.mainHtml() === before, env.mainHtml());
    check("network failure does not inject an error banner", !/error|failed|unable/i.test(env.document.body.innerHTML));
    await env.advance(60000);
    check("5xx keeps current markup", env.mainHtml() === before);
    await env.advance(60000);
    check("recovery swaps new markup", env.mainHtml().includes("Recovered"), env.mainHtml());
  }

  // 7. body fallback when no <main>
  {
    const env = makeEnv({
      html: "<!doctype html><html><body><h1>No main</h1><p>old</p><script id=\"agent-mail-autorefresh\"></script></body></html>",
      fetchImpl: () => htmlResponse("<!doctype html><html><body><h1>No main</h1><p>new</p><script id=\"agent-mail-autorefresh\"></script></body></html>"),
    });
    env.win.scrollY = 90;
    await env.advance(60000);
    check("body fallback swaps inner content", env.document.body.innerHTML.includes("<p>new</p>"), env.document.body.innerHTML);
    check("body fallback keeps auto-refresh script", !!env.document.getElementById("agent-mail-autorefresh"));
    check("body fallback preserves scroll", env.win.scrollY === 90, String(env.win.scrollY));
  }

  // 8. in-flight guard
  {
    let release;
    const env = makeEnv({
      fetchImpl: (url, init, i) => {
        if (i === 1) return new Promise((res) => { release = () => res(htmlResponse(defaultHtml("Slow"))); });
        return htmlResponse(defaultHtml("Later"));
      },
    });
    await env.advance(60000);
    check("slow poll started", env.calls.length === 1);
    await env.advance(60000);
    check("no overlapping fetch while in flight", env.calls.length === 1, String(env.calls.length));
    release();
    await env.flush();
    check("slow poll applied", env.mainHtml().includes("Slow"), env.mainHtml());
  }

  const failed = results.filter((r) => !r.ok);
  for (const r of results) console.log((r.ok ? "PASS " : "FAIL ") + r.name + (r.ok ? "" : " :: " + r.detail));
  console.log("TOTAL " + results.length + " FAILED " + failed.length);
  process.exit(failed.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
