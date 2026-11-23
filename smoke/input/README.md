# Input automation smoke project

Deterministic, layered smoke checks for the agent-swarm input automation path.
Nothing here injects into a real desktop client by default. The smoke proves the
CLI contract, the broker join detection, the console config v4 normalization,
and (optionally) that a running DSH host has actually loaded the new code.

## Quick start

Run the core and console layers in an isolated temp home:

    python smoke/input/smoke.py --json

Add the read-only live host probe:

    python smoke/input/smoke.py --live --json

Keep the temp home and all evidence logs for inspection:

    python smoke/input/smoke.py --keep --json

Write one JSON report to a chosen path (implies keep):

    python smoke/input/smoke.py --live --report smoke/evidence/input-smoke.json

The canonical deterministic harness can also be run on its own:

    python scripts/input/smoke.py --json
    python scripts/swarm.py input smoke --json

## What each layer proves

### core (smoke/input/checks_core.py)

- core.upstream_smoke runs scripts/input/smoke.py and requires every stage green.
- core.setup creates a throwaway home, enables dsh/claude_code/zcode, and checks
  the persisted clients.json has all ten clients.
- core.launch runs launch --dry-run and checks the initiator is excluded, the
  original goal survives in entry_prompt, no join token is injected, and
  goal_sha256 is recorded.
- core.same_client asserts claude_code == claude-code == CLAUDE_CODE.
- core.join_detection creates a real launch, performs the normal
  discover_project.py enter join, then dispatches through broker.dispatch_launch
  with a fake adapter; the target must become JOINED even though the event
  client is spelled claude-code while the config id is claude_code.
- core.workdir_guard requires INPUT_WORKDIR_MISMATCH with exit 3.
- core.missing_launch requires INPUT_LAUNCH_NOT_FOUND with exit 4.

### console (smoke/input/checks_console.py)

- console.config_static checks console-plugin/host/config.js contains
  CONFIG_VERSION 4, code-owned prepare, and method-based retry defaults.
- console.node_tests runs node --test on console-plugin/test/*.test.mjs.
- console.version and console.prepare_code_owned import config.js and prove
  persisted prepare arrays are discarded in favor of code defaults.
- console.retry_defaults proves cdp defaults to 2 retries, dsh-native to 1, and
  cli to 0.
- console.retry_override proves explicit retry_attempts values are honored and
  clamped to 4.
- If node is missing, node-dependent checks become SKIP, never PASS.

### live (smoke/input/checks_live.py, only with --live)

The live layer is read-only and uses HTTP GET only.

- live.config calls GET /agent-swarm-console/api/config and reports STALE when
  the host config version is below the code CONFIG_VERSION, or when retry fields
  are missing.
- live.progress inspects dispatch history for retry attempt fields.
- live.ticker checks that /ticker exposes last_status_ms.
- An unreachable host is SKIP, not FAIL. SKIP and STALE never fail the smoke.

## Isolation guarantees

- Every run owns a fresh tempfile.mkdtemp() swarm home.
- Child CLIs inherit a scrubbed environment: AGENT_SWARM_HOME and sibling
  AGENT_SWARM_* variables are removed, election is off, and the input wizard is
  disabled.
- The sandboxed target client launch command is replaced with a nonexistent
  binary, so a join-detection regression fails with COMMAND_NOT_FOUND instead of
  spawning a real client.
- The join comes from the normal goal-forwarding enter path, not from UI
  automation.
- On success the temp home is deleted unless --keep or --report was used. On
  failure it is preserved for debugging.

## Status and exit codes

- PASS: the check ran and its assertions held.
- FAIL: the check ran and an assertion failed.
- SKIP: the check could not run because a dependency is absent or the host has
  no retained data. SKIP is visible in the report and is never counted as PASS.
- STALE: a reachable host is serving code older than the repository. Restart the
  DSH host to load the new plugin, then re-run --live.

The process exits 0 only when no check reports FAIL. The reported summary always
counts passed, failed, skipped, and stale separately.

## Evidence paths

Each layer writes raw evidence next to the temp home:

- evidence/upstream-smoke.log
- evidence/setup-config.log
- evidence/launch-dry-run.log
- evidence/join-dispatch.log
- evidence/guard-workdir.log
- evidence/console-node-tests.log
- evidence/console-normalize.log
- evidence/live-config.json
- evidence/live-progress.json
- evidence/live-ticker.json

Pass --report PATH to persist the consolidated JSON report. Committed evidence
for this project lives under smoke/evidence/.

## Manual visual checklist for a real dispatch

This smoke deliberately does not restart the DSH host and does not perform real
UI injection. Before claiming that real dispatch works, a human must verify the
following with screenshots:

1. Before dispatch: input page showing the selected working directory and the
   enabled client pills.
2. During dispatch: progress view showing each client state, elapsed time, and
   retry count.
3. After dispatch: project list showing the created project and participant
   count.
4. Election: election block showing round, candidates, votes, and score details.
5. Tasks: task table showing assignment, processing, and verification.
6. Cleanup: no leftover client processes and a clean git status.

## Full regression discipline

Per AGENTS.md, every change must also pass:

    python -m pytest tests -q
    node --test console-plugin/test/*.test.mjs
    python scripts/swarm.py doctor --json

The test count in the repository README must match pytest --collect-only -q.

## Known limits

- The live host may still serve config version 3 until a human restarts DSH.
- No desktop UI automation runs here; the desktop path is covered by dry-run and
  the manual visual checklist.
- node and pytest are optional at runtime; missing tools are reported as SKIP or
  handled by the caller, never silently treated as success.
