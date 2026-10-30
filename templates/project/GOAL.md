# Goal — {{PROJECT_NAME}}

- **Project:** `{{PROJECT_ID}}`
- **Phase:** {{PHASE}}
- **Created:** {{CREATED_AT}} by `{{CREATED_BY}}`

## End state

{{GOAL_STATEMENT}}

## Outcomes

- Outcomes are observable changes in the world, not activities.

## Deliverables

{{DELIVERABLES}}

## Acceptance criteria

{{ACCEPTANCE_CRITERIA}}

## Constraints

{{CONSTRAINTS}}

## Risks

- Unknown risks are recorded here as they are discovered; never silently dropped.

## Budget

- Tasks, sessions and wall-clock limits live in `PROJECT.json` → `goal.budget` and `policy`.

## Change policy

This goal is versioned. To change it:

1. Record a decision in `decisions/` with evidence and affected tasks.
2. Bump `version` in `PROJECT.json` atomically via the scripts (never hand-edit while others work).
3. Emit a `project.updated` event with the reason.
