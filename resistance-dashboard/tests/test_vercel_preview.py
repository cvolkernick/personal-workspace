import os
import unittest
from unittest import mock

from api.auth.session_util import (
    SESSION_COOKIE,
    make_session,
    make_state,
    missing_oauth_env,
    public_base_url,
    read_session,
    redirect_uri,
    verify_state,
)
from api.auth.status import auth_status_body
from api.dashboard import dashboard_body
from api.healthz import healthz_body

PROD_PUBLIC_URL = "https://fitdash.example.test"


class VercelPreviewHealthz(unittest.TestCase):
    def test_production_role_and_sha(self):
        env = {
            "VERCEL_ENV": "production",
            "VERCEL_GIT_COMMIT_SHA": "0123456789abcdef0123456789abcdef01234567",
            "GOOGLE_CLIENT_SECRET": "should-not-leak",
            "DATABASE_URL": "postgres://user:pass@host/db",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            body = healthz_body()
        self.assertTrue(body["ok"])
        self.assertEqual(body["service"], "fitdash")
        self.assertEqual(body["role"], "production")
        self.assertEqual(body["gitSha"], env["VERCEL_GIT_COMMIT_SHA"])
        self.assertEqual(
            set(body),
            {"ok", "service", "role", "gitSha", "ai_planner", "agent_read", "alert", "sources"},
        )
        self.assertEqual(body["sources"]["catalog"]["kind"], "bundled")
        self.assertEqual(body["agent_read"], "unconfigured")
        self.assertEqual(body["alert"], "fitdash_agent_read_unconfigured")
        dumped = str(body)
        self.assertNotIn("should-not-leak", dumped)
        self.assertNotIn("postgres://", dumped)

    def test_preview_role_and_sha(self):
        env = {
            "VERCEL_ENV": "preview",
            "VERCEL_GIT_COMMIT_SHA": "abc123def4567890abcdef1234567890abcdef12",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            body = healthz_body()
        self.assertTrue(body["ok"])
        self.assertEqual(body["service"], "fitdash")
        self.assertEqual(body["role"], "vercel-preview")
        self.assertEqual(body["gitSha"], env["VERCEL_GIT_COMMIT_SHA"])

    def test_development_role(self):
        env = {
            "VERCEL_ENV": "development",
            "VERCEL_GIT_COMMIT_SHA": "devsha1",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            body = healthz_body()
        self.assertEqual(body["role"], "development")
        self.assertEqual(body["gitSha"], "devsha1")

    def test_missing_sha_is_honest_null(self):
        env = {"VERCEL_ENV": "production"}
        with mock.patch.dict(os.environ, env, clear=True):
            body = healthz_body()
        self.assertEqual(body["role"], "production")
        self.assertIsNone(body["gitSha"])

    def test_blank_sha_is_honest_null(self):
        env = {"VERCEL_ENV": "preview", "VERCEL_GIT_COMMIT_SHA": "   "}
        with mock.patch.dict(os.environ, env, clear=True):
            body = healthz_body()
        self.assertEqual(body["role"], "vercel-preview")
        self.assertIsNone(body["gitSha"])

    def test_missing_vercel_env_is_not_production(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            body = healthz_body()
        self.assertTrue(body["ok"])
        self.assertEqual(body["service"], "fitdash")
        self.assertNotEqual(body["role"], "production")
        self.assertEqual(body["role"], "unknown")
        self.assertIsNone(body["gitSha"])
        self.assertEqual(
            set(body),
            {"ok", "service", "role", "gitSha", "ai_planner", "agent_read", "alert", "sources"},
        )
        self.assertEqual(body["sources"]["catalog"]["kind"], "bundled")
        self.assertEqual(body["agent_read"], "unconfigured")


class VercelPreviewAuthStatus(unittest.TestCase):
    def test_honest_logged_out(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            body = auth_status_body({})
            self.assertTrue(body["ok"])
            self.assertFalse(body["authenticated"])
            self.assertIsNone(body["user"])
            self.assertEqual(body["oauth"], "unproven")
            self.assertIn("GOOGLE_CLIENT_ID", body["missing"])

    def test_signed_session_roundtrip(self):
        env = {"GOOGLE_CLIENT_SECRET": "test-secret", "GOOGLE_CLIENT_ID": "cid"}
        with mock.patch.dict(os.environ, env, clear=True):
            token = make_session(
                {"id": "sub-1", "email": "c@example.com", "display_name": "Chris"}
            )
            user = read_session(token)
            self.assertEqual(user["id"], "sub-1")
            self.assertEqual(user["email"], "c@example.com")
            self.assertTrue(verify_state(make_state()))
            self.assertFalse(verify_state("tampered"))

    def test_missing_env_lists_keys(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            missing = missing_oauth_env()
            self.assertEqual(
                missing,
                ["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "FITDASH_PUBLIC_URL"],
            )

    def test_production_public_url_rejects_preview_host(self):
        stale = "https://fitdash-git-feat-branch-scope.vercel.app"
        env = {
            "VERCEL_ENV": "production",
            "FITDASH_PUBLIC_URL": stale,
            "VERCEL_PROJECT_PRODUCTION_URL": "fitdash.example.test",
            "VERCEL_URL": "fitdash-git-feat-branch-scope.vercel.app",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(public_base_url(), PROD_PUBLIC_URL)
            self.assertEqual(
                redirect_uri(),
                f"{PROD_PUBLIC_URL}/api/auth/google/callback",
            )
            self.assertNotIn("-git-", public_base_url())

    def test_production_honors_non_preview_explicit_url(self):
        env = {"VERCEL_ENV": "production", "FITDASH_PUBLIC_URL": PROD_PUBLIC_URL}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(public_base_url(), PROD_PUBLIC_URL)

    def test_production_uses_platform_production_url_when_set(self):
        env = {
            "VERCEL_ENV": "production",
            "VERCEL_PROJECT_PRODUCTION_URL": "fitdash.example.test",
            "VERCEL_URL": "fitdash-abc123-scope.vercel.app",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(public_base_url(), PROD_PUBLIC_URL)

    def test_production_without_public_url_fails_clearly(self):
        env = {
            "GOOGLE_CLIENT_ID": "cid",
            "GOOGLE_CLIENT_SECRET": "sec",
            "VERCEL_ENV": "production",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(public_base_url(), "")
            self.assertEqual(missing_oauth_env(), ["FITDASH_PUBLIC_URL"])
            self.assertNotIn("vercel.app", redirect_uri())

    def test_preview_still_uses_vercel_url(self):
        env = {
            "VERCEL_ENV": "preview",
            "VERCEL_URL": "fitdash-git-feat-other-cvolkernick.vercel.app",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                public_base_url(),
                "https://fitdash-git-feat-other-cvolkernick.vercel.app",
            )


class VercelPreviewDashboard(unittest.TestCase):
    def test_missing_cookie_is_401_json_not_404(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            status, body = dashboard_body({})
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "auth_required")
        self.assertNotIn("sessions", body)

    def test_invalid_cookie_is_401(self):
        env = {"GOOGLE_CLIENT_SECRET": "test-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            status, body = dashboard_body({"Cookie": f"{SESSION_COOKIE}=tampered"})
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "auth_required")
