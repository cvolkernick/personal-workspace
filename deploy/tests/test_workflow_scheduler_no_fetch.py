"""#1539: workflow-scheduler must not fetch the refs workspace-sync updates."""
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DROPIN = ROOT / "deploy/units/workflow-scheduler.service.d/zz-no-fetch-1539.conf"
WT = "/home/prism-agent/personal-workspace-worktrees/workflow-master"

# The effective pre-start commands of the previously installed Pi unit
# (workflow-scheduler.service + no-holistic-on-fcc.conf).
PREVIOUS = [
    "-/usr/bin/git -C " + WT + " fetch origin master",
    "-/usr/bin/git -C " + WT + " merge --ff-only origin/master",
]


def effective_pre_start():
    commands = list(PREVIOUS)
    section = None
    for raw in DROPIN.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line
            continue
        key, value = line.split("=", 1)
        if (section, key) != ("[Service]", "ExecStartPre"):
            raise AssertionError("unexpected setting: " + line)
        if value == "":
            commands = []
        else:
            commands.append(value)
    return commands


class WorkflowSchedulerNoFetchTest(unittest.TestCase):
    def test_only_fast_forwards_workflow_worktree(self):
        self.assertEqual(
            effective_pre_start(),
            ["-/usr/bin/git -C " + WT + " merge --ff-only origin/master"],
        )

    def test_overrides_existing_dropin(self):
        self.assertGreater(DROPIN.name, "no-holistic-on-fcc.conf")
        self.assertTrue(DROPIN.name.endswith(".conf"))
        directives = [
            line.strip()
            for line in DROPIN.read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertEqual(directives[:2], ["[Service]", "ExecStartPre="])

    def test_scheduler_follows_workspace_sync_without_moving_shared_refs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            env = dict(os.environ)
            env.update(
                {
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "Test",
                    "GIT_AUTHOR_EMAIL": "test@example.com",
                    "GIT_COMMITTER_NAME": "Test",
                    "GIT_COMMITTER_EMAIL": "test@example.com",
                }
            )

            def git(cwd, *args):
                return subprocess.run(
                    ["git", "-C", str(cwd), *args],
                    env=env,
                    check=True,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                ).stdout.strip()

            upstream = base / "upstream"
            live = base / "live"
            workflow = base / "workflow"
            upstream.mkdir()
            git(upstream, "init", "-q", "-b", "master")
            git(upstream, "commit", "-q", "--allow-empty", "-m", "one")
            git(base, "clone", "-q", str(upstream), str(live))
            git(live, "worktree", "add", "-q", "--detach", str(workflow), "origin/master")
            first = git(live, "rev-parse", "HEAD")

            def run_scheduler_pre_start():
                for command in effective_pre_start():
                    args = shlex.split(command.lstrip("-"))
                    self.assertEqual(args[:3], ["/usr/bin/git", "-C", WT])
                    git(workflow, *args[3:])

            git(upstream, "commit", "-q", "--allow-empty", "-m", "two")
            second = git(upstream, "rev-parse", "HEAD")

            run_scheduler_pre_start()
            self.assertEqual(git(live, "rev-parse", "refs/remotes/origin/master"), first)
            self.assertEqual(git(workflow, "rev-parse", "HEAD"), first)

            git(live, "fetch", "--prune", "origin", "master")
            reflog = git(live, "reflog", "show", "refs/remotes/origin/master")
            run_scheduler_pre_start()
            self.assertEqual(git(workflow, "rev-parse", "HEAD"), second)
            self.assertEqual(git(live, "rev-parse", "refs/remotes/origin/master"), second)
            self.assertEqual(
                git(live, "reflog", "show", "refs/remotes/origin/master"), reflog
            )
            # The live checkout itself is still updated only by workspace-sync.
            self.assertEqual(git(live, "rev-parse", "HEAD"), first)


if __name__ == "__main__":
    unittest.main()
