---
name: ai-build-log
description: Capture the AI-leverage story for the Aegis demo — maintain docs/AI_BUILD_LOG.md with which AI tools were used, where, example prompts, what was validated/corrected, AI risks mitigated, and workflow improvements. Use after a meaningful build step, when an AI mistake was caught, or when prepping the demo's "AI build story" segment.
---

# Maintain the AI build log

The exercise **explicitly grades "AI leverage"** (`Technical Exercise Instructions.md`)
and the demo has a dedicated segment (PRD §13.8): *which AI tools you used, where, 2–3
example prompts, what you validated/corrected, one AI risk you mitigated, one improvement.*
This skill keeps `docs/AI_BUILD_LOG.md` current so that story is evidence, not recall.

## When to append an entry
- After scaffolding/implementing a meaningful piece (a collector, the verdict engine, infra).
- Whenever AI output was **wrong and you caught it** (hallucinated API/flag, unsafe pattern,
  wrong control mapping, missed edge case) — these are the most valuable demo moments.
- When you change the AI workflow itself (a new hook/skill/subagent and why).

## Entry format (append to `docs/AI_BUILD_LOG.md`)
```
### <date> — <short title>
- **Tool(s):** Claude Code / Cursor / ...
- **Where:** what was being built
- **Prompt (representative):** the actual instruction, lightly trimmed
- **Validated / corrected:** what AI got wrong or right, and how it was checked
- **Risk mitigated:** the AI-specific risk and the guard (e.g. determinism hook, secret block)
- **Keep / improve:** one thing that worked, one thing to do better next time
```

## Rules
- **Never paste secrets, keys, or non-public data** into the log or any AI tool (PRD §9).
- Keep it concrete and honest — a real caught hallucination beats a polished narrative.
- Cross-reference the guard that caught/prevents the issue (PreToolUse hook, verdict tests,
  `verifier` subagent) so the "AI risk → architectural mitigation" line is demonstrable.
