# Examples

## demo-project — a real two-client swarm run started by ONE identical message

Produced by running the real CLIs (not hand-written) with the build driver
`D:\agentswarm\_build\run_demo.py` (kept with the design workspace, not needed to use the skill).
Both clients entered the **same goal text** with `discover_project.py enter`: client A entered first
(`created`), client B entered **later** with the same text (`joined` the same project). Artifacts,
deliveries and events below are genuine.

Related transcripts: [one-command-entry.md](one-command-entry.md) (two clients, identical text) and
[staggered-entry.md](staggered-entry.md) (clients entering one at a time, no simultaneous start).

- Project: `P-goal-d2da9b021254`
- Goal (verbatim input): Produce a verified cross-client capability matrix for the agent-swarm skill.
- Participants: `A-dsh-demo` (dsh, research/implementation/testing/docs),
  `A-claude-demo` (claude-code, testing/verification/research)
- Entry: client A `action=created`, client B `action=joined` (identical `goal_key`/`project_id`)
- Tasks: 3 · events: 27 · decisions: 1 · handoffs: 1 · pheromone signals: 1
- Final `validate_task.py lint`: **0 errors**
- A duplicate research task was rejected with exit 3 (`DUPLICATE_TASK`) during the run.

### Task board (final)

| Task | Type | Title | Status | Depends on | Agent |
|---|---|---|---|---|---|
| `T-001` | research | Research client capabilities | completed | - | - |
| `T-002` | implementation | Write capability matrix | completed | T-001 | - |
| `T-003` | verification | Independent verification of capability matrix | completed | T-002 | - |

### What to look at

| Path | Why |
|---|---|
| `GOAL.md`, `PROJECT.json` | goal, acceptance criteria, versioned policy |
| `PLAN.md` | plan skeleton (tasks are the executable units) |
| `board/events/*.jsonl` | the actual collaboration trail: claims, progress, deliveries, decision |
| `board/claims/` + `claims/history/` | atomic claim + release history (incl. the final handoff claim) |
| `artifacts/` | the three real deliverables with hashes recorded in `delivery/` |
| `delivery/DL-00*.json` | submissions plus verification evidence |
| `decisions/D-001.json` | "consensus is not evidence" decision with dissent |
| `handoffs/T-003.001.json` | handoff record left by the verification agent |
| `board/pheromone/PH-001.json` | evidence-backed success signal (decays over time) |

Reproduce:

```bash
python D:\agentswarm\_build\run_demo.py
```
