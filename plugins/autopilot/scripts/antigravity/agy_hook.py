#!/usr/bin/env python3
"""Antigravity lifecycle hook shims for autopilot.

Translates Antigravity camelCase stdin/stdout JSON hook contracts into calls to
autopilot's harness-agnostic core scripts. Inert unless inside a git repo with
.autopilot/config.json and an active run.
"""
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AP_CORE = os.environ.get("AP_CORE") or os.path.abspath(os.path.join(HERE, ".."))
PLUGIN_ROOT = os.environ.get("PLUGIN_ROOT") or os.path.abspath(os.path.join(AP_CORE, ".."))
sys.path.insert(0, os.path.join(AP_CORE, "lib"))

import ap  # noqa: E402

BUILTIN_PROTECTED = (
    ".claude/checks.sh",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".autopilot/config.json",
    ".agents/hooks.json",
    ".agents/plugins.json",
    ".gemini/settings.json",
)

MARKER_RX = re.compile(r"AUTOPILOT_SLICE:\s*([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)")


def _emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")


def _cwd_from(payload):
    cwd = payload.get("cwd") or ""
    if cwd and os.path.isdir(cwd):
        return cwd
    for wp in payload.get("workspacePaths") or []:
        if wp and os.path.isdir(wp):
            return wp
    return ""


def _main_root(cwd):
    # The checkout autopilot works in, as ap_checkout_root in lib/platform.sh: the current
    # work tree (which may be a linked worktree of another clone), or, inside one of
    # autopilot's slice worktrees, the checkout that made it. Not git's common dir, which
    # names the clone's main checkout, possibly on another branch with another config.
    if not cwd:
        return ""
    res = subprocess.run(
        ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return ""
    top = res.stdout.strip().replace("\\", "/")
    if not top:
        return ""
    top = top.split("/.autopilot/worktrees/", 1)[0]
    return os.path.realpath(top)


def _load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _active_run(main_root):
    if not main_root:
        return None
    base_cfg_path = os.path.join(main_root, ".autopilot", "config.json")
    if not os.path.isfile(base_cfg_path):
        return None
    runs_dir = os.path.join(main_root, ".autopilot", "runs")
    cur_file = os.path.join(runs_dir, "current")
    if not os.path.isfile(cur_file):
        return None
    try:
        with open(cur_file) as f:
            run_id = f.read().strip()
    except OSError:
        return None
    if not run_id:
        return None
    run_dir = os.path.join(runs_dir, run_id)
    state = _load_json(os.path.join(run_dir, "state.json"))
    if not isinstance(state, dict):
        return None
    cfg = _load_json(os.path.join(run_dir, "config.json")) or _load_json(base_cfg_path) or {}
    return {
        "main_root": main_root,
        "run_id": run_id,
        "run_dir": run_dir,
        "state": state,
        "config": cfg,
    }


def _matches_any(rel, patterns):
    for pat in patterns:
        p = (pat or "").strip()
        if not p:
            continue
        if ap.glob_rx(p).match(rel):
            return True
    return False


def _relpath_in_tree(abs_path, fallback_root):
    cur = os.path.dirname(abs_path)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return os.path.relpath(abs_path, cur).replace(os.sep, "/")
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    if fallback_root:
        return os.path.relpath(abs_path, fallback_root).replace(os.sep, "/")
    return abs_path


def _find_slice_marker(payload):
    transcript = payload.get("transcriptPath") or ""
    if transcript and os.path.isfile(transcript):
        try:
            with open(transcript) as f:
                for line in f:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    etype = entry.get("type")
                    if etype == "USER_INPUT":
                        text = ap.text_of(entry.get("content"))
                    elif etype == "user":
                        text = ap.text_of((entry.get("message") or {}).get("content"))
                    else:
                        continue
                    m = MARKER_RX.search(text)
                    return (m.group(1), m.group(2)) if m else None
        except OSError:
            pass
    last_input = payload.get("lastUserInput") or ""
    m = MARKER_RX.match(last_input.lstrip())
    if m:
        return (m.group(1), m.group(2))
    return None


def handle_session_start(payload):
    cwd = _cwd_from(payload)
    main_root = _main_root(cwd)
    if not main_root or not os.path.isfile(os.path.join(main_root, ".autopilot", "config.json")):
        _emit({})
        return 0
    ap_bin = os.path.join(PLUGIN_ROOT, "bin", "autopilot").replace(os.sep, "/")
    ctx = _active_run(main_root)
    msg = (
        f"Autopilot is configured in this repository. "
        f"CLI binary: {ap_bin} (plugin root: {PLUGIN_ROOT})."
    )
    if ctx:
        phase = ctx["state"].get("phase", "")
        pattern = ctx["state"].get("pattern", "")
        msg += f" Active run: {ctx['run_id']} (pattern={pattern}, phase={phase})."
    _emit({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]})
    return 0


def handle_pretooluse(payload):
    cwd = _cwd_from(payload)
    main_root = _main_root(cwd)
    ctx = _active_run(main_root)
    if not ctx:
        _emit({"decision": "allow"})
        return 0

    try:
        args = (payload.get("toolCall") or {}).get("args") or {}
        target = (
            args.get("Path")
            or args.get("TargetFile")
            or args.get("file_path")
            or args.get("path")
            or ""
        )
        if not target:
            _emit({"decision": "allow"})
            return 0
        if not os.path.isabs(target):
            target = os.path.join(cwd or main_root, target)
        target = os.path.abspath(target)
        rel = _relpath_in_tree(target, main_root)

        if rel.startswith(".autopilot/runs/"):
            _emit({"decision": "allow"})
            return 0

        cfg = ctx["config"]
        protected = list(BUILTIN_PROTECTED) + list(cfg.get("protected_paths") or [])
        if _matches_any(rel, protected):
            _emit({
                "decision": "deny",
                "reason": f"autopilot: blocked write to {rel}: protected path (never editable by agents)",
            })
            return 0

        phase = ctx["state"].get("phase", "")
        pattern = ctx["state"].get("pattern", "")
        if phase in ("implement", "final") and pattern != "small":
            test_globs = list(cfg.get("test_globs") or [])
            if _matches_any(rel, test_globs):
                _emit({
                    "decision": "deny",
                    "reason": f"autopilot: blocked write to {rel}: tests are frozen during {phase} (change the code instead)",
                })
                return 0

        _emit({"decision": "allow"})
        return 0
    except Exception as exc:  # fail closed during an active run
        _emit({
            "decision": "deny",
            "reason": f"autopilot pretooluse hook error: {exc}",
        })
        return 0


def handle_stop(payload):
    reason = payload.get("terminationReason") or ""
    if reason and reason != "NO_TOOL_CALL":
        _emit({"decision": "stop"})
        return 0

    cwd = _cwd_from(payload)
    main_root = _main_root(cwd)
    ctx = _active_run(main_root)
    if not ctx:
        _emit({"decision": "stop"})
        return 0

    run_id = ctx["run_id"]
    marker = _find_slice_marker(payload)
    if marker:
        unit_run, unit_slice = marker
        if unit_slice == "tests":
            cmd = [os.path.join(AP_CORE, "red-check.sh"), unit_run]
            what = f"{unit_run}/tests (test-writer)"
        else:
            cmd = [os.path.join(AP_CORE, "gate.sh"), unit_run, unit_slice]
            what = f"{unit_run}/{unit_slice}"
    else:
        phase = ctx["state"].get("phase", "")
        pattern = ctx["state"].get("pattern", "")
        if phase == "final" or (phase == "implement" and pattern == "small"):
            cmd = [os.path.join(AP_CORE, "gate.sh"), run_id, "integration"]
            what = f"{run_id}/integration"
        else:
            _emit({"decision": "stop"})
            return 0

    if os.name == "nt":
        # Windows can't exec a .sh file. Resolve bash on PATH (Git Bash, which runs the shims):
        # a bare "bash" makes CreateProcess try System32 first, which is WSL's bash.exe.
        cmd = [shutil.which("bash") or "bash"] + cmd
    try:
        res = subprocess.run(cmd, cwd=main_root, capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
    except Exception as exc:
        _emit({
            "decision": "continue",
            "reason": f"autopilot gate crashed while checking {what}: {exc}\n"
            f"A human can end the run with: {AP_CORE}/run.sh end {run_id} aborted",
        })
        return 0

    err = (res.stderr or res.stdout or "").strip()
    if res.returncode == 0:
        _emit({"decision": "stop"})
        return 0
    if res.returncode == 1:
        _emit({"decision": "continue", "reason": err or f"autopilot gate failed for {what}"})
        return 0
    if res.returncode == 3:
        _emit({
            "decision": "stop",
            "reason": f"autopilot: {what} escalated after max attempts. {err[:1500]}",
        })
        return 0

    head_err = "\n".join(err.splitlines()[:40])
    _emit({
        "decision": "continue",
        "reason": f"autopilot gate crashed (exit {res.returncode}) while checking {what}:\n"
        f"{head_err}\n"
        f"A human can end the run with: {AP_CORE}/run.sh end {run_id} aborted",
    })
    return 0


def main(argv):
    if len(argv) != 1 or argv[0] not in ("session-start", "pretooluse", "stop"):
        sys.stderr.write("usage: agy_hook.py session-start|pretooluse|stop\n")
        return 64
    raw = sys.stdin.read().strip()
    try:
        payload = json.loads(raw) if raw else {}
    except ValueError as exc:
        if argv[0] == "pretooluse":
            _emit({"decision": "deny", "reason": f"autopilot hook invalid JSON input: {exc}"})
        elif argv[0] == "stop":
            _emit({"decision": "stop"})
        else:
            _emit({})
        return 0

    if argv[0] == "session-start":
        return handle_session_start(payload)
    if argv[0] == "pretooluse":
        return handle_pretooluse(payload)
    return handle_stop(payload)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
