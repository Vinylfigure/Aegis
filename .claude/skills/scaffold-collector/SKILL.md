---
name: scaffold-collector
description: Scaffold a new Aegis evidence collector — collection module + its pure verdict function(s) + PRD §3 verdict-example test rows + metadata. Use when adding a collector or a new control/aspect to an existing collector (e.g. "add a collector for SC-7 boundary protection", "add an AU-12 verdict").
---

# Scaffold a collector

Package the repeatable build workflow from PRD §10: *"scaffold a new collector + its
verdict test + metadata."* Aegis is deterministic — no LLM in the runtime. Read
`AGENTS.md` and the relevant PRD/Coverage-Matrix sections first.

## Steps

1. **Pin the control.** From `Aegis_Control_Coverage_Matrix.md` + PRD §4/§5, write down:
   the control id(s), the exact READ-ONLY endpoint(s), the `raw_observation` shape, and the
   PASS / FAIL / UNKNOWN decision rule. State your assumptions.

2. **Add the pure verdict fn** to `src/aegis/verdict/engine.py`:
   - signature `def my_control(raw: dict) -> Verdict:` returning `(assessment, reason)`
   - first line: `if _is_error(raw): return _unknown(raw)` (UNKNOWN is first-class)
   - pure: no I/O, no clock, no randomness; non-empty reason naming the parameter
   - register it in the `VERDICTS` dict under its control/aspect key

3. **Add test rows** to `tests/verdict/test_verdict_examples.py` — at minimum a PASS, a
   FAIL, and a `{"status_code": 403}` → UNKNOWN row, mirroring the PRD §3 table format.

4. **Fill the collector module** `src/aegis/collectors/<name>.py`:
   - read calls only (`get`/`list`/`describe`); bounded concurrency + backoff; on a
     resource still unreadable after retries → emit UNKNOWN, never drop it (PRD §10.10)
   - map each observation through `verdict_for(key, raw)` into a `EvidenceRecord(...).stamped()`

5. **Verify**: `.venv/bin/python -m pytest tests/verdict -q` until green, then run the
   `verifier` subagent for an independent purity/re-performance audit.

## Guardrails
- Never write infra-mutating code or download SA keys (the PreToolUse hook blocks it).
- Don't edit `src/aegis/schema.py` without bumping `SCHEMA_VERSION`.
- The Stop hook keeps the task open until `tests/verdict` is green — that's intended.

For larger collectors, dispatch the `collector-builder` subagent with this skill's steps.
