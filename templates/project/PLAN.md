# Plan — {{PROJECT_NAME}}

Plan version: `1` (mirror of `PROJECT.json:plan_version`).

This file is the shared, versioned plan. Append new plan revisions; do not rewrite history in place.
Tasks are the executable units — this file only explains the *shape* of the work.

## Level 1 — Goal

{{GOAL_STATEMENT}}

## Level 2 — Capability modules

List the capability modules needed to reach the goal (research, protocol design, implementation,
verification, integration, documentation, operations). Each module should map to one or more tasks.

- module 1 — why it exists, what it owns
- module 2 — why it exists, what it owns

## Level 3 — Work packages

| Task | Type | Depends on | Owner | Status |
|---|---|---|---|---|
| (created through `validate_task.py create`, never hand-written) | | | | |

## Plan revisions

### v1 — {{CREATED_AT}}

- Initial plan created by `{{CREATED_BY}}`.
- Reason: project bootstrap.

<!--
Append pattern for later revisions:

### v2 — <UTC ts>
- Changed: ...
- Reason: ...
- Affected tasks: T-00N, ...
-->
