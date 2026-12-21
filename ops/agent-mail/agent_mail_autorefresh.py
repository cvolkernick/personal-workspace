"""Silent live auto-refresh for the private Agent Mail web UI (``/mail``).

Used by ``agent_mail_ui_proxy.py``. Injects a dependency-free script into
``text/html`` responses for ``/mail`` pages (alongside the PWA tags from
``agent_mail_pwa.py``). The script:

* polls ``window.location.href`` every 60s (``cache: 'no-store'``,
  ``credentials: 'same-origin'``) while the tab is visible;
* refreshes on ``visibilitychange`` / ``focus`` when returning to the tab
  after at least ``VISIBILITY_DEBOUNCE_MS`` since the last refresh;
* swaps ``<main>`` (or ``<body>`` inner content) in place via ``DOMParser``,
  preserving scroll and skipping the swap when markup is unchanged;
* never interrupts the user (hidden tab, focused fields, open dialogs,
  active text selection);
* swallows transient network errors so the UI never flashes an error banner.
"""

from __future__ import annotations

import re

INJECT_MARKER = "<!-- agent-mail-autorefresh -->"
SCRIPT_ID = "agent-mail-autorefresh"

AUTO_REFRESH_INTERVAL_MS = 60_000
VISIBILITY_DEBOUNCE_MS = 8_000  # mid-point of the requested ~5–10s window

AUTO_REFRESH_JS = r"""/* Agent Mail silent auto-refresh. Injected by agent_mail_ui_proxy. */
(function () {
  'use strict';
  if (window.__agentMailAutoRefresh && window.__agentMailAutoRefresh.started) return;

  var INTERVAL_MS = 60000;
  var DEBOUNCE_MS = 8000;
  var SCRIPT_ID = 'agent-mail-autorefresh';
  var lastRefreshAt = Date.now();
  var inFlight = false;

  function isHidden() {
    return document.hidden === true || document.visibilityState === 'hidden';
  }

  function isFormFieldFocused() {
    var el = document.activeElement;
    if (!el || el === document.body || el === document.documentElement) return false;
    var tag = (el.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return true;
    if (el.isContentEditable) return true;
    var ce = el.getAttribute && el.getAttribute('contenteditable');
    if (ce != null && ce !== 'false') return true;
    if (el.closest) {
      var host = el.closest('[contenteditable]');
      if (host && host.getAttribute('contenteditable') !== 'false') return true;
    }
    return false;
  }

  function isVisibleNode(n) {
    if (!n || n.hidden) return false;
    if (n.getAttribute && n.getAttribute('aria-hidden') === 'true') return false;
    if (n.getClientRects && n.getClientRects().length === 0 && n !== document.body) {
      // Fall through: some environments omit layout; treat as visible unless hidden.
    }
    return true;
  }

  function isModalOpen() {
    if (document.querySelector('dialog[open]')) return true;
    var nodes = document.querySelectorAll('[aria-modal="true"], [role="dialog"], [role="alertdialog"]');
    for (var i = 0; i < nodes.length; i++) {
      if (isVisibleNode(nodes[i])) return true;
    }
    return false;
  }

  function hasTextSelection() {
    var sel = window.getSelection ? window.getSelection() : null;
    if (!sel || sel.isCollapsed) return false;
    var text = sel.toString ? sel.toString() : String(sel);
    return String(text).replace(/\s+/g, '').length > 0;
  }

  function shouldSkip() {
    return isHidden() || isFormFieldFocused() || isModalOpen() || hasTextSelection() || inFlight;
  }

  function stripInjected(html) {
    return String(html || '')
      .replace(/<script\b[^>]*\bid=["']agent-mail-autorefresh["'][^>]*>[\s\S]*?<\/script>/ig, '')
      .replace(/<!--\s*agent-mail-autorefresh\s*-->/ig, '')
      .replace(/<script>\s*if \('serviceWorker' in navigator\)[\s\S]*?<\/script>/ig, '');
  }

  function captureScroll(root) {
    var snap = { x: window.scrollX || 0, y: window.scrollY || 0, nodes: [] };
    if (!root || !root.querySelectorAll) return snap;
    var all = root.querySelectorAll('*');
    for (var i = 0; i < all.length; i++) {
      var el = all[i];
      if (el.scrollTop || el.scrollLeft) {
        snap.nodes.push({
          id: el.id || '',
          top: el.scrollTop || 0,
          left: el.scrollLeft || 0,
          index: i
        });
      }
    }
    return snap;
  }

  function restoreScroll(snap, root) {
    if (!snap) return;
    if (typeof window.scrollTo === 'function') window.scrollTo(snap.x, snap.y);
    if (!root || !snap.nodes || !root.querySelectorAll) return;
    var all = root.querySelectorAll('*');
    for (var i = 0; i < snap.nodes.length; i++) {
      var item = snap.nodes[i];
      var el = null;
      if (item.id) {
        try { el = root.querySelector('#' + item.id); } catch (e) { el = null; }
      }
      if (!el) el = all[item.index] || null;
      if (el) {
        el.scrollTop = item.top;
        el.scrollLeft = item.left;
      }
    }
  }

  function isAutoRefreshNode(node) {
    if (!node) return false;
    if (node.id === SCRIPT_ID) return true;
    if (node.nodeType === 8 && String(node.textContent || node.nodeValue || '').indexOf('agent-mail-autorefresh') !== -1) {
      return true;
    }
    return false;
  }

  function replaceBodyPreservingScript(nextBody) {
    var keep = document.getElementById(SCRIPT_ID);
    var kids = Array.prototype.slice.call(document.body.childNodes || []);
    for (var i = 0; i < kids.length; i++) {
      if (kids[i] !== keep && !isAutoRefreshNode(kids[i])) {
        document.body.removeChild(kids[i]);
      }
    }
    var incoming = Array.prototype.slice.call(nextBody.childNodes || []);
    for (var j = 0; j < incoming.length; j++) {
      var node = incoming[j];
      if (isAutoRefreshNode(node)) continue;
      var copy = document.importNode ? document.importNode(node, true) : node;
      if (keep && keep.parentNode === document.body) {
        document.body.insertBefore(copy, keep);
      } else {
        document.body.appendChild(copy);
      }
    }
    if (keep && keep.parentNode !== document.body) {
      document.body.appendChild(keep);
    }
  }

  function applyHtml(html) {
    if (typeof DOMParser === 'undefined') return false;
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var nextMain = doc.querySelector('main');
    var curMain = document.querySelector('main');
    var target;
    var nextTarget;
    if (nextMain && curMain) {
      target = curMain;
      nextTarget = nextMain;
    } else {
      target = document.body;
      nextTarget = doc.body;
    }
    if (!target || !nextTarget) return false;
    var curHtml = stripInjected(target.innerHTML);
    var nextHtml = stripInjected(nextTarget.innerHTML);
    if (curHtml === nextHtml) return false;
    var snap = captureScroll(target);
    if (target === document.body) {
      replaceBodyPreservingScript(nextTarget);
    } else {
      target.innerHTML = nextTarget.innerHTML;
    }
    restoreScroll(snap, target);
    return true;
  }

  function refresh() {
    if (shouldSkip()) return Promise.resolve(false);
    inFlight = true;
    lastRefreshAt = Date.now();
    return fetch(window.location.href, { cache: 'no-store', credentials: 'same-origin' })
      .then(function (res) {
        if (!res || !res.ok) return false;
        var ct = '';
        if (res.headers && typeof res.headers.get === 'function') {
          ct = res.headers.get('content-type') || '';
        }
        if (ct && ct.toLowerCase().indexOf('text/html') === -1) return false;
        return res.text().then(function (html) {
          // User may have started typing / opened a dialog while the fetch ran.
          if (isHidden() || isFormFieldFocused() || isModalOpen() || hasTextSelection()) return false;
          return applyHtml(html);
        });
      })
      .catch(function () { return false; })
      .then(function (changed) {
        inFlight = false;
        return changed;
      }, function () {
        inFlight = false;
        return false;
      });
  }

  function onInterval() {
    refresh();
  }

  function onResume() {
    if (isHidden()) return;
    if (Date.now() - lastRefreshAt < DEBOUNCE_MS) return;
    refresh();
  }

  setInterval(onInterval, INTERVAL_MS);
  if (typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', function () {
      if (!isHidden()) onResume();
    });
  }
  if (typeof window.addEventListener === 'function') {
    window.addEventListener('focus', onResume);
  }

  window.__agentMailAutoRefresh = {
    started: true,
    intervalMs: INTERVAL_MS,
    debounceMs: DEBOUNCE_MS,
    refresh: refresh,
    shouldSkip: shouldSkip,
    applyHtml: applyHtml,
    lastRefreshAt: function () { return lastRefreshAt; }
  };
})();
"""

AUTO_REFRESH_SNIPPET = (
    INJECT_MARKER + "\n"
    f'<script id="{SCRIPT_ID}">\n'
    + AUTO_REFRESH_JS
    + "</script>\n"
)

_BODY_CLOSE = re.compile(rb"</body\s*>", re.IGNORECASE)


def already_injected(html: bytes) -> bool:
    return INJECT_MARKER.encode("ascii") in html or f'id="{SCRIPT_ID}"'.encode("ascii") in html


def inject_autorefresh_html(html: bytes) -> bytes:
    """Inject the silent auto-refresh script into an HTML document. Idempotent."""
    if already_injected(html):
        return html
    snippet = AUTO_REFRESH_SNIPPET.encode("utf-8")
    closes = list(_BODY_CLOSE.finditer(html))
    if closes:
        i = closes[-1].start()
        return html[:i] + snippet + html[i:]
    return html + b"\n" + snippet
