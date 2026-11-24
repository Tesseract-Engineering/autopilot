---
name: run
description: Run a coding task through autopilot's gated agent graph (planner, test-writer, implementer, read-only reviewer; pass/fail decided by scripts). Use when the user types /autopilot:run or asks to run a task with autopilot.
argument-hint: "<task description or path to a task file>"
disable-model-invocation: true
---
Run this task with autopilot (apply this to `$ARGUMENTS` or what the user asked for):

$ARGUMENTS

1. Load the `autopilot` skill (the playbook) and follow it exactly. It holds the router,
   the patterns, the subagent prompt templates, Antigravity adapter rules, and the rules.
2. If the task text above is a path to a file, read it first.
3. Confirm the `autopilot` CLI works: run `autopilot help` if on `PATH`, or resolve
   `<plugin_root>/bin/autopilot` (e.g. from the `SessionStart` message, `../../bin/autopilot`
   relative to this skill, or `~/.gemini/config/plugins/autopilot/bin/autopilot`) and
   prepend its `bin/` directory to `PATH` in your commands. If neither exists, stop and
   tell the user the plugin isn't installed correctly.
