"""FitDash deploy staleness alert for the Pi heartbeat (#701)."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ORCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ORCH))

import heartbeat_alerts as ha  # noqa: E402


def git(repo: Path, *args: str, when: datetime | None = None) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    if when is not None:
        stamp = when.strftime("%Y-%m-%dT%H:%M:%S+00:00")
        env["GIT_AUTHOR_DATE"] = stamp
        env["GIT_COMMITTER_DATE"] = stamp
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(repo: Path, rel: str, text: str, when: datetime) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", rel, when=when)
    return git(repo, "rev-parse", "HEAD")


def build(tmp_path: Path):
    now = datetime(2026, 12, 30, 2, 0, tzinfo=timezone.utc)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "master")
    base = commit(repo, "resistance-dashboard/server.py", "v1\n", now - timedelta(hours=5))
    git(repo, "update-ref", "refs/remotes/origin/master", base)
    app = tmp_path / "fitdash"
    app.mkdir()
    (app / ".served-sha").write_text(base + "\n")
    return repo, app, base, now


def test_no_alert_when_served_matches_origin(tmp_path):
    repo, app, base, now = build(tmp_path)
    assert ha.fitdash_deploy_alert(app_dir=app, repo=repo, now=now) is None


def test_alert_only_after_fitdash_commit_is_undeployed_over_30_min(tmp_path):
    repo, app, base, now = build(tmp_path)
    fit = commit(repo, "resistance-dashboard/static/app.js", "v2\n", now - timedelta(minutes=45))
    git(repo, "update-ref", "refs/remotes/origin/master", fit)
    alert = ha.fitdash_deploy_alert(app_dir=app, repo=repo, now=now)
    assert alert is not None
    assert alert["level"] == "amber"
    assert base[:8] in alert["text"] and fit[:8] in alert["text"]
    assert "45 min" in alert["text"]

    fresh = ha.fitdash_deploy_alert(app_dir=app, repo=repo, now=now - timedelta(minutes=20))
    assert fresh is None


def test_non_fitdash_master_commits_do_not_alert(tmp_path):
    repo, app, base, now = build(tmp_path)
    other = commit(repo, "docs/readme.md", "x\n", now - timedelta(hours=3))
    git(repo, "update-ref", "refs/remotes/origin/master", other)
    assert ha.fitdash_deploy_alert(app_dir=app, repo=repo, now=now) is None


def test_fitness_path_counts_and_clock_starts_at_oldest_fitdash_commit(tmp_path):
    repo, app, base, now = build(tmp_path)
    old = commit(repo, "fitness/exercises/catalog.json", "{}\n", now - timedelta(minutes=90))
    newer = commit(repo, "resistance-dashboard/server.py", "v3\n", now - timedelta(minutes=5))
    git(repo, "update-ref", "refs/remotes/origin/master", newer)
    alert = ha.fitdash_deploy_alert(app_dir=app, repo=repo, now=now)
    assert alert is not None
    assert old[:8] in alert["text"]
    assert "2 undeployed FitDash commits" in alert["text"]


def test_run_alerts_includes_fitdash_deploy(tmp_path, monkeypatch):
    repo, app, base, now = build(tmp_path)
    fit = commit(repo, "resistance-dashboard/server.py", "v2\n", now - timedelta(hours=1))
    git(repo, "update-ref", "refs/remotes/origin/master", fit)
    monkeypatch.setattr(
        ha,
        "fitdash_deploy_alert",
        lambda: {"level": "amber", "text": "FitDash stale"},
    )
    posted = []
    result = ha.run_alerts(
        {"host": "pi-test"},
        tmp_path / "state.json",
        post=lambda title, text: posted.append((title, text)) or {"posted": True},
    )
    assert result["changed"] is True
    saved = __import__("json").loads((tmp_path / "state.json").read_text())
    assert saved["alerts"]["fitdash_deploy"]["text"] == "FitDash stale"
    assert posted and "FitDash stale" in posted[0][1]
