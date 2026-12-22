"""Regression: FCC glance stale-feed list — no duplicate X Money Plaid bullet,
and the list lives outside the sticky header so it scrolls with the page."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

FCC = Path(__file__).resolve().parents[1]
INDEX_HTML = (FCC / "index.html").read_text(encoding="utf-8")

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class _Ancestry(HTMLParser):
    """Record, for ids of interest, the class list of every ancestor element."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, set[str]]] = []
        self.found: dict[str, list[set[str]]] = {}
        self.order: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = set((a.get("class") or "").split())
        el_id = a.get("id")
        if el_id:
            self.found[el_id] = [c for _, c in self.stack]
            self.order.append(el_id)
        if tag not in VOID:
            self.stack.append((tag, classes))

    def handle_startendtag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.found[a["id"]] = [c for _, c in self.stack]
            self.order.append(a["id"])

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return


def _extract_fn(src: str, name: str) -> str:
    start = src.index("function " + name + "(")
    depth = 0
    i = src.index("{", start)
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start : j + 1]
    raise AssertionError("unbalanced " + name)


class TestStaleListOutsideStickyHeader(unittest.TestCase):
    def setUp(self):
        self.p = _Ancestry()
        self.p.feed(INDEX_HTML)

    def test_static_stale_list_is_not_inside_sticky_top(self):
        self.assertIn("glance-stale-details", self.p.found)
        ancestors = self.p.found["glance-stale-details"]
        self.assertFalse(any("sticky-top" in c for c in ancestors), ancestors)
        host_anc = self.p.found["glance-stale-host"]
        self.assertFalse(any("sticky-top" in c for c in host_anc), host_anc)

    def test_feeds_line_stays_in_header_and_list_follows_header(self):
        self.assertTrue(any("sticky-top" in c for c in self.p.found["feeds-line"]))
        order = self.p.order
        self.assertLess(order.index("feeds-line"), order.index("glance-stale-details"))
        self.assertLess(order.index("glance-stale-details"), order.index("mobile-tabbar"))

    def test_js_never_inserts_list_next_to_feeds_line(self):
        fn = _extract_fn(INDEX_HTML, "renderGlanceStaleDetails")
        self.assertNotIn("line.nextSibling", fn)
        self.assertNotIn('getElementById("feeds-line")', fn)
        self.assertIn('getElementById("glance-stale-host")', fn)

    def test_host_is_not_sticky_or_fixed(self):
        css_start = INDEX_HTML.index(".glance-stale-host {")
        block = INDEX_HTML[css_start : INDEX_HTML.index("}", css_start)]
        self.assertNotIn("sticky", block)
        self.assertNotIn("fixed", block)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestStaleDetailsJsDedupe(unittest.TestCase):
    def _run(self, dq: dict) -> list:
        js = "\n".join(
            _extract_fn(INDEX_HTML, n) for n in ("dedupeStaleDetails", "staleDetailsOf")
        )
        js += "\nconsole.log(JSON.stringify(staleDetailsOf(" + json.dumps(dq) + ")));"
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_duplicate_x_money_plaid_bullets_collapse_to_one(self):
        reason = "Plaid X Money pockets were not fetched on the last offline treasury run"
        action = "Waiting on Plaid sync (treasury producer run with a live Plaid read)"
        dq = {
            "stale_details": [
                {"id": "x_money", "label": "X Money (Plaid pockets)", "via": "plaid",
                 "last_synced_label": "last synced 30m ago", "reason": reason, "action": action, "stale": True},
                {"id": "plaid_x_money", "label": "X Money (4 Plaid pockets)",
                 "last_synced_label": "last synced 30m ago", "reason": reason, "action": action, "stale": True},
                {"id": "expenses", "label": "Expense Sheet", "reason": "older than 12h", "stale": True},
            ]
        }
        got = self._run(dq)
        self.assertEqual([d["id"] for d in got], ["x_money", "expenses"])

    def test_feed_health_fallback_also_dedupes(self):
        dq = {
            "feed_health": [
                {"id": "x_money", "stale": True,
                 "detail": {"id": "x_money", "label": "X Money (Plaid pockets)", "via": "plaid", "stale": True}},
                {"id": "plaid_x_money", "stale": True,
                 "detail": {"id": "plaid_x_money", "label": "X Money (4 Plaid pockets)", "stale": True}},
            ]
        }
        self.assertEqual([d["id"] for d in self._run(dq)], ["x_money"])

    def test_ynab_x_money_keeps_separate_plaid_row(self):
        dq = {
            "stale_details": [
                {"id": "x_money", "label": "X Money (YNAB)", "via": "ynab", "stale": True},
                {"id": "plaid_x_money", "label": "X Money (4 Plaid pockets)", "stale": True},
            ]
        }
        self.assertEqual([d["id"] for d in self._run(dq)], ["x_money", "plaid_x_money"])

    def test_repeated_identical_ids_collapse(self):
        dq = {"stale_details": [{"id": "coinbase", "stale": True}, {"id": "coinbase", "stale": True}]}
        self.assertEqual(len(self._run(dq)), 1)


if __name__ == "__main__":
    unittest.main()
