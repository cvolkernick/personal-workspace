"""Durable Drive refresh-token auth (daily routine fix)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import drive_auth  # noqa: E402
from adapters import ExternalSendError, LiveDrive, build_adapters  # noqa: E402
from config import Config  # noqa: E402

FOLDER = "folder123"


class DriveAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.token_file = Path(self.tmp.name) / "drive-token.json"

    def env(self, **extra: str) -> dict[str, str]:
        base = {"PANAMERICA_ROADSIDE_DRIVE_TOKEN_FILE": str(self.token_file)}
        base.update(extra)
        return base

    def write_token(self, **over: str) -> None:
        data = {"client_id": "cid", "client_secret": "csec", "refresh_token": "rtok"}
        data.update(over)
        self.token_file.write_text(json.dumps(data), encoding="utf-8")

    def test_not_configured_returns_static(self) -> None:
        self.assertEqual(drive_auth.resolve_drive_token("static", self.env()), "static")
        self.assertFalse(drive_auth.refresh_configured(self.env()))

    def test_file_refresh_mints_access_token(self) -> None:
        self.write_token()
        calls = []

        def poster(url, form):
            calls.append((url, dict(form)))
            return 200, {"access_token": "fresh", "expires_in": 3599}

        self.assertEqual(drive_auth.mint_access_token(self.env(), poster=poster), "fresh")
        self.assertEqual(calls[0][0], drive_auth.TOKEN_URI)
        self.assertEqual(calls[0][1]["grant_type"], "refresh_token")
        self.assertEqual(calls[0][1]["refresh_token"], "rtok")

    def test_refresh_preferred_over_static(self) -> None:
        self.write_token()
        with mock.patch.object(drive_auth, "_post_form", return_value=(200, {"access_token": "fresh"})):
            self.assertEqual(drive_auth.resolve_drive_token("stale", self.env()), "fresh")

    def test_env_refresh_credentials(self) -> None:
        env = self.env(
            GOOGLE_DRIVE_REFRESH_TOKEN="rtok",
            GOOGLE_DRIVE_CLIENT_ID="cid",
            GOOGLE_DRIVE_CLIENT_SECRET="csec",
        )
        self.assertTrue(drive_auth.refresh_configured(env))
        self.assertEqual(
            drive_auth.mint_access_token(env, poster=lambda u, f: (200, {"access_token": "fresh"})),
            "fresh",
        )

    def test_incomplete_file_falls_through(self) -> None:
        self.write_token(refresh_token="")
        self.assertIsNone(drive_auth.load_refresh_credentials(self.env()))

    def test_refresh_failure_message_has_no_secret(self) -> None:
        self.write_token()
        with self.assertRaises(drive_auth.DriveAuthError) as ctx:
            drive_auth.mint_access_token(
                self.env(), poster=lambda u, f: (400, {"error": "invalid_grant"})
            )
        msg = str(ctx.exception)
        self.assertIn("invalid_grant", msg)
        for secret in ("rtok", "csec", "cid"):
            self.assertNotIn(secret, msg)

    def test_corrupt_file_is_safe_error(self) -> None:
        self.token_file.write_text("{not json", encoding="utf-8")
        with self.assertRaises(drive_auth.DriveAuthError):
            drive_auth.load_refresh_credentials(self.env())
        self.assertFalse(drive_auth.refresh_configured(self.env()))

    def test_build_adapters_live_uses_minted_token(self) -> None:
        self.write_token()
        cfg = Config(dry_run=False, google_drive_token="", drive_folder_id=FOLDER)
        with mock.patch.dict(os.environ, self.env(), clear=False), mock.patch.object(
            drive_auth, "_post_form", return_value=(200, {"access_token": "fresh"})
        ):
            adapters = build_adapters(cfg)
        self.assertIsInstance(adapters.drive, LiveDrive)
        self.assertEqual(adapters.drive.token, "fresh")

    def test_build_adapters_live_without_any_token_keeps_error(self) -> None:
        cfg = Config(dry_run=False, google_drive_token="", drive_folder_id=FOLDER)
        with mock.patch.dict(os.environ, self.env(), clear=False):
            os.environ.pop("GOOGLE_DRIVE_REFRESH_TOKEN", None)
            with self.assertRaises(ExternalSendError) as ctx:
                build_adapters(cfg)
        self.assertIn("GOOGLE_DRIVE_ACCESS_TOKEN is not set", str(ctx.exception))

    def test_build_adapters_dry_run_never_refreshes(self) -> None:
        self.write_token()
        cfg = Config(dry_run=True, drive_folder_id=FOLDER)
        with mock.patch.dict(os.environ, self.env(), clear=False), mock.patch.object(
            drive_auth, "_post_form", side_effect=AssertionError("must not refresh in dry-run")
        ):
            build_adapters(cfg)

    def test_status_reports_refresh_flag_without_values(self) -> None:
        self.write_token()
        with mock.patch.dict(os.environ, self.env(), clear=False):
            red = Config().redacted()
        self.assertTrue(red["drive_refresh_configured"])
        self.assertNotIn("rtok", json.dumps(red))


if __name__ == "__main__":
    unittest.main()
