# Antigravity adapter shims, fed synthetic hook input (camelCase JSON contract).
. "$(dirname "$0")/lib.sh"
SHIMS="$(cd "$(dirname "$0")/../plugins/autopilot/scripts/antigravity" && pwd)"
export AP_CORE="$SCRIPTS"
export PLUGIN_ROOT="$(cd "$(dirname "$0")/../plugins/autopilot" && pwd)"

hook() { # hook SHIM JSON
  local shim="$1" json="$2"
  printf '%s' "$json" | "$SHIMS/$shim"
}
sess_in() { jq -nc --arg c "$1" '{hookEventName:"SessionStart",cwd:$c,workspacePaths:[$c]}'; }
stop_in() { jq -nc --arg c "$1" --arg t "${2:-}" --arg r "${3:-NO_TOOL_CALL}" '{hookEventName:"Stop",cwd:$c,terminationReason:$r,transcriptPath:$t}'; }
pre_in()  { jq -nc --arg c "$1" --arg f "$2" --arg tool "${3:-edit_file}" '{hookEventName:"PreToolUse",cwd:$c,toolCall:{id:"t1",name:$tool,args:{Path:$f}}}'; }

# --- never gate ordinary sessions
OUTSIDE="$(mktemp -d "$TMP_ROOT/plain.XXXXXX")"
expect 0 "SessionStart outside git repo: empty"       hook session-start.sh "$(sess_in "$OUTSIDE")"; has "{}"
expect 0 "Stop outside a git repo: allow"             hook stop.sh "$(stop_in "$OUTSIDE")"; has '"decision": "stop"'

new_repo
expect 0 "SessionStart in autopilot repo: injects CLI" hook session-start.sh "$(sess_in "$REPO")"; has "bin/autopilot"
expect 0 "Stop with no active run: allow"             hook stop.sh "$(stop_in "$REPO")"; has '"decision": "stop"'
sed -i.bak 's/\$1 + \$2/0/' src/math.sh && rm src/math.sh.bak
expect 0 "broken code but no run: still allow"        hook stop.sh "$(stop_in "$REPO")"; has '"decision": "stop"'
expect 0 "PreToolUse on protected with no run: allow" hook pretooluse.sh "$(pre_in "$REPO" "$REPO/migrations/002.sql")"; has '"decision": "allow"'
git checkout -q src/math.sh

# --- small pattern: main session Stop hook gates implement
start_run small '{"slices":[{"id":"main","goal":"g","allowed_files":["src/math.sh"]}]}'
expect 0 "phase plan: Stop not gated"                 hook stop.sh "$(stop_in "$REPO")"; has '"decision": "stop"'
"$SCRIPTS/run.sh" phase "$RUN" implement >/dev/null
sed -i.bak 's/\$1 + \$2/0/' src/math.sh && rm src/math.sh.bak
expect 0 "small/implement + failing test: Stop continue" hook stop.sh "$(stop_in "$REPO")"; has '"decision": "continue"'; has "VERDICT: FAIL (checks)"
expect 0 "USER_CANCELED always stops"                 hook stop.sh "$(stop_in "$REPO" "" "USER_CANCELED")"; has '"decision": "stop"'
git checkout -q src/math.sh
expect 0 "fixed: Stop allowed"                        hook stop.sh "$(stop_in "$REPO")"; has '"decision": "stop"'

# --- escalation stops cleanly
"$SCRIPTS/attempts.sh" reset "$RUN" integration
sed -i.bak 's/\$1 + \$2/0/' src/math.sh && rm src/math.sh.bak
expect 0 "fail 1 -> continue"                         hook stop.sh "$(stop_in "$REPO")"; has '"decision": "continue"'
expect 0 "fail 2 -> continue"                         hook stop.sh "$(stop_in "$REPO")"; has '"decision": "continue"'
expect 0 "fail 3 escalates -> stop with reason"       hook stop.sh "$(stop_in "$REPO")"; has '"decision": "stop"'; has "escalated"
git checkout -q src/math.sh
"$SCRIPTS/run.sh" end "$RUN" aborted >/dev/null

# --- default pattern: PreToolUse rules + transcript marker Stop gating
new_repo; start_run default '{"slices":[{"id":"s1","goal":"g","allowed_files":["src/math.sh"]}]}'
"$SCRIPTS/run.sh" phase "$RUN" tests >/dev/null
expect 0 "tests phase: PreToolUse allows test edit"   hook pretooluse.sh "$(pre_in "$REPO" "$REPO/tests/test_new.sh" write_file)"; has '"decision": "allow"'
expect 0 "tests phase: PreToolUse denies protected"   hook pretooluse.sh "$(pre_in "$REPO" "$REPO/migrations/002.sql")"; has '"decision": "deny"'; has "protected path"

"$SCRIPTS/run.sh" phase "$RUN" implement >/dev/null
expect 0 "implement phase: denies test edit"          hook pretooluse.sh "$(pre_in "$REPO" "$REPO/tests/test_add.sh")"; has '"decision": "deny"'; has "tests are frozen"
expect 0 "implement phase: denies hooks.json"         hook pretooluse.sh "$(pre_in "$REPO" "$REPO/.agents/hooks.json")"; has '"decision": "deny"'; has "protected path"
expect 0 "implement phase: allows src edit"           hook pretooluse.sh "$(pre_in "$REPO" "$REPO/src/math.sh")"; has '"decision": "allow"'
expect 0 "implement phase: allows run dir edit"       hook pretooluse.sh "$(pre_in "$REPO" "$REPO/.autopilot/runs/$RUN/notes.md")"; has '"decision": "allow"'

# worktree path resolution
"$SCRIPTS/worktree.sh" "$RUN" s1 >/dev/null 2>&1; WT="$(cat .autopilot/runs/$RUN/slices/s1/worktree)"
expect 0 "worktree: denies test edit"                 hook pretooluse.sh "$(pre_in "$WT" "$WT/tests/test_add.sh")"; has '"decision": "deny"'

# Antigravity transcript marker in Stop (s1 now owns worktree $WT)
T="$TMP_ROOT/agy_agent.jsonl"
jq -nc --arg m "AUTOPILOT_SLICE: $RUN/s1
Implement slice s1" '{type:"USER_INPUT",content:$m}' > "$T"
sed -i.bak 's/\$1 + \$2/0/' "$WT/src/math.sh" && rm "$WT/src/math.sh.bak"
expect 0 "marker in USER_INPUT gates slice s1"        hook stop.sh "$(stop_in "$WT" "$T")"; has '"decision": "continue"'; has "UNIT: $RUN/s1"
git -C "$WT" checkout -q src/math.sh

# corrupt plan fails closed
printf '{"slices":' > ".autopilot/runs/$RUN/slices.json"
"$SCRIPTS/run.sh" phase "$RUN" final >/dev/null
expect 0 "corrupt plan fails closed (continue)"       hook stop.sh "$(stop_in "$REPO")"; has '"decision": "continue"'
# unexpected gate exit code (e.g. 64) also fails closed with "gate crashed"
FAKE_CORE="$(mktemp -d "$TMP_ROOT/fakecore.XXXXXX")"
cp -R "$SCRIPTS/"* "$FAKE_CORE/"
printf '#!/usr/bin/env bash\necho boom >&2; exit 64\n' > "$FAKE_CORE/gate.sh"
chmod +x "$FAKE_CORE/gate.sh"
export AP_CORE="$FAKE_CORE"
expect 0 "gate crash fails closed (continue)"         hook stop.sh "$(stop_in "$REPO")"; has '"decision": "continue"'; has "gate crashed"
export AP_CORE="$SCRIPTS"

# --- the repo may be a linked worktree of a clone whose main checkout has no autopilot:
# the run in the worktree still gates it
new_repo; W="$TMP_ROOT/agy-linked-wt"
git worktree add -q -b feature "$W"
git rm -q .autopilot/config.json && git commit -qm "main checkout: no autopilot"
cd "$W"; start_run default '{"slices":[{"id":"s1","goal":"g","allowed_files":["src/math.sh"]}]}'
"$SCRIPTS/run.sh" phase "$RUN" implement >/dev/null
expect 0 "linked worktree: denies test edit"          hook pretooluse.sh "$(pre_in "$W" "$W/tests/test_add.sh")"; has '"decision": "deny"'; has "tests are frozen"
expect 0 "linked worktree: allows src edit"           hook pretooluse.sh "$(pre_in "$W" "$W/src/math.sh")"; has '"decision": "allow"'
"$SCRIPTS/run.sh" end "$RUN" aborted >/dev/null
finish
