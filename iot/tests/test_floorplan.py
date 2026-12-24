"""Floor-plan home view tests: config loads and is consistent, page is served."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IOT = ROOT / "iot"
SERVER = IOT / "server.py"
CONFIG = IOT / "floorplan.json"
PAGE = IOT / "floorplan.html"
MANIFEST = IOT / "floorplan.webmanifest"

EXPECTED_SUPPORTED = {
    "entryway1", "entryway2", "entryway3", "entryway4",
    "livingroom1", "livingroom2",
    "masterbedroom1", "masterbathroom1", "exterior1",
    "plantlight", "smallplantlight", "officelights",
}
EXPECTED_UNSUPPORTED = {"garage1", "garage2"}


def load_config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


class FloorplanConfigTests(unittest.TestCase):
    def test_config_loads(self) -> None:
        cfg = load_config()
        self.assertIsInstance(cfg, dict)
        for key in ("canvas", "rooms", "devices"):
            self.assertIn(key, cfg)
        self.assertGreater(cfg["canvas"]["width"], 0)
        self.assertGreater(cfg["canvas"]["height"], 0)

    def test_devices_cover_home_inventory(self) -> None:
        cfg = load_config()
        ids = [d["id"] for d in cfg["devices"]]
        self.assertEqual(len(ids), len(set(ids)), "duplicate device ids")
        supported = {d["id"] for d in cfg["devices"] if d.get("supported", True)}
        unsupported = {d["id"] for d in cfg["devices"] if not d.get("supported", True)}
        self.assertEqual(supported, EXPECTED_SUPPORTED)
        self.assertEqual(unsupported, EXPECTED_UNSUPPORTED)

    def test_unsupported_devices_marked_not_supported(self) -> None:
        cfg = load_config()
        for d in cfg["devices"]:
            if d["id"] in EXPECTED_UNSUPPORTED:
                self.assertIs(d.get("supported"), False)
                self.assertIn("not supported yet", d.get("note", ""))

    def test_registry_devices_are_placed(self) -> None:
        registry = json.loads((IOT / "wiz-lights" / "bulbs.json").read_text(encoding="utf-8"))
        placed = {d["id"] for d in load_config()["devices"]}
        missing = set(registry) - placed
        self.assertFalse(missing, f"registry devices missing from floorplan.json: {missing}")

    def test_rooms_and_positions_valid(self) -> None:
        cfg = load_config()
        w, h = cfg["canvas"]["width"], cfg["canvas"]["height"]
        rooms = {r["id"]: r for r in cfg["rooms"]}
        self.assertEqual(len(rooms), len(cfg["rooms"]), "duplicate room ids")
        for r in cfg["rooms"]:
            for k in ("label", "x", "y", "w", "h"):
                self.assertIn(k, r, f"room {r.get('id')} missing {k}")
            self.assertGreaterEqual(r["x"], 0)
            self.assertGreaterEqual(r["y"], 0)
            self.assertLessEqual(r["x"] + r["w"], w)
            self.assertLessEqual(r["y"] + r["h"], h)
        for d in cfg["devices"]:
            self.assertIn(d["room"], rooms, f"{d['id']} references unknown room")
            r = rooms[d["room"]]
            self.assertTrue(
                r["x"] <= d["x"] <= r["x"] + r["w"] and r["y"] <= d["y"] <= r["y"] + r["h"],
                f"{d['id']} is outside room {d['room']}",
            )

    def test_background_optional(self) -> None:
        bg = load_config().get("background") or {}
        self.assertIn("image", bg)


class FloorplanPageTests(unittest.TestCase):
    def test_page_is_ipad_ready_and_uses_existing_api(self) -> None:
        html = PAGE.read_text(encoding="utf-8")
        self.assertIn('name="viewport"', html)
        self.assertIn("apple-mobile-web-app-capable", html)
        self.assertIn('rel="manifest"', html)
        self.assertIn("floorplan.json", html)
        self.assertIn('"/api/control"', html)
        self.assertIn("/api/devices?status=1", html)
        self.assertIn("not supported yet", html)

    def test_manifest_standalone(self) -> None:
        m = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(m["display"], "standalone")
        self.assertTrue(m["start_url"].endswith("floorplan.html"))

    def test_dashboard_links_floorplan(self) -> None:
        index = (IOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="floorplan.html"', index)


def _free_port() -> int:
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def _get(url: str) -> tuple[int, bytes, str]:
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type", "")


class FloorplanServerTests(unittest.TestCase):
    def test_server_serves_page_config_and_manifest(self) -> None:
        port = _free_port()
        proc = subprocess.Popen(
            [sys.executable, str(SERVER), "--port", str(port), "--host", "127.0.0.1",
             "--no-browser", "--no-scheduler", "--local"],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.time() + 10
            while time.time() < deadline:
                try:
                    if _get(f"http://127.0.0.1:{port}/api/health")[0] == 200:
                        break
                except Exception:
                    time.sleep(0.1)
            else:
                self.fail("server not ready")
            code, body, _ = _get(f"http://127.0.0.1:{port}/floorplan.html")
            self.assertEqual(code, 200)
            self.assertIn(b"floorplan.json", body)
            code, body, _ = _get(f"http://127.0.0.1:{port}/floorplan.json")
            self.assertEqual(code, 200)
            cfg = json.loads(body.decode("utf-8"))
            self.assertEqual(len(cfg["devices"]), len(EXPECTED_SUPPORTED | EXPECTED_UNSUPPORTED))
            code, body, _ = _get(f"http://127.0.0.1:{port}/floorplan.webmanifest")
            self.assertEqual(code, 200)
            code, body, _ = _get(f"http://127.0.0.1:{port}/")
            self.assertEqual(code, 200)
            self.assertIn(b'href="floorplan.html"', body)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
