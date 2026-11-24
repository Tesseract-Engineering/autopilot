#!/usr/bin/env python3
"""Unit tests for Antigravity hook shims (stdlib only, no jq dependency)."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
AGY_DIR = os.path.join(REPO_ROOT, "plugins", "autopilot", "scripts", "antigravity")
sys.path.insert(0, AGY_DIR)

import agy_hook  # noqa: E402


class TestAntigravityShims(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ap-agy-test-")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", self.repo, "config", "user.name", "test"], check=True)
        for d in ("src", "tests", "migrations", ".autopilot", ".claude"):
            os.makedirs(os.path.join(self.repo, d), exist_ok=True)
        with open(os.path.join(self.repo, ".autopilot", "config.json"), "w") as f:
            json.dump({
                "test_globs": ["tests/**"],
                "protected_paths": ["migrations/**"],
                "max_attempts": 3,
                "require_plan_approval": True,
                "test_cmd": "./.claude/checks.sh",
                "repro_fail_codes": [1],
            }, f)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_hook(self, mode, payload):
        buf = io.StringIO()
        old_stdin, old_stdout = sys.stdin, sys.stdout
        try:
            sys.stdin = io.StringIO(json.dumps(payload))
            sys.stdout = buf
            rc = agy_hook.main([mode])
        finally:
            sys.stdin, sys.stdout = old_stdin, old_stdout
        self.assertEqual(rc, 0)
        return json.loads(buf.getvalue())

    def _start_fake_run(self, run_id="r1", pattern="default", phase="implement"):
        run_dir = os.path.join(self.repo, ".autopilot", "runs", run_id)
        os.makedirs(os.path.join(run_dir, "slices"), exist_ok=True)
        with open(os.path.join(self.repo, ".autopilot", "runs", "current"), "w") as f:
            f.write(run_id)
        with open(os.path.join(run_dir, "state.json"), "w") as f:
            json.dump({"run_id": run_id, "pattern": pattern, "phase": phase}, f)
        return run_dir

    def test_session_start_inert_outside_repo(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        out = self._run_hook("session-start", {"cwd": plain, "workspacePaths": [plain]})
        self.assertEqual(out, {})

    def test_session_start_injects_cli_and_active_run(self):
        self._start_fake_run("20261124-01", "default", "implement")
        out = self._run_hook("session-start", {"cwd": self.repo})
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("bin/autopilot", msg)
        self.assertIn("20261124-01", msg)
        self.assertIn("phase=implement", msg)

    def test_pretooluse_inert_without_active_run(self):
        out = self._run_hook("pretooluse", {
            "cwd": self.repo,
            "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.repo, "migrations", "001.sql")}},
        })
        self.assertEqual(out["decision"], "allow")

    def test_pretooluse_enforces_protected_and_test_globs(self):
        self._start_fake_run("r1", "default", "tests")
        # In tests phase, tests are allowed
        out = self._run_hook("pretooluse", {
            "cwd": self.repo,
            "toolCall": {"name": "write_file", "args": {"Path": os.path.join(self.repo, "tests", "test_x.py")}},
        })
        self.assertEqual(out["decision"], "allow")

        # Protected paths are always denied during active run
        out = self._run_hook("pretooluse", {
            "cwd": self.repo,
            "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.repo, "migrations", "001.sql")}},
        })
        self.assertEqual(out["decision"], "deny")
        self.assertIn("protected path", out["reason"])

        # Switch to implement phase: tests are denied
        self._start_fake_run("r1", "default", "implement")
        out = self._run_hook("pretooluse", {
            "cwd": self.repo,
            "toolCall": {"name": "replace_file_content", "args": {"TargetFile": os.path.join(self.repo, "tests", "test_x.py")}},
        })
        self.assertEqual(out["decision"], "deny")
        self.assertIn("tests are frozen", out["reason"])

        # Source files and run dir are allowed
        out = self._run_hook("pretooluse", {
            "cwd": self.repo,
            "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.repo, "src", "app.py")}},
        })
        self.assertEqual(out["decision"], "allow")

    def test_stop_respects_user_canceled_and_marker_parsing(self):
        self._start_fake_run("r1", "small", "implement")
        out = self._run_hook("stop", {"cwd": self.repo, "terminationReason": "USER_CANCELED"})
        self.assertEqual(out["decision"], "stop")

        tpath = os.path.join(self.tmp, "transcript.jsonl")
        with open(tpath, "w") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "AUTOPILOT_SLICE: r1/s1\nDo work"}) + "\n")
            f.write(json.dumps({"type": "USER_INPUT", "content": "AUTOPILOT_SLICE: r1/other"}) + "\n")
        self.assertEqual(agy_hook._find_slice_marker({"transcriptPath": tpath}), ("r1", "s1"))

    def test_stop_gate_translation(self):
        self._start_fake_run("r1", "small", "implement")
        fake_gate = os.path.join(self.tmp, "fake_core")
        os.makedirs(fake_gate)
        gate_sh = os.path.join(fake_gate, "gate.sh")
        orig_core = agy_hook.AP_CORE
        agy_hook.AP_CORE = fake_gate
        try:
            # exit 1 -> continue
            with open(gate_sh, "w") as f:
                f.write("#!/usr/bin/env bash\necho 'VERDICT: FAIL (checks)' >&2\nexit 1\n")
            os.chmod(gate_sh, 0o755)
            out = self._run_hook("stop", {"cwd": self.repo, "terminationReason": "NO_TOOL_CALL"})
            self.assertEqual(out["decision"], "continue")
            self.assertIn("VERDICT: FAIL", out["reason"])

            # exit 3 -> stop (escalated)
            with open(gate_sh, "w") as f:
                f.write("#!/usr/bin/env bash\necho 'ESCALATE: max attempts' >&2\nexit 3\n")
            os.chmod(gate_sh, 0o755)
            out = self._run_hook("stop", {"cwd": self.repo, "terminationReason": "NO_TOOL_CALL"})
            self.assertEqual(out["decision"], "stop")
            self.assertIn("escalated", out["reason"])

            # exit 0 -> stop
            with open(gate_sh, "w") as f:
                f.write("#!/usr/bin/env bash\nexit 0\n")
            os.chmod(gate_sh, 0o755)
            out = self._run_hook("stop", {"cwd": self.repo, "terminationReason": "NO_TOOL_CALL"})
            self.assertEqual(out["decision"], "stop")

            # exit 2 (crash) -> fail closed (continue)
            with open(gate_sh, "w") as f:
                f.write("#!/usr/bin/env bash\necho 'boom' >&2\nexit 2\n")
            os.chmod(gate_sh, 0o755)
            out = self._run_hook("stop", {"cwd": self.repo, "terminationReason": "NO_TOOL_CALL"})
            self.assertEqual(out["decision"], "continue")
            self.assertIn("gate crashed", out["reason"])
        finally:
            agy_hook.AP_CORE = orig_core


if __name__ == "__main__":
    unittest.main(verbosity=2)
