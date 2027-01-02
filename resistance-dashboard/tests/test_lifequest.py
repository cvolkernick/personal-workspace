"""Life Quest pilot (#1580): scoring, locks, ledger, badges, MCP gig payload."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(REPO / "tools" / "cash-streams-mcp"))

from rt_dashboard.lifequest import (  # noqa: E402
    LAUNCH_DATE,
    LOCK_DRIVE,
    LOCK_INSTACART,
    LOCK_LABS,
    recompute,
    score_sources,
    score_weekly_gate,
    sleep_daily_hit,
    weighted_xp,
)
import gig_loader  # noqa: E402
from rt_dashboard.lifequest_store import load_badges, load_ledger  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "lifequest"
HTML = (ROOT / "static" / "lifequest.html").read_text(encoding="utf-8")
FITDASH_HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "lifequest.js").read_text(encoding="utf-8")
SERVER = (ROOT / "server.py").read_text(encoding="utf-8")
UTIL = (ROOT / "api" / "workout" / "_util.py").read_text(encoding="utf-8")
VERCEL = (ROOT / "vercel.json").read_text(encoding="utf-8")


def _copy_producer(dest: Path, *, instacart: bool = False) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in (
        "gig_daily_avg.json",
        "weekly_gig_actuals_2026-12-07.json",
        "weekly_gig_actuals_2026-12-21.json",
        "weekly_gig_actuals_2027-01-04.json",
    ):
        shutil.copy(FIX / name, dest / name)
    src = "gig_earnings_daily_instacart.csv" if instacart else "gig_earnings_daily.csv"
    shutil.copy(FIX / src, dest / "gig_earnings_daily.csv")
    return dest


def gig_payload_from_producer(root: Path) -> dict:
    """Build the Life Quest gig payload from producer files via the MCP loader."""
    old = os.environ.get("CASH_STREAMS_DATA_DIR")
    os.environ["CASH_STREAMS_DATA_DIR"] = str(root)
    try:
        daily = gig_loader.get_gig_daily("2026-12-07", "2027-01-10")
        avg = gig_loader.get_gig_average(28)
        weekly = []
        for week in ("2026-12-07", "2026-12-14", "2026-12-21", "2026-12-28", "2027-01-04"):
            row = gig_loader.get_gig_week(week)
            if row.get("total") is not None:
                weekly.append(row)
        rows = []
        for row in daily.get("rows") or []:
            item = dict(row)
            item["source_file"] = daily.get("source_file") or "gig_earnings_daily.csv"
            rows.append(item)
        empty = not rows and avg.get("avg") is None and not weekly
        return {
            "path": str(root),
            "present": not empty,
            "empty": empty,
            "avg": {
                "avg_28d": avg.get("avg"),
                "avg_7d": avg.get("avg_7d"),
                "as_of": avg.get("as_of"),
                "source_file": avg.get("source_file") or "gig_daily_avg.json",
            },
            "daily": rows,
            "weekly": weekly,
            "has_instacart_column": bool(daily.get("has_instacart_column")),
        }
    finally:
        if old is None:
            os.environ.pop("CASH_STREAMS_DATA_DIR", None)
        else:
            os.environ["CASH_STREAMS_DATA_DIR"] = old


def _health_sources():
    return {
        "sleep": [
            {"date": "2027-01-04", "sleep_hours": 7.65, "record_id": "sleep:2027-01-04"},
            {"date": "2027-01-05", "sleep_hours": 7.33, "record_id": "sleep:2027-01-05"},
            {"date": "2027-01-06", "sleep_hours": 4.73, "record_id": "sleep:2027-01-06"},
            {"date": "2027-01-07", "sleep_hours": 8.1, "record_id": "sleep:2027-01-07"},
            {"date": "2027-01-08", "sleep_hours": 8.0, "record_id": "sleep:2027-01-08"},
            {"date": "2027-01-09", "sleep_hours": 8.2, "record_id": "sleep:2027-01-09"},
            {"date": "2027-01-10", "sleep_hours": 8.0, "record_id": "sleep:2027-01-10"},
        ],
        "nutrition": [
            {"date": "2027-01-04", "protein_g": 180, "record_id": "nutrition:2027-01-04"},
            {"date": "2027-01-05", "protein_g": 120, "record_id": "nutrition:2027-01-05"},
            {"date": "2027-01-06", "protein_g": 175, "record_id": "nutrition:2027-01-06"},
        ],
        "food_logs": [],
        "sessions": [
            {
                "date": "2027-01-04",
                "session_type": "push",
                "submission_id": "sess-jan4",
                "exercises": [{"name": "Press"}],
                "status": "complete",
            }
        ],
        "plans": {
            "2027-01-04": {
                "session_type": "push",
                "exercises": [{"name": "Press", "sets": 3, "reps": 8}],
            },
            "2027-01-05": {"is_rest_day": True, "exercises": []},
        },
    }


class LifeQuestStoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "lifequest.sqlite3"
        self.inbox = Path(self.tmp.name) / "producer"
        self.env = mock.patch.dict(
            os.environ,
            {
                "FITDASH_LIFEQUEST_BACKEND": "sqlite",
                "FITDASH_LIFEQUEST_DB": str(self.db),
                "CASH_STREAMS_DATA_DIR": str(self.inbox),
                "TURSO_DATABASE_URL": "",
                "TURSO_AUTH_TOKEN": "",
            },
            clear=False,
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def sources(self, *, instacart=False, gig=True):
        payload = _health_sources()
        if gig:
            _copy_producer(self.inbox, instacart=instacart)
            payload["gig"] = gig_payload_from_producer(self.inbox)
        else:
            payload["gig"] = {
                "path": str(self.inbox),
                "present": False,
                "empty": True,
                "avg": None,
                "daily": [],
                "weekly": [],
                "has_instacart_column": False,
            }
        return payload


class TestScoringPure(unittest.TestCase):
    def test_acceptance_3_weekly_gate_fixtures(self):
        met = score_weekly_gate("2026-12-07", 943.63)
        self.assertTrue(met["met"])
        self.assertEqual(met["guide"], 110.0)
        self.assertEqual(met["gate"], 770.0)
        self.assertFalse(met["scored"])
        missed = score_weekly_gate("2026-12-21", 110.47)
        self.assertFalse(missed["met"])
        self.assertEqual(missed["guide"], 135.0)
        self.assertEqual(missed["gate"], 945.0)
        self.assertFalse(missed["scored"])

    def test_acceptance_4_sleep_fixture(self):
        hours = (7.65, 7.33, 4.73)
        hits = [sleep_daily_hit(h) for h in hours]
        # Nightly floor is 7.5 h. 7.65 awards; 7.33 and 4.73 miss.
        # Issue text says 2 of 3; 7.33 is below the 7.5 floor from the same spec.
        self.assertEqual(hits, [True, False, False])
        self.assertEqual(sum(hits), 1)
        # A pair that straddles the floor still awards exactly 2 of 3.
        floor_fixture = (7.65, 7.50, 4.73)
        self.assertEqual(sum(sleep_daily_hit(h) for h in floor_fixture), 2)

    def test_weight_and_levels(self):
        self.assertEqual(weighted_xp(10), 15.0)
        self.assertEqual(weighted_xp(50), 75.0)
        self.assertEqual(weighted_xp(250), 375.0)
        from rt_dashboard.lifequest import level_from_xp, xp_to_reach

        self.assertEqual(xp_to_reach(2), 300)
        self.assertEqual(xp_to_reach(3), 900)
        self.assertEqual(xp_to_reach(4), 1800)
        self.assertEqual(level_from_xp(0)["level"], 1)
        self.assertEqual(level_from_xp(300)["level"], 2)
        self.assertEqual(level_from_xp(899)["level"], 2)
        self.assertEqual(level_from_xp(900)["level"], 3)

    def test_ramp_from_launch(self):
        from datetime import date
        from rt_dashboard.lifequest import daily_ramp_for, weekly_gate_for

        self.assertEqual(daily_ramp_for(date(2026, 12, 8)), 110.0)
        self.assertEqual(daily_ramp_for(date(2026, 12, 22)), 135.0)
        self.assertEqual(daily_ramp_for(date(2026, 12, 29)), 142.0)
        self.assertEqual(daily_ramp_for(date(2027, 1, 4)), 150.0)
        self.assertEqual(weekly_gate_for(date(2027, 1, 4)), 1050.0)
        self.assertEqual(LAUNCH_DATE.isoformat(), "2027-01-04")


class TestInboxAndLocks(LifeQuestStoreCase):
    def test_missing_gig_needs_data_no_crash(self):
        view = score_sources(self.sources(gig=False), today="2027-01-06")
        gig_cards = [c for c in view["today_quests"] if c["id"] == "road_day_payout"]
        self.assertEqual(gig_cards[0]["status"], "needs_data")
        self.assertIn("needs data", gig_cards[0]["detail"])
        self.assertTrue(view["gig"]["needs_data"])

    def test_empty_producer_needs_data(self):
        self.inbox.mkdir(parents=True, exist_ok=True)
        view = score_sources({"gig": gig_payload_from_producer(self.inbox)}, today="2027-01-06")
        self.assertTrue(view["ok"])
        self.assertTrue(view["gig"]["needs_data"])

    def test_locked_cards_show_reasons(self):
        view = score_sources(self.sources(), today="2027-01-06")
        by_id = {c["id"]: c for c in view["today_quests"]}
        self.assertEqual(by_id["road_drive_block"]["status"], "locked")
        self.assertEqual(by_id["road_drive_block"]["lock_reason"], LOCK_DRIVE)
        self.assertEqual(by_id["road_instacart"]["status"], "locked")
        self.assertEqual(by_id["road_instacart"]["lock_reason"], LOCK_INSTACART)
        iron_bosses = [b for b in view["bosses"] if b["campaign"] == "iron"]
        self.assertEqual(len(iron_bosses), 3)
        for boss in iron_bosses:
            self.assertEqual(boss["status"], "locked")
            self.assertEqual(boss["lock_reason"], LOCK_LABS)
            self.assertTrue(boss["date"])
        badges = {b["id"]: b for b in view["badges"]}
        self.assertEqual(badges["blood_drawn"]["lock_reason"], LOCK_LABS)
        self.assertEqual(badges["blood_drawn"]["date"], "2027-01-28")
        self.assertFalse(badges["blood_drawn"]["unlocked"])
        self.assertEqual(badges["labs_leveled"]["lock_reason"], LOCK_LABS)

    def test_instacart_unlocks_when_column_appears(self):
        locked = score_sources(self.sources(instacart=False), today="2027-01-04")
        self.assertEqual(
            next(c for c in locked["today_quests"] if c["id"] == "road_instacart")["status"],
            "locked",
        )
        unlocked = score_sources(self.sources(instacart=True), today="2027-01-04")
        card = next(c for c in unlocked["today_quests"] if c["id"] == "road_instacart")
        self.assertNotEqual(card["status"], "locked")
        self.assertNotIn("lock_reason", card)
        grants = [g for g in unlocked["grants"] if g["quest_id"] == "road_instacart"]
        self.assertEqual(len(grants), 1)
        self.assertIn("instacart", grants[0]["source_ref"])

    def test_producer_files_are_read_only(self):
        _copy_producer(self.inbox)
        before = {p.name: p.read_bytes() for p in self.inbox.iterdir()}
        recompute("u1", sources=self.sources(), today="2027-01-10")
        after = {p.name: p.read_bytes() for p in self.inbox.iterdir()}
        self.assertEqual(before, after)

    def test_null_instacart_does_not_count_as_zero_or_unlock(self):
        view = score_sources(self.sources(instacart=False), today="2027-01-04")
        card = next(c for c in view["today_quests"] if c["id"] == "road_instacart")
        self.assertEqual(card["status"], "locked")
        self.assertEqual(card["lock_reason"], LOCK_INSTACART)
        self.assertFalse(any(g["quest_id"] == "road_instacart" for g in view["grants"]))


class TestXpLedger(LifeQuestStoreCase):
    def test_no_prelaunch_xp(self):
        view = recompute("u1", sources=self.sources(), today="2027-01-10")
        for row in view["ledger"]:
            day = (row.get("source_date") or row.get("period_key") or "")[:10]
            self.assertGreaterEqual(day, "2027-01-04", row)
            self.assertFalse(str(row["period_key"]).startswith("2026-"))
        # Pre-launch weekly actuals never enter live XP.
        self.assertFalse(any(r["period_key"].startswith("2026-12") for r in view["ledger"]))

    def test_prelaunch_today_is_zero_xp(self):
        view = recompute("u1", sources=self.sources(), today="2027-01-02")
        self.assertEqual(view["xp"], 0)
        self.assertEqual(view["ledger"], [])

    def test_every_grant_cites_source(self):
        view = recompute("u1", sources=self.sources(), today="2027-01-10")
        self.assertTrue(view["ledger"])
        for row in view["ledger"]:
            self.assertTrue(row["source_ref"])
            self.assertIn(row["source_kind"], ("file", "fitdash"))
            if row["source_kind"] == "file":
                self.assertTrue(row["source_date"])
            else:
                self.assertTrue(row["source_ref"])

    def test_acceptance_2_idempotent_recompute(self):
        src = self.sources()
        first = recompute("u1", sources=src, today="2027-01-10")
        second = recompute("u1", sources=src, today="2027-01-10")
        self.assertEqual(first["xp"], second["xp"])
        self.assertEqual(
            [(r["grant_id"], r["xp"], r["source_ref"]) for r in first["ledger"]],
            [(r["grant_id"], r["xp"], r["source_ref"]) for r in second["ledger"]],
        )
        ids = [r["grant_id"] for r in second["ledger"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_acceptance_5_missed_daily_no_penalty_boss_dates_hold(self):
        src = self.sources()
        view = recompute("u1", sources=src, today="2027-01-06")
        self.assertGreaterEqual(view["xp"], 0)
        for row in view["ledger"]:
            self.assertGreater(row["xp"], 0)
        dates = {b["id"]: b["date"] for b in view["bosses"]}
        self.assertEqual(dates["road_miniboss_0118"], "2027-01-18")
        self.assertEqual(dates["road_official_0201"], "2027-02-01")
        self.assertEqual(dates["road_endurance_0322"], "2027-03-22")
        self.assertEqual(dates["iron_retest_booked"], "2027-01-08")
        self.assertEqual(dates["iron_labs_drawn"], "2027-01-28")

    def test_locked_quests_earn_no_xp(self):
        view = recompute("u1", sources=self.sources(), today="2027-01-10")
        locked_ids = {
            "road_drive_block",
            "road_instacart",
            "iron_retest_booked",
            "iron_labs_drawn",
            "iron_labs_improved",
        }
        self.assertFalse(any(r["quest_id"] in locked_ids for r in view["ledger"]))

    def test_acceptance_7_badges_once(self):
        src = self.sources()
        recompute("u1", sources=src, today="2027-01-10")
        first = load_badges("u1")
        recompute("u1", sources=src, today="2027-01-10")
        second = load_badges("u1")
        ids = [b["badge_id"] for b in second]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sorted(b["badge_id"] for b in first), sorted(ids))
        self.assertNotIn("blood_drawn", ids)
        self.assertNotIn("labs_leveled", ids)

    def test_sleep_protein_training_grants(self):
        view = recompute("u1", sources=self.sources(), today="2027-01-06")
        q = {(r["quest_id"], r["period_key"]) for r in view["ledger"]}
        self.assertIn(("iron_sleep", "2027-01-04"), q)  # 7.65
        self.assertNotIn(("iron_sleep", "2027-01-05"), q)  # 7.33 < 7.5
        self.assertNotIn(("iron_sleep", "2027-01-06"), q)
        self.assertIn(("iron_protein", "2027-01-04"), q)
        self.assertNotIn(("iron_protein", "2027-01-05"), q)
        self.assertIn(("iron_training", "2027-01-04"), q)
        self.assertIn(("road_day_payout", "2027-01-04"), q)  # 155 >= 150
        self.assertNotIn(("road_day_payout", "2027-01-05"), q)  # 140 < 150
        self.assertNotIn(("road_day_payout", "2026-12-28"), q)

    def test_weekly_gate_live_after_launch(self):
        view = recompute("u1", sources=self.sources(), today="2027-01-10")
        q = {(r["quest_id"], r["period_key"]) for r in view["ledger"]}
        self.assertIn(("road_weekly_gate", "2027-01-04"), q)
        self.assertNotIn(("road_weekly_gate", "2026-12-07"), q)

    def test_avg_28d_from_mcp_payload(self):
        view = score_sources(self.sources(), today="2027-01-10")
        self.assertEqual(view["gig"]["avg_28d"], 141.25)
        fixture = json.loads((FIX / "gig_daily_avg.json").read_text())
        self.assertEqual(view["gig"]["avg_28d"], fixture["avg_28d"])


class TestTrainingCard(unittest.TestCase):
    def _base_sources(self, *, plans=None, sessions=None):
        return {
            "gig": {
                "path": None,
                "present": False,
                "empty": True,
                "avg": None,
                "daily": [],
                "weekly": [],
                "has_instacart_column": False,
            },
            "sleep": [],
            "nutrition": [],
            "food_logs": [],
            "sessions": sessions or [],
            "plans": plans if plans is not None else {},
        }

    def test_training_card_names_planned_workout_type(self):
        for raw_type, expected_label in (
            ("legs", "Legs"),
            ("push", "Push"),
            ("pull", "Pull"),
            ("upper_body", "Upper Body"),
        ):
            view = score_sources(
                self._base_sources(
                    plans={
                        "2027-01-06": {
                            "session_type": raw_type,
                            "is_rest_day": False,
                            "exercises": [{"name": "Squat", "sets": 3, "reps": 8}],
                        }
                    }
                ),
                today="2027-01-06",
            )
            card = next(c for c in view["today_quests"] if c["id"] == "iron_training")
            self.assertEqual(card["title"], f"Planned {expected_label} session logged")
            self.assertEqual(card["status"], "open")
            self.assertEqual(card["detail"], "planned, not logged yet")

    def test_training_card_names_workout_type_when_logged(self):
        view = score_sources(
            self._base_sources(
                plans={
                    "2027-01-06": {
                        "session_type": "legs",
                        "is_rest_day": False,
                        "exercises": [{"name": "Squat", "sets": 3, "reps": 8}],
                    }
                },
                sessions=[
                    {
                        "date": "2027-01-06",
                        "session_type": "legs",
                        "submission_id": "sess-jan6",
                        "exercises": [{"name": "Squat"}],
                        "status": "complete",
                    }
                ],
            ),
            today="2027-01-06",
        )
        card = next(c for c in view["today_quests"] if c["id"] == "iron_training")
        self.assertEqual(card["title"], "Planned Legs session logged")
        self.assertEqual(card["status"], "done")
        self.assertEqual(card["detail"], "logged")

    def test_training_card_falls_back_when_no_plan_or_rest_or_untyped(self):
        no_plan = score_sources(self._base_sources(plans={}), today="2027-01-06")
        card = next(c for c in no_plan["today_quests"] if c["id"] == "iron_training")
        self.assertEqual(card["title"], "Planned training session logged")
        self.assertEqual(card["status"], "open")
        self.assertEqual(card["detail"], "no planned training session")

        rest = score_sources(
            self._base_sources(
                plans={"2027-01-06": {"session_type": "rest", "is_rest_day": True, "exercises": []}}
            ),
            today="2027-01-06",
        )
        rest_card = next(c for c in rest["today_quests"] if c["id"] == "iron_training")
        self.assertEqual(rest_card["title"], "Planned training session logged")
        self.assertEqual(rest_card["detail"], "no planned training session")

        untyped = score_sources(
            self._base_sources(
                plans={"2027-01-06": {"exercises": [{"name": "Squat", "sets": 3, "reps": 8}]}}
            ),
            today="2027-01-06",
        )
        untyped_card = next(c for c in untyped["today_quests"] if c["id"] == "iron_training")
        self.assertEqual(untyped_card["title"], "Planned training session logged")
        self.assertEqual(untyped_card["detail"], "planned, not logged yet")


class TestViewAndApiGuards(unittest.TestCase):
    def test_acceptance_1_markup_two_campaigns(self):
        self.assertIn('id="lifequest-section"', HTML)
        self.assertIn("The $150 Road and Iron Body", HTML)
        self.assertIn("/api/lifequest", JS)
        self.assertNotIn("mark done", HTML.lower())
        self.assertNotIn("<button", JS.lower())
        self.assertNotIn("onclick", JS.lower())
        self.assertNotIn("Mark done", JS)
        start = HTML.find('id="lifequest-section"')
        end = HTML.find("</section>", start)
        section = HTML[start:end]
        self.assertNotIn("lifequest-section", FITDASH_HTML)
        self.assertNotIn('data-m-tab="quest"', FITDASH_HTML)
        self.assertNotIn("Fleet", section)
        self.assertNotIn("mark done", section.lower())

    def test_acceptance_6_no_manual_xp_path(self):
        self.assertIn('parsed.path == "/api/lifequest"', SERVER)
        self.assertIn("method_not_allowed", SERVER)
        self.assertIn('if route == "lifequest"', UTIL)
        self.assertIn('if method != "GET"', UTIL)
        self.assertNotIn("lifequest_write", UTIL)
        self.assertNotIn("/api/lifequest/complete", SERVER)
        self.assertNotIn("award_xp", SERVER)
        self.assertIn("/api/dashboard?_r=lifequest", VERCEL)
        self.assertNotIn("api/lifequest.py", VERCEL)

    def test_no_classic_holdings_or_other_campaigns(self):
        blob = (
            (ROOT / "rt_dashboard" / "lifequest.py").read_text()
            + JS
            + HTML[HTML.find("lifequest-section") : HTML.find("lifequest-section") + 800]
            + FITDASH_HTML
        )
        self.assertNotIn("Classic Holdings", blob)
        self.assertNotIn("Goal 1", blob)
        self.assertNotIn("Financial Independence", blob)


class TestVercelRoute(unittest.TestCase):
    def test_dispatch_cookie_less_401_and_post_405(self):
        from api.workout._util import dispatch_client_route

        with mock.patch.dict(os.environ, {}, clear=True):
            status, body = dispatch_client_route({}, "_r=lifequest", "GET")
            self.assertEqual(status, 401)
            status, body = dispatch_client_route({}, "", "GET", path="/api/lifequest")
            self.assertEqual(status, 401)
            status, body = dispatch_client_route({}, "_r=lifequest", "POST", payload={})
            self.assertEqual(status, 405)
            self.assertEqual(body["error"], "method_not_allowed")


if __name__ == "__main__":
    unittest.main()
