<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Plan: Dokimi Agent Readiness and Experience

- **Author(s)**: [Sarat Poluri](https://github.com/spoluri)
- **Date**: 2026-12-11
- **Status**: Proposed (free Dokimi scan complete; Cursor harness profile added; paid live reach optional)
- **Tooling**: [intel/dokimi](https://github.com/intel/dokimi) (`dokimi` 0.2.0)
- **Primary harness**: Cursor Agent CLI via [`.github/dokimi/cursor.yaml`](../dokimi/cursor.yaml)
- **Baseline evidence**: `/tmp/dokimi-scenescape-eval/` (`scan.json`, `inspect.json`, catalog check outputs)

This plan tracks fixes from a Dokimi free-tier evaluation of Scenescape’s agent
guidance (instructions, skills, delivery across harnesses). It does **not**
replace `.github/copilot-instructions.md` or skill content; it sequences
readiness work so coding agents load true, routable guidance.

## Baseline snapshot (2026-12-11)

| Check                                     | Result                                                                                                               |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `dokimi repo inspect`                     | Risk **low**; navigate/edit “attention” only from vendored minified static assets                                    |
| `dokimi repo scan`                        | **185** ok, **14** unresolved, **1** fail (200 claims); 5 guidance files scanned                                     |
| `dokimi repo budget`                      | Root `AGENTS.md` ≈393 chars at start; Copilot lazily loads `copilot-instructions.md`; Claude Code / Codex do **not** |
| `dokimi catalog check` (`.github/skills`) | 2 ok / 8 warn (routing, body size, Bash scope, escaping links)                                                       |

Cursor harness profile added under `.github/dokimi/cursor.yaml`. Live
`repo reach`, skill novelty, task A/B, and AI-Ready scorecard remain optional.

---

## Goals

- Make service and root guidance discoverable for **Cursor first** (correct
  `AGENTS.md` names, always-on `.cursor/rules`, Dokimi Cursor harness profile),
  with Copilot/Claude/Codex as secondary targets.
- Keep guidance claims true against the tree (`repo scan` clean or explained).
- Improve skill routing and size so agents pick the right skill and stay in
  token budget.
- Gate guidance freshness in CI without model calls.

## Non-goals (this plan)

- Full AI-Ready scorecard / Choice visibility scans.
- Paid novelty or task-outcome A/B unless a follow-on phase is approved.
- Rewriting product architecture docs or replacing the thin root `AGENTS.md`
  router pattern (keep it; fix delivery around it).

---

## Phase 1 — Discoverability and stale claims (high)

**Exit:** Service guides load under standard `AGENTS.md` discovery; scan has no
`fail` claims for examples/targets we assert; Cursor/Copilot pointers updated.

### 1.1 Rename service guides to `AGENTS.md`

Mixed-case `Agents.md` is invisible to Dokimi and typical Claude/Codex/Copilot
discovery. Only SPP trees already use `AGENTS.md`.

| Task                             | Location                                                                                                                                 | Notes                             |
| -------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------- |
| Rename `Agents.md` → `AGENTS.md` | `autocalibration/`, `cluster_analytics/`, `controller/`, `manager/`, `mapping/`, `positioning/`, `tracker/`, `tools/tracker/evaluation/` | Prefer `git mv`                   |
| Update references                | `.cursor/rules/scenescape.mdc`, `.github/copilot-instructions.md`, any plan/docs links                                                   | Search for `Agents.md`            |
| Re-run scan                      | `dokimi repo scan .`                                                                                                                     | Expect more guidance files listed |

- [x] All service guides are `AGENTS.md`
- [x] References updated
- [x] `repo scan` / `repo inspect` list the renamed files (inspect: 13 instruction files)

### 1.2 Fix failing and false guidance claims

| Task                                    | Location                              | Notes                                                                                        |
| --------------------------------------- | ------------------------------------- | -------------------------------------------------------------------------------------------- |
| Replace stale pytest node example       | `.github/copilot-instructions.md:226` | `TestPoint::test_constructor` does not exist; use a real node (e.g. `test_point_init`)       |
| Fix or remove `make rebuild-controller` | `.github/copilot-instructions.md:214` | Target does not exist; point at a real rebuild/clean+build flow                              |
| Review unresolved make targets          | `.github/copilot-instructions.md:104` | `mapping`, `cluster_analytics` exist but scan marked unresolved — confirm adapter vs wording |
| Settle generated/gitignored paths       | `.dokimi/scan.toml` (new)             | `build/`, `manager/secrets/**`, `docker-compose.yml`, test log globs                         |

- [ ] Zero `fail` claims on intentional examples
- [ ] `rebuild-controller` claim resolved or removed
- [ ] Expected unresolved paths documented in `.dokimi/scan.toml`

### Phase 1 exit criteria

- [ ] `dokimi repo scan .` reports `fail 0` (or only ignored/settled unresolved)
- [ ] Service `AGENTS.md` files appear in `repo inspect` instruction list

---

## Phase 2 — Cursor harness delivery (high)

**Exit:** Dokimi budget/reach use the in-repo Cursor profile; expected start
files (`AGENTS.md`, `.cursor/rules/scenescape.mdc`) appear in the inventory;
live reach optional once `cursor-agent` is installed and authenticated.

Dokimi has no built-in `cursor` profile. Scenescape ships one at
[`.github/dokimi/cursor.yaml`](../dokimi/cursor.yaml) for the Cursor Agent CLI
(`agent` / `cursor-agent`, 2026.12.10+). Copilot/Claude/Codex remain secondary.

### 2.1 Cursor profile and budget

| Task                                          | Location / command                                          | Notes                                                                         |
| --------------------------------------------- | ----------------------------------------------------------- | ----------------------------------------------------------------------------- |
| Keep harness profile current                  | `.github/dokimi/cursor.yaml`                                | `guidance.names` must list each root `.mdc` basename (`scenescape.mdc` today) |
| Budget with Cursor profile                    | `dokimi repo budget . --harness .github/dokimi/cursor.yaml` | Expect start: `AGENTS.md` + `scenescape.mdc`; skills on demand                |
| Install CLI when measuring live               | https://cursor.com/install                                  | Bins: `~/.local/bin/agent`, `cursor-agent`                                    |
| Auth                                          | `CURSOR_API_KEY` / `GROK_BUILD_API_KEY` or `agent login`    | Required only for live reach, not dry-run                                     |
| Keep `.cursor/rules/scenescape.mdc` always-on | already `alwaysApply`                                       | Points at `copilot-instructions.md` and service `AGENTS.md`                   |

- [x] Cursor `harness_profile.v1` committed (`.github/dokimi/cursor.yaml`)
- [x] Budget + reach dry-run succeed with the Cursor profile (pre-rename baseline)
- [ ] Budget inventory re-reviewed after Phase 1 renames
- [ ] New root `.mdc` files added to `guidance.names` when introduced

### 2.2 Reach probe (Cursor first)

| Task                           | Notes                                                                                                                          |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------ |
| Dry-run (free)                 | `dokimi repo reach . --harness .github/dokimi/cursor.yaml --model <id> --bin cursor-agent --dry-run`                           |
| Live probe (auth + spend)      | Same without `--dry-run`; profile uses `trace: text` (Cursor stream-json is not a Dokimi converter)                            |
| Confirm start load set         | Expect tokens from root `AGENTS.md` and `scenescape.mdc`; nested `AGENTS.md` after path scenarios                              |
| Secondary harnesses (optional) | Claude: add `CLAUDE.md` `@AGENTS.md` bridges only if Claude Code is supported; Copilot already loads `copilot-instructions.md` |

- [x] Cursor reach dry-run reviewed (argv plans `cursor-agent --print --mode ask`)
- [ ] Live Cursor reach recorded once, or deferred with auth reason
- [ ] Optional: Claude/Codex/Copilot reach only if those harnesses are in scope

### Phase 2 exit criteria

- [ ] Cursor is the documented primary harness for Scenescape agent guidance
- [ ] `repo budget` / `repo reach --dry-run` succeed with `.github/dokimi/cursor.yaml`
- [ ] Live reach confirms always-on rule + root `AGENTS.md` load (or gap filed)

---

## Phase 3 — Manifest, also_scan, and CI gate (medium)

**Exit:** Guidance + skills are claim-scanned on every PR without model calls.

### 3.1 Dokimi manifest

Create a guidance-oriented manifest (path may be `.agent-eval/repo-eval.yaml`
or `.github/dokimi/repo.yaml` per Dokimi docs):

```yaml
schema: repo_manifest.v1
id: scenescape
source: { url: https://github.com/open-edge-platform/scenescape } # confirm canonical URL
guidance:
  globs:
    - "**/AGENTS.md"
    - ".github/copilot-instructions.md"
    - ".cursor/rules/**/*.mdc"
  also_scan:
    - ".github/skills/**/SKILL.md"
    # add CONTRIBUTING.md / docs agents are sent to for setup/build/test
```

Baseline scan already flagged referenced-but-unscanned skills and
`controller/AGENTS.md`, `kubernetes/README.md`, SPP algorithm docs.

- [ ] Manifest committed
- [ ] `also_scan` covers skills and docs the guidance names
- [ ] Local: `dokimi repo scan . --manifest <path> --fail-on fail`

### 3.2 CI workflow

| Task                                                | Notes                                          |
| --------------------------------------------------- | ---------------------------------------------- |
| Add workflow calling `intel/dokimi` `repo-eval.yml` | Pin to a release SHA/tag; `scan-fail-on: fail` |
| Permissions / concurrency                           | Contents read; cancel-in-progress on PR        |
| Dependabot                                          | Bump reusable workflow pin when available      |

- [ ] PR CI runs Dokimi guidance scan
- [ ] Failures block on real `fail` claims / incomplete scan

### Phase 3 exit criteria

- [ ] CI green on main with scan gate enabled
- [ ] Skills under `.github/skills` included via `also_scan`

---

## Phase 4 — Skill catalog / agent experience (medium)

**Exit:** `dokimi catalog check --root .github/skills --kind skills` is clean
enough for routing (warnings triaged); oversized bodies split; Bash scoped.

`.cursor/skills` is a symlink to `.github/skills` — fix once at the GitHub
catalog.

| Skill                                                                                | Finding                                | Adjustment                                                                           |
| ------------------------------------------------------------------------------------ | -------------------------------------- | ------------------------------------------------------------------------------------ |
| `documentation-how`, `javascript`, `python`, `shell`, `security`, `scenescape-setup` | `description-no-when`                  | Add explicit “use when …” triggers (follow `makefile` / `test-verification-gate`)    |
| `makefile` (~757 lines), `shell` (~672 lines)                                        | `body-too-large`                       | Move detail into `references/`                                                       |
| `scenescape-setup`                                                                   | unrestricted Bash; unknown `Env` tool  | Scope `allowed-tools` (e.g. `Bash(python3 …)`, `Bash(make:*)`)                       |
| `python`                                                                             | link escapes skill (`tests/README.md`) | Bundle excerpt or rephrase                                                           |
| `testing`                                                                            | link escapes to sibling skill          | Prefer in-catalog wording; keep pointer without fragile `../` for standalone install |
| `testing` ↔ `test-verification-gate`                                                 | merge hint                             | Keep separate; sharpen disjoint triggers (author tests vs run/diagnose)              |

- [ ] Descriptions have clear when-to-use phrasing
- [ ] `makefile` / `shell` under ~500 lines or justified with bundled refs
- [ ] `scenescape-setup` Bash/tools scoped
- [ ] Escaping links fixed or accepted with reason
- [ ] Re-run `dokimi catalog check --root .github/skills --kind skills`

### Phase 4 exit criteria

- [ ] Catalog check: no unresolved safety warnings we intend to enforce
- [ ] Routing descriptions distinguishable for overlapping skills

---

## Phase 5 — Optional measurement loop (later)

Only after Phases 1–4, and with budget approval.

| Step                            | Command / artifact                                                              | Purpose                                            |
| ------------------------------- | ------------------------------------------------------------------------------- | -------------------------------------------------- |
| Novelty triage on root guidance | `dokimi skill novelty analyze --artifact text:AGENTS.md` / copilot-instructions | What guidance adds vs model priors                 |
| Task manifest + `eval check`    | per Dokimi repo-evaluation contract                                             | Graders and reference solutions                    |
| Guidance A/B                    | `dokimi repo run` arms `guidance:none` vs `guidance:raw` / bridge               | Outcome evidence                                   |
| AI-Ready scorecard              | `dokimi scorecard build`                                                        | Only if release/coverage/agent/Choice inputs exist |

- [ ] Decide whether Scenescape will maintain Harbor-style coding tasks
- [ ] If yes: first small task set + one guidance comparison recorded

---

## Out of scope / accepted noise

- Vendored minified assets under `manager/backend/manager/static/**` (inspect
  navigate/edit warnings) — document as third-party bundles; do not “fix” by
  reformatting.
- Full semantic truth of every prose claim (Dokimi scan checks paths/commands/
  identifiers/links, not all factual sentences).

---

## Suggested order

1. Phase 1 (rename + claim fixes)
2. Phase 2 Cursor budget + reach dry-run (profile already added); live reach when CLI auth is available
3. Phase 3 manifest + CI
4. Phase 4 skill polish
5. Phase 5 only with explicit budget

## Verification commands

```bash
HARNESS=.github/dokimi/cursor.yaml

# Free, no model calls
dokimi repo inspect .
dokimi repo budget . --harness "$HARNESS"
dokimi repo scan .
dokimi catalog check --root .github/skills --kind skills

# Cursor reach dry-run (no harness call; needs a model id string for the plan)
dokimi repo reach . --harness "$HARNESS" --model composer-2 --bin cursor-agent --dry-run

# After manifest
dokimi repo scan . --manifest .github/dokimi/repo.yaml --fail-on fail

# Live Cursor reach (CURSOR_API_KEY / agent login; optional spend)
dokimi repo reach . --harness "$HARNESS" --model <id> --bin cursor-agent --max-usd-per-cell 0.10
```
