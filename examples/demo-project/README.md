# Produce a verified cross-client capability matrix for the agent-swarm skill

Shared swarm project `P-goal-d2da9b021254` (phase: discovery).

This directory is the **shared environment** for every client working on this goal. Read it before
acting; write to it only through the skills' scripts so state transitions stay atomic.

## Reading order

1. `PROJECT.json` — machine-readable goal, policy, version.
2. `GOAL.md` — narrative goal, acceptance criteria, constraints, risks.
3. `PLAN.md` — versioned plan and work-package shape.
4. `board/` — tasks, live claims, append-only events, pheromone signals.
5. `decisions/` — public decisions with evidence and dissent.
6. `handoffs/` — transfer records between agents.
7. `delivery/` — submitted and verified deliveries.
8. `artifacts/` — real deliverables.
9. `templates/` — ready-to-copy record templates (`TASK_TEMPLATE.json`, `DELIVERY_TEMPLATE.json`,
   `DECISION_TEMPLATE.json`, `HANDOFF_TEMPLATE.json`, `RESEARCH_TEMPLATE.md`). These are examples;
   nothing in this directory is a real record.

## Hard rules

- Task state lives in `board/tasks/`; products live in `artifacts/`. Never put products in the board.
- Event files are append-only. Never edit or delete a line.
- Claims are created by `claim_task.py` (atomic) and nothing else.
- A task reaches `completed` only through a verified delivery (`validate_delivery.py verify`).
- Lease expiry does not mean the previous agent stopped. Check its handoff/artifacts before takeover.

## Commands (from the skill root)

```bash
python scripts/swarm.py doctor --home <home>
python scripts/discover_project.py search --goal-text "..." --json
python scripts/claim_task.py available --project P-goal-d2da9b021254 --agent <agent> --json
```

Do not hand-edit `PROJECT.json`, `board/tasks/*.json`, `board/claims/*.json` or `delivery/*.json`.
