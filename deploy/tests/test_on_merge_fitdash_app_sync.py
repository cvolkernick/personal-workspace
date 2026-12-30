"""on_merge copies resistance-dashboard/ into ~/apps/fitdash without --delete."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


def setup(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    for name in ("on_merge.sh", "map_changed_paths.py", "path_unit_map.json"):
        shutil.copy(DEPLOY / name, repo / "deploy" / name)
    src = repo / "resistance-dashboard"
    (src / "static").mkdir(parents=True)
    (src / "server.py").write_text("print('v1')\n")
    (src / "static" / "app.js").write_text("v1\n")
    (src / ".env").write_text("FROM_REPO=1\n")
    (src / "local.db").write_text("db\n")
    (src / "cache.sqlite3").write_text("db\n")
    (src / "__pycache__").mkdir()
    (src / "__pycache__" / "server.cpython-311.pyc").write_text("pyc\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    home = tmp_path / "home"
    app = home / "apps" / "fitdash"
    (app / "deploy").mkdir(parents=True)
    (app / "server.py").write_text("print('old')\n")
    (app / ".env").write_text("PI_ONLY_ENV=1\n")
    (app / "deploy" / "fitdash-coach-weekly.timer").write_text("pi only\n")
    (app / ".served-sha").write_text("0" * 40 + "\n")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "systemctl.log"
    fake = bin_dir / "systemctl"
    fake.write_text(f"#!/bin/sh\necho \"$*\" >> {log}\ncase \"$*\" in *is-active*) echo active;; esac\nexit 0\n")
    fake.chmod(0o755)
    return repo, home, app, bin_dir, log


def run(repo: Path, home: Path, bin_dir: Path, *args: str, extra_env=None):
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["SDLC_DEPLOY_LOCK_DIR"] = str(home)
    env.pop("FITDASH_APP_DIR", None)
    env.pop("FITDASH_APP_SYNC", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", "deploy/on_merge.sh", "--mode", "local", "--no-notify", "--skip-lock", *args],
        cwd=repo, env=env, capture_output=True, text=True,
    )


def test_copy_updates_app_keeps_pi_only_and_skips_secrets(tmp_path):
    repo, home, app, bin_dir, log = setup(tmp_path)
    (repo / "resistance-dashboard" / "server.py").write_text("print('v2')\n")
    _git(repo, "commit", "-qam", "fitdash change")
    head = _git(repo, "rev-parse", "HEAD")

    proc = run(repo, home, bin_dir, "--paths", "resistance-dashboard/server.py")
    # The mapped health probe has no dashboard in this test, so only the copy is asserted.
    assert "fitdash app served-sha" in proc.stdout, proc.stdout + proc.stderr
    assert "ERROR: fitdash app copy failed" not in proc.stdout
    assert (app / "server.py").read_text() == "print('v2')\n"
    assert (app / ".served-sha").read_text().strip() == head
    # Pi-only files stay (no --delete) and the Pi .env is not overwritten.
    assert (app / "deploy" / "fitdash-coach-weekly.timer").read_text() == "pi only\n"
    assert (app / ".env").read_text() == "PI_ONLY_ENV=1\n"
    assert not (app / "local.db").exists()
    assert not (app / "cache.sqlite3").exists()
    assert not (app / "__pycache__").exists()
    assert "try-restart resistance-dashboard.service" in log.read_text()


def test_deploy_only_merge_still_copies_and_restarts(tmp_path):
    repo, home, app, bin_dir, log = setup(tmp_path)
    (repo / "deploy" / "note.txt").write_text("deploy glue\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "deploy only")
    head = _git(repo, "rev-parse", "HEAD")

    proc = run(repo, home, bin_dir, "--paths", "deploy/note.txt")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (app / ".served-sha").read_text().strip() == head
    assert (app / "server.py").read_text() == "print('v1')\n"
    assert "fitdash app updated — restarting resistance-dashboard.service" in proc.stdout
    assert "try-restart resistance-dashboard.service" in log.read_text()


def test_already_served_does_not_copy_or_restart(tmp_path):
    repo, home, app, bin_dir, log = setup(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    (app / ".served-sha").write_text(head + "\n")
    (app / "server.py").write_text("print('untouched')\n")

    proc = run(repo, home, bin_dir, "--paths", "README.md")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "fitdash app already at" in proc.stdout
    assert (app / "server.py").read_text() == "print('untouched')\n"
    assert not log.exists()


def test_dry_run_and_disable_do_not_copy(tmp_path):
    repo, home, app, bin_dir, log = setup(tmp_path)
    before = (app / ".served-sha").read_text()
    dry = run(repo, home, bin_dir, "--paths", "resistance-dashboard/server.py", "--dry-run")
    assert dry.returncode == 0, dry.stdout + dry.stderr
    off = run(repo, home, bin_dir, "--paths", "resistance-dashboard/server.py", extra_env={"FITDASH_APP_SYNC": "0"})
    assert "fitdash app sync disabled" in off.stdout, off.stdout + off.stderr
    assert (app / ".served-sha").read_text() == before
    assert (app / "server.py").read_text() == "print('old')\n"
