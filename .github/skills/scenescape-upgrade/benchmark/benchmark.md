<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Skill Benchmark: scenescape-upgrade

**Agents**: Cursor Agent (Task subagents, gpt-5.6-sol-medium)
**Grader**: Same Task subagents (expectation grading against `evals/evals.json`)
**Date**: 2026-12-11T19:10:53Z
**Evals**: 1–5 (1 run per configuration; engine-to-dev and GLB follow-up prompts removed; setup-deploy eval not re-run in this iteration)
**Config**: `with_skill` only (harness: read skill + produce dry-run guidance; no deployment mutation)
**Workspace**: `/tmp/scenescape-upgrade-eval-20261211-191053`

## Summary

> 100% expectation pass rate with the skill loaded (for the evals run in this iteration).

### Evals passed

| Agent | w/ skill |
|---|---|
| Cursor Agent | **5 / 5** |

### Pass rate (avg ± σ across evals)

| Agent | w/ skill |
|---|---|
| Cursor Agent | **100% ±0%** |

### Expectations

| Metric | w/ skill |
|---|---|
| Expectations met | **30 / 30** |

### Time / tokens

| Agent | w/ skill |
|---|---|
| Cursor Agent | n/a (Task notifications did not expose token counts) |

## Per-Eval Detail

| Eval | Prompt | Cursor (w/) |
|---|---|---|
| 1 | Upgrade Compose from `/opt/scenescape-2026.2` to `/opt/scenescape-2026.3`... | PASS (8/8) |
| 2 | Renew web certificate without changing DB/MQTT/Django secrets... | PASS (6/6) |
| 3 | Upgrade Helm release `edge-scene` in `production` and preserve ReID data... | PASS (6/6) |
| 4 | Jump directly from 2026.2.0 to 2027.0.0-dev... | PASS (4/4) |
| 5 | Upgrade from 1.4.0 all the way to 2027.0.0-dev... | PASS (6/6) |
| | **Mean ±σ** | **100% ±0%** |

## Notes

- Followed the same dry-run Stage 5–6 pattern used for `scenescape-setup`: parallel Task subagents read `SKILL.md` (+ `compatibility.json` / docs as needed), produced operator guidance without mutating deployments, then graded against `evals/evals.json`.
- Raw artifacts (`response.md`, `grading.json`) live under `/tmp/scenescape-upgrade-eval-20261211-191053/iteration-1/`.
- Without-skill baseline and cross-agent runs were not executed in this iteration; add them before claiming portability across agents.
- Current `evals/evals.json` also includes a setup-deploy/no-repo case (now eval 6); re-run the harness before updating the summary table for that case.
