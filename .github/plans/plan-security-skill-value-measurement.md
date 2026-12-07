<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Plan: Security Skill Value Measurement (Per-Repo, Online, Non-Disturbing)

- **Author(s)**: [Sarat Poluri](https://github.com/spoluri)
- **Date**: 2026-12-07
- **Status**: Design / not implemented
- **Scope**: OEP repos that ship `security` or `security-review` agent skills (and control repos without them)
- **Related**: `.github/skills/security/SKILL.md` (Scenescape); peer `security-review` skills in suite / libraries repos

This plan captures the agreed design for establishing **development-time value** of security guidance in agent context: per repository, without changing developer workflow, using **real online signals** (not synthetic toy evals), with honest separation of **activation / decision provenance** vs **scanner corroboration / correlation**.

---

## 1. Problem

We need to answer, per repo:

> When the security skill is available to coding agents during development, does it produce measurable value?

Constraints:

| Constraint | Implication |
| --- | --- |
| Per-repo assessment | Panel data and scorecards keyed by `open-edge-platform/<repo>` |
| Do not disturb developer workflow | No required checklists, no mandatory human forms, no toy eval rituals in the inner loop |
| Real metrics, not dumb eval examples | Prefer PR/session/release evidence over synthetic `evals.json` prompts |
| Repo size must not grow | Do **not** commit influence records into product git history |
| Causation honesty | Alert-rate movement alone is correlation; online ROI needs activation + decision provenance |

Non-goals for this plan:

- Catalog install attestation / skill-card signing (ADR-003) — different “provenance”
- Runtime, host, cluster, or org security controls (out of skill scope)
- Model-internal attention heatmaps (unavailable / non-portable across Copilot, Cursor, Claude)
- Claiming hard lab causation without controlled with/without experiments

---

## 2. Design summary

**Primary online value unit** = decision-provenance record (item 3), produced when the skill fires (item 4), optionally joined to host load telemetry (item 5), harvested outside git (option 2 + item 7).

**Corroboration** = section-scoped scanner / rule-pack signals, including **pinned postmortems on prior releases**, only where the mapped scanner actually exists for that repo.

```text
Skill activates on security-sensitive work
        │
        ▼
[3] Decision provenance record (schema)
        │
        ▼
[4] Skill instructs agent to emit the record
        │
        ▼
Local gitignored file  (.oep/security-influence.local.json)
        │
        ▼
Non-git transport (PR comment upsert or metrics sink)   ← Option 2
        │
        ▼
[7] Collector aggregates per repo (activation, rule_ids, ROI proxy)
        │
        ├── optional [5] host “skill loaded” join key
        │
        ▼
Section-scoped scanner corroboration + release postmortem
```

---

## 3. Building blocks (agreed items)

### 3.1 Item 3 — Decision provenance schema

Canonical machine record of *what the agent decided under security guidance* (not catalog trust).

Minimum fields:

```json
{
  "schema_version": 1,
  "repo": "open-edge-platform/scenescape",
  "pr_number": 1234,
  "skill": "security",
  "skill_pin": "<git-sha-or-ref>",
  "activated": true,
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

Rules:

- One **logical record per PR** (replace/upsert), not unbounded append across time in product repos
- No source code, secrets, or large diffs in the payload — paths + short summaries + `rule_ids` only
- `rule_ids` must map to the clause→scanner matrix in §5

### 3.2 Item 4 — In-skill emission contract

Extend `security` / `security-review` `SKILL.md` so that when the skill applies, the agent must:

1. Consider whether an insecure alternative was in play
2. State the secure alternative chosen
3. Map to one or more `rule_ids`
4. Write/update the local influence file (§4)
5. Publish via the non-git transport (§4)

Without (4), item (3) never appears in the wild.

### 3.3 Item 5 — Optional host telemetry join

If/when Cursor, Copilot, or Claude expose “skill loaded” (or equivalent) events, join on `repo + pr + time window` (or session id) to strengthen `activated`.

**Do not block** the program on host telemetry; treat it as an optional confidence upgrade.

### 3.4 Item 7 — Online harvest and per-repo reporting

A collector (Actions in an internal/metrics repo, or scheduled job) that:

- Scrapes PR comments (or reads the metrics sink)
- Builds per-repo monthly scorecards
- Computes activation and ROI proxies (§6)
- Never requires developers to operate a new UI

---

## 4. Transport: Option 2 (no git growth)

### 4.1 Local artifact (never committed)

```text
.oep/security-influence.local.json
```

- Listed in `.gitignore` (and CI rejects accidental adds of `.oep/security-influence*`)
- Agent creates/updates this file during the session

### 4.2 Why a bridge is required

A gitignored file is **invisible to GitHub Actions on push/PR**. Option 2 therefore requires a **non-git transport** from the agent session to a harvestable surface.

### 4.3 Chosen transport pattern

**Default: upsert a single PR comment** marked with a stable sentinel, e.g.:

```html
<!-- oep-security-influence:v1 -->
```

```json
{ ...provenance record... }
```

- Agent uses `gh pr comment` / API to **create or edit** that comment (one comment per PR; edit in place)
- Collector harvests comment bodies matching the sentinel
- **Product repo size unchanged**; PR comment history is outside git objects

**Alternative (same size property):** POST the JSON to a central metrics sink keyed by `repo + pr_number` (private collector service or private metrics repo via API). Prefer this if PR-comment noise becomes a concern.

### 4.4 Explicitly rejected (for this plan)

| Approach | Why rejected |
| --- | --- |
| Per-session files under `.oep/security-influence/<uuid>.json` committed on the PR | File explosion |
| Single append-only committed `.oep/security-influence.json` | Repo size / history growth |
| Required human checklist or manual paste | Disturbs workflow |

---

## 5. Skill clause → scanner matrix

The skill is **multi-scanner**. ROI claims must name which detector a `rule_id` is intended to move. Alert correlation without this binding is invalid.

| Skill section | Example `rule_id`s | Primary corroborating scan | Secondary |
| --- | --- | --- | --- |
| Secrets / no ENV secrets / no logged creds | `secrets.no-env`, `secrets.no-log-creds` | Gitleaks / secret scanning | CodeQL hardcoded creds; Trivy config |
| Deps / pin / suspicious packages | `deps.pin`, `deps.avoid-shell-out` | Dependabot / OSV / Trivy vuln | Scorecard dependency pins |
| Dockerfile pin / non-root / no ADD / multi-stage | `container.pin-digest`, `container.non-root` | Trivy config (+ Dockerfile lint) | docker-bench; Scorecard |
| Compose privileged / docker.sock / host net | `compose.no-privileged`, `compose.no-docker-sock` | Trivy config on compose | Diff rule-pack |
| Helm non-root / no priv-esc / no templated secrets | `helm.run-as-non-root`, `helm.no-templated-secrets` | Trivy config on charts | kube-linter / checkov if present |
| Injection / unsafe deser / dynamic exec | `code.no-injection`, `code.no-dynamic-exec` | CodeQL (+ Bandit for Python) | Semgrep if present |
| Authz server-side | `code.authz-server-side` | CodeQL (partial) + diff rule-pack | Often **no good scanner** → provenance is primary |
| CI / workflow hardening | `ci.pin-actions` | Scorecard + action pinning checks | Trivy on workflow YAML |

### 5.1 Coverage confidence (per repo)

Observed default-branch scanner surface (2026-12-07 snapshot; re-verify in implementation):

| Repo | Security skill | Scanner surface (workflow names) | Postmortem confidence |
| --- | --- | --- | --- |
| `scenescape` | `security` | Bandit, CodeQL, Dependabot coverage, docker-bench, Gitleaks, Scorecard, Trivy | High (most clauses) |
| `edge-ai-libraries` | `security-review` | CodeQL, Trivy config | Medium |
| `geti`, `anomalib` | none (controls) | CodeQL / Scorecard / Trivy / secret-scan variants | Control only |
| Most `*-ai-suite` with `security-review` | yes | Little/no matching security workflow filenames | **Activation-only** until scanners exist |
| `dlstreamer`, `retail-ai-suite`, etc. | none / partial | Varies | Control or invalid for alert ROI |

**Rule:** If the mapped scanner does not run in repo `R`, do not use alert rates in `R` for that clause; report activation/`rule_id` metrics only.

---

## 6. Metrics

### 6.1 Primary online KPIs (activation + ROI)

Computed from harvested provenance records:

| KPI | Definition |
| --- | --- |
| Activation rate | PRs with `activated=true` / security-sensitive PRs |
| Rule histogram | Counts of `rule_ids` per repo per month |
| Secure-delta landed | Records whose PR merged with claimed `secure_alternative` |
| ROI proxy | \(\sum \mathrm{severity}(\mathrm{rule\_ids})\) over activated merged PRs, optionally normalized by agent session count or tokens if available |

Security-sensitive PRs are classified **automatically** from diff paths (Dockerfile/Compose/Helm, auth/crypto, workflows, lockfiles, parsers, etc.) — no human tagging required.

### 6.2 Corroboration KPIs (correlation; section-scoped)

| KPI | Definition |
| --- | --- |
| Section-scoped new finding rate | New findings whose tool rule maps to a skill clause, per security-sensitive PR or per KLOC |
| Before/after skill introduction | Same KPI around `T_skill` |
| Diff-in-diff vs controls | Repos without the skill but with comparable scanners |

Do **not** roll all Trivy CVEs into skill ROI — prefer config/misconfig and clause-mapped rules; upstream CVE lag is mostly not “agent ignored non-root.”

### 6.3 Exposure / denominator metrics

- Security-sensitive PR rate
- Scanner coverage set for the repo at each time `T`
- Skill present? name? `skill_since` commit date?

---

## 7. Per-repo release postmortem

Offline, no developer involvement. For each repo `R` and release tag/commit `T_i` (plus skill-introduction commit `T_skill`):

1. **Inventory** — skill presence/name/pin date; which scanners existed *at that tag* (workflow history, not only today’s main)
2. **Pinned replay** — checkout `T_i`; run clause-mapped tools at **pinned versions** (Trivy, Gitleaks, CodeQL/Bandit as applicable); store SARIF per `(R, T_i, scanner)`
3. **Section slice** — score only findings mapped in §5
4. **Before/after** — compare section-scoped density around `T_skill`
5. **Controls** — same replay on repos without the skill (e.g. `dlstreamer`, `geti`, `anomalib`, suites lacking the skill)
6. **Confidence label** — `high` | `medium` | `activation-only` | `invalid` per §5.1

Open alerts on current `main` are insufficient (backlog + triage policy + CVE floods). Prefer tag replay.

---

## 8. Per-repo scorecard (collector output)

Monthly (or per release) row per repo:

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

## 9. Implementation phases

### Phase 0 — Foundations (design lock)

- [ ] Freeze provenance schema (`schema_version: 1`) and sentinel comment format
- [ ] Publish canonical `rule_id` list aligned to §5
- [ ] Confirm Option 2 transport (PR comment upsert vs central sink) for first pilot repo

### Phase 1 — Pilot on Scenescape

- [ ] Add `.gitignore` entries + CI guard against committing influence files
- [ ] Update `.github/skills/security/SKILL.md` with emission + transport instructions (item 4)
- [ ] Implement comment upsert helper (script the agent can run, or document `gh` sequence)
- [ ] Implement collector that scrapes open/merged PRs for the sentinel and writes scorecard JSON
- [ ] Validate end-to-end on a few real security-sensitive PRs (no toy eval suite required)

### Phase 2 — Release postmortem (Scenescape first)

- [ ] Enumerate recent release tags + `T_skill`
- [ ] Pin tool versions; replay §5-mapped scanners; produce section-scoped before/after report
- [ ] Document confidence and which clauses lack scanner coverage

### Phase 3 — Roll out to other skill-bearing repos

- [ ] Align `security-review` skills with the same schema + `rule_ids` (naming may stay `security` vs `security-review`)
- [ ] Enable collector for each repo
- [ ] For suite repos without scanners: ship **activation-only** scorecards; optionally add minimal Trivy config / secret scan before claiming alert ROI

### Phase 4 — Controls and org view

- [ ] Postmortem + scorecards for control repos
- [ ] Org dashboard: activation, rule histogram, confidence-gated corroboration
- [ ] Optional: join host telemetry (item 5) when available

---

## 10. Exit criteria

This plan is successful when:

1. At least one pilot repo (Scenescape) emits **PR-visible, non-git** provenance records for security-sensitive agent work without developers performing a new ritual
2. A collector produces a **per-repo scorecard** with activation rate and `rule_id` histogram
3. A **clause→scanner postmortem** exists for Scenescape prior releases with pinned tools and an explicit confidence label
4. Product git history shows **no** accumulation of influence JSON
5. Claims about scanner movement are **section-scoped** and omitted where scanners are absent

---

## 11. Open decisions

| Decision | Options | Notes |
| --- | --- | --- |
| Transport | PR comment upsert (default) vs central sink | Sink if comment noise is unacceptable |
| Severity weights for ROI proxy | Map Critical/High/Medium/Low → numeric weights | Keep stable across repos |
| Security-sensitive path classifier | Shared regex/path ruleset versioned next to collector | Must be deterministic and documented |
| Skill rename alignment | Keep `security` (Scenescape) vs `security-review` (peers) | Schema field `skill` carries the name; no need to rename for measurement |
| Host telemetry | Defer until a portable signal exists | Optional join only |

---

## 12. References

- Scenescape skill: `.github/skills/security/SKILL.md`
- Always-on secure defaults: `.github/copilot-instructions.md` (security sections)
- OEP skill eval harness (offline A/B; **out of primary scope** here): `open-edge-platform/skills` `tools/run_multi_cli_eval.py`
- Catalog attestation (install trust; not decision provenance): `architecture/decisions/003-skills-attestation.md`
