<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Plan: Security Skill Value Measurement

- **Author(s)**: [Sarat Poluri](https://github.com/spoluri)
- **Date**: 2026-12-07
- **Status**: Design / not implemented
- **Scope**: OEP repos with `security` / `security-review` skills; control repos without them
- **Related**: `.github/skills/security/SKILL.md`; peer `security-review` skills

**One-line goal:** Per repo, measure whether the security skill helps during real agent work — without changing developer workflow, without growing git history.

---

## Do this first (Phase 0) — ~1 hour

1. Freeze provenance schema (`schema_version: 1`) and PR-comment sentinel `<!-- oep-security-influence:v1 -->`
2. Publish the canonical `rule_id` list (table in §Scanner matrix)
3. Pick transport for Scenescape pilot: **PR comment upsert** (default) or central sink

Then start Phase 1 on Scenescape.

---

## Problem (why this exists)

Answer per repo: *When the security skill is available, does it produce measurable value?*

| Constraint | Implication |
| --- | --- |
| Per-repo | Scorecards keyed by `open-edge-platform/<repo>` |
| No workflow disturbance | No checklists, forms, or toy evals in the inner loop |
| Real signals | PR / session / release evidence — not synthetic `evals.json` |
| No repo growth | Influence records stay out of product git history |
| Honest causation | Alert-rate alone = correlation; ROI needs activation + decision provenance |

**Out of scope:** catalog attestation (ADR-003); runtime/host/cluster controls; model attention heatmaps; hard lab causation without with/without experiments.

---

## How the pipeline works

```text
Skill activates on security-sensitive work
        │
        ▼
Decision provenance record (schema below)
        │
        ▼
Skill tells agent to emit the record
        │
        ▼
Local gitignored file  (.oep/security-influence.local.json)
        │
        ▼
Non-git transport (PR comment upsert or metrics sink)
        │
        ▼
Collector aggregates per repo (activation, rule_ids, ROI proxy)
        │
        ├── optional: host “skill loaded” join
        │
        ▼
Section-scoped scanner corroboration + release postmortem
```

**Primary value unit** = decision-provenance record (when skill fires).  
**Corroboration** = section-scoped scanner / rule-pack signals, including pinned postmortems on prior releases — only where that scanner exists for the repo.

---

## Provenance schema (freeze this)

One logical record **per PR** (upsert). Paths + short summaries + `rule_ids` only — **no source, secrets, line hunks, or patched diffs**.

Emit **only when the security skill is loaded and applies**. No record ⇒ not activated for that PR. Do **not** include an `activated` boolean (redundant and gameable).

```json
{
  "schema_version": 1,
  "repo": "open-edge-platform/scenescape",
  "pr_number": 1234,
  "head_sha": "<pr-head-commit-sha>",
  "base_sha": "<optional-pr-base-sha>",
  "skill": "security",
  "skill_pin": "<git-sha-or-ref>",
  "trigger_tags": ["dockerfile", "secrets"],
  "rule_ids": ["container.pin-digest", "secrets.no-env"],
  "insecure_candidate": "short summary of rejected approach",
  "secure_alternative": "short summary of chosen approach",
  "files": ["path/to/Dockerfile"],
  "confidence": "high",
  "residual_risks": [],
  "timestamp": "2026-12-07T00:00:00Z"
}
```

| Field | Required | Notes |
| --- | --- | --- |
| `head_sha` | yes | Binds the claim to the PR head the agent reviewed |
| `base_sha` | no | Makes the diff range explicit for the collector |
| `files` | yes | Paths only — never line ranges or hunks |
| Narrative fields | yes | Soft claim only; not accepted as proof alone |

`rule_ids` must map to the scanner matrix below.

### Anti-bias / corroboration (agents grade themselves poorly)

Narrative fields (`insecure_candidate`, `secure_alternative`, `confidence`) are **claims**. ROI counts a record only after collector-side verification:

1. Read `rule_ids` + `files` + `head_sha` (and `base_sha` if present)
2. Fetch `base…head` (or compare against `head_sha` tree) for those paths
3. Run the section-scoped rule-pack / mapped scanner on that diff or tree
4. Mark the record `corroborated` | `unverified` | `contradicted`

Phase 1: schema + `head_sha` required; corroboration status may stay `unverified`.  
Phase 2: collector marks status via minimal rule-pack / scanners (strict path).

---

## Emission contract (put in SKILL.md)

Emit **iff** the security skill is loaded and applies. When it does, the agent must:

1. Note if an insecure alternative was in play
2. State the secure alternative chosen
3. Map to one or more `rule_ids`
4. Set `head_sha` to the current PR head (and `base_sha` if known)
5. Write/update `.oep/security-influence.local.json`
6. Publish via the non-git transport

No emit when the skill did not apply. Skip local write / publish → no activation signal for that PR.

**Optional later:** join host “skill loaded” events on `repo + pr + time` as an independent exposure signal (not a model-filled field). Do not block the program on this.

---

## Transport (Option 2 — no git growth)

**Local file (never committed):**

```text
.oep/security-influence.local.json
```

- Add to `.gitignore`; CI rejects `.oep/security-influence*`
- Gitignored files are invisible to Actions on push/PR → need a bridge

**Default bridge: one PR comment** with sentinel:

```html
<!-- oep-security-influence:v1 -->
```

```json
{ ...provenance record... }
```

1. Agent creates or edits that comment (`gh pr comment` / API) — one comment per PR
2. Collector scrapes bodies matching the sentinel
3. Product repo size stays unchanged

**Alt:** POST JSON to a central metrics sink keyed by `repo + pr_number` if comment noise is a problem.

**Rejected:** committed per-session UUID files; append-only committed JSON; required human paste/checklist.

---

## Scanner matrix (clause → detector)

ROI claims must name which detector a `rule_id` should move. No binding → invalid alert correlation.

| Skill section | Example `rule_id`s | Primary scan | Secondary |
| --- | --- | --- | --- |
| Secrets / no ENV / no logged creds | `secrets.no-env`, `secrets.no-log-creds` | Gitleaks | CodeQL hardcoded creds; Trivy config |
| Deps / pin / suspicious packages | `deps.pin`, `deps.avoid-shell-out` | Dependabot / OSV / Trivy vuln | Scorecard pins |
| Dockerfile pin / non-root / no ADD | `container.pin-digest`, `container.non-root` | Trivy config (+ Dockerfile lint) | docker-bench; Scorecard |
| Compose privileged / docker.sock | `compose.no-privileged`, `compose.no-docker-sock` | Trivy on compose | Diff rule-pack |
| Helm non-root / no priv-esc / secrets | `helm.run-as-non-root`, `helm.no-templated-secrets` | Trivy on charts | kube-linter / checkov |
| Injection / unsafe deser / dynamic exec | `code.no-injection`, `code.no-dynamic-exec` | CodeQL (+ Bandit) | Semgrep |
| Authz server-side | `code.authz-server-side` | CodeQL (partial) + diff pack | Often **no scanner** → provenance is primary |
| CI / workflow hardening | `ci.pin-actions` | Scorecard + action pinning | Trivy on workflow YAML |

### Coverage confidence (2026-12-07 snapshot — re-verify at implement)

| Repo | Skill | Scanner surface | Confidence |
| --- | --- | --- | --- |
| `scenescape` | `security` | Bandit, CodeQL, Dependabot, docker-bench, Gitleaks, Scorecard, Trivy | High |
| `edge-ai-libraries` | `security-review` | CodeQL, Trivy config | Medium |
| `geti`, `anomalib` | none (controls) | CodeQL / Scorecard / Trivy / secret-scan | Control only |
| Most `*-ai-suite` with skill | yes | Little/no matching workflows | **Activation-only** until scanners exist |
| `dlstreamer`, `retail-ai-suite`, etc. | none / partial | Varies | Control or invalid for alert ROI |

**Rule:** No mapped scanner in repo `R` → report activation/`rule_id` only; do not use alert rates for that clause.

---

## Metrics

### Primary (from provenance)

| KPI | Definition |
| --- | --- |
| Activation rate | PRs with a harvested influence record / security-sensitive PRs |
| Rule histogram | `rule_ids` counts per repo per month |
| Secure-delta landed | Merged PRs whose record is **corroborated** (not narrative-only) |
| ROI proxy | \(\sum \mathrm{severity}(\mathrm{rule\_ids})\) over **corroborated** merged records (optional: normalize by sessions/tokens) |

Security-sensitive PRs = automatic path classification (Dockerfile/Compose/Helm, auth/crypto, workflows, lockfiles, parsers, …). No human tagging. Untagged / no-record sensitive PRs lower activation rate (correct).

### Corroboration (correlation; section-scoped)

| KPI | Definition |
| --- | --- |
| Section-scoped new finding rate | New findings mapped to a skill clause, per sensitive PR or KLOC |
| Before/after skill intro | Same KPI around `T_skill` |
| Diff-in-diff vs controls | Repos without skill, comparable scanners |

Do **not** roll all Trivy CVEs into skill ROI. Prefer config/misconfig and clause-mapped rules.

### Denominators

- Security-sensitive PR rate
- Scanner coverage set at each time `T`
- Skill present? name? `skill_since`?

---

## Release postmortem (offline; no developer work)

For each repo `R` and release tag `T_i` (plus skill-intro `T_skill`):

1. **Inventory** — skill presence/name/pin; scanners that existed *at that tag*
2. **Pinned replay** — checkout `T_i`; run clause-mapped tools at pinned versions; store SARIF per `(R, T_i, scanner)`
3. **Section slice** — score only matrix-mapped findings
4. **Before/after** — section-scoped density around `T_skill`
5. **Controls** — same replay on repos without the skill
6. **Confidence** — `high` | `medium` | `activation-only` | `invalid`

Open alerts on `main` are insufficient. Prefer tag replay.

---

## Scorecard row (collector output)

Monthly (or per release), one row per repo:

```text
repo
skill_present / skill_name / skill_since
scanner_coverage[]
security_sensitive_pr_rate
activation_rate
rule_id_histogram
secure_delta_merged_count
section_scoped_finding_delta (if scanners allow)
before_after_delta vs skill_since
confidence
```

---

## Implementation phases

### Phase 0 — Foundations — ~1 hour

- [ ] Freeze schema + sentinel
- [ ] Publish canonical `rule_id` list
- [ ] Confirm Option 2 transport for first pilot

### Phase 1 — Pilot Scenescape — ~1–2 days

- [ ] `.gitignore` + CI guard against committing influence files
- [ ] Update `.github/skills/security/SKILL.md` with emission + transport (`head_sha`; emit-only-when-loaded)
- [ ] Comment-upsert helper (script or documented `gh` sequence)
- [ ] Collector: scrape sentinel comments → scorecard JSON (status may be `unverified`)
- [ ] Validate on a few real security-sensitive PRs

### Phase 2 — Corroboration + Scenescape postmortem — ~1–2 days

- [ ] Collector marks `corroborated` / `contradicted` via minimal rule-pack on `base…head` for claimed `files`
- [ ] Enumerate recent tags + `T_skill`
- [ ] Pin tools; replay matrix scanners; section-scoped before/after
- [ ] Document confidence + unscanned clauses
- [ ] ROI proxy uses corroborated records only

### Phase 3 — Other skill-bearing repos — ~1 day per repo class

- [ ] Align `security-review` skills to same schema + `rule_ids`
- [ ] Enable collector per repo
- [ ] Suites without scanners: **activation-only** scorecards (add minimal scanners before claiming alert ROI)

### Phase 4 — Controls + org view — ~1–2 days

- [ ] Postmortem + scorecards for control repos
- [ ] Org dashboard: activation, rule histogram, confidence-gated corroboration
- [ ] Optional: host telemetry join when portable

---

## Done when

1. Scenescape emits PR-visible, non-git provenance on security-sensitive agent work — no new developer ritual
2. Collector produces per-repo scorecard: activation rate + `rule_id` histogram
3. Claims bind to `head_sha`; ROI prefers **corroborated** records (anti self-grade bias)
4. Clause→scanner postmortem exists for Scenescape prior releases (pinned tools + confidence label)
5. Product git history has **no** influence JSON pile-up; scanner claims section-scoped or omitted

---

## Open decisions (pick when blocking)

| Decision | Default / options | Notes |
| --- | --- | --- |
| Transport | PR comment upsert vs central sink | Sink if comment noise hurts |
| ROI severity weights | Critical/High/Medium/Low → numbers | Keep stable across repos |
| Path classifier | Shared regex/path ruleset next to collector | Deterministic + documented |
| Skill names | Keep `security` vs `security-review` | Schema `skill` field carries the name |
| Host telemetry | Defer | Optional join only; not a schema `activated` field |
| Corroboration timing | Light in Phase 1; strict in Phase 2 | Default: do not block pilot on full diff grader |

---

## References

- `.github/skills/security/SKILL.md`
- `.github/copilot-instructions.md` (security sections)
- Offline A/B harness (out of primary scope): `open-edge-platform/skills` `tools/run_multi_cli_eval.py`
- Catalog attestation (not decision provenance): `architecture/decisions/003-skills-attestation.md`
