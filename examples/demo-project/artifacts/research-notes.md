# Research notes — client capability matrix

Question: which clients can load this skill, execute its Python scripts, and share one swarm home?

| Client | Skill load | Script exec | Shared home | Evidence |
|---|---|---|---|---|
| DSH | verified | verified | verified | local doctor run, this session |
| Claude Code | assumed | assumed | assumed | official docs not re-checked here |
| Codex | assumed | assumed | assumed | not installed on this machine |

Verified facts: DSH runs `scripts/swarm.py doctor` successfully and writes this project.
Inferences: other clients following the same skill layout should behave equivalently.
Unverified assumptions: skill directory names for Claude Code / Codex are taken from their docs.

Limitations: only one client was testable on this machine; row 2-3 stay `assumed`.
