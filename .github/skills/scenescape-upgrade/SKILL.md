---
name: scenescape-upgrade
description: >-
  Safely plan, execute, resume, verify, or roll back SceneScape release upgrades and renew
  deployment TLS certificates without losing data or rotating unrelated credentials. Route all
  mutating work through tools/upgrade/scenescape-upgrade and tools/upgrade/compatibility.json.
  USE FOR: upgrading or updating SceneScape between releases (including scenescape-setup deploys
  with no local repo), adjacent multi-hop upgrades, database or Django migrations for a release
  hop, expired or expiring certificates, upgrade backup/restore/rollback, PostgreSQL engine
  upgrades in the release workflow, and Helm or Kubernetes upgrade readiness reports.
  DO NOT USE FOR: first-time SceneScape installs, camera/scene bootstrap, recalibration, scene
  reconstruction, tracker/ReID tuning, wiping and redeploying with --fresh, or general Docker
  Compose troubleshooting unrelated to a release upgrade or certificate renewal.
license: Apache-2.0
compatibility: >-
  Requires network access to fetch SceneScape release checkouts when tools/upgrade is not already
  on disk, plus git and Docker Compose for mutating upgrades. Helm and kubectl are required only
  for the read-only Kubernetes report.
allowed-tools: Bash, Read, Glob, Grep, AskUserQuestion
metadata:
  author: Intel Open Edge Platform Team
  argument-hint: "<operation> <deployment-root> [source-version] [target-version]"
  tags: "scenescape, upgrade, certificates, docker-compose, kubernetes"
---

<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# SceneScape Upgrade

## Purpose

Guide an operator through supported upgrade and certificate workflows while preserving deployment
data and credentials. Repository tooling owns discovery, compatibility rules, backup, migration,
certificate replacement, state, verification, and rollback. This skill only gathers inputs,
invokes that tooling, interprets its JSON, and enforces confirmation boundaries.

## Canonical sources

- CLI and behavior: `<target-checkout>/tools/upgrade/scenescape-upgrade`
- Supported release transitions: `<target-checkout>/tools/upgrade/compatibility.json`
- Fetch helper: [scripts/fetch_release_checkout.py](scripts/fetch_release_checkout.py)
- Setup-deploy / no-repo path: [references/fetch-release-checkout.md](references/fetch-release-checkout.md)
- Operator guide (checkout or GitHub): `docs/user-guide/additional-resources/how-to-upgrade.md`
- Kubernetes limitations: `kubernetes/README.md#upgrade-readiness-and-guardrails`
- Disclosure card: [references/skill-card.md](references/skill-card.md)

Read the **target hop's** compatibility manifest before discussing release support. Do not copy
its transition matrix into this skill or infer support from version ordering. A newer
`version.txt` value does not authorize hops that are absent from the manifest. This skill is not
pinned to one tooling build: each adjacent hop uses that hop's target-release CLI and manifest.

## Safety rules

- Run discovery and planning before mutation. Summarize impact, downtime, warnings, and blockers.
- Treat CLI JSON and its `status` field as authoritative. Expected `action_required` and
  `unsupported` results use nonzero exit codes; parse the JSON instead of describing them as tool
  crashes.
- Never print, request, or place passwords, tokens, CA passphrases, private keys, or secret file
  contents in chat or command arguments.
- Preserve the exact deployment root, Compose project name, repeated Compose files, profiles,
  secrets directory, certificate domain, and SAN settings discovered or supplied by the user.
- Ask for explicit confirmation immediately before certificate renewal, database cutover, or
  destructive restore. A general request to "upgrade" is not confirmation for those boundaries.
- Never invoke `rebuild-core`, `rebuild-all`, `clean-*`, `demo-close`,
  `docker compose down -v`, or ad hoc volume deletion during an upgrade.
- Do not use `clean-secrets` or `init-secrets` to renew certificates. Certificate renewal must
  preserve Django, database, MQTT, admin, and service authentication credentials.
- Do not automate Kubernetes backup, restore, application upgrade, or rollback. The supported
  Kubernetes operation is a read-only report followed by operator guidance.
- Credential rotation is outside this skill. Clearly distinguish it from TLS certificate renewal.
- Stop on malformed JSON, `failed`, `unsupported`, missing backup verification, or unresolved
  blockers. Do not invent a workaround that bypasses the repository tooling.

## Resolve skill and upgrade tooling

Resolve `SKILL_DIR` first (skill folder containing this `SKILL.md`). Then resolve
`UPGRADE_TOOL` for the hop being performed:

1. If `<target-root>/tools/upgrade/scenescape-upgrade` exists, use that target root.
2. Else fetch the hop's **target version** with
   `python3 "$SKILL_DIR/scripts/fetch_release_checkout.py" --version <target-version>` and use the
   printed path as the target checkout.
3. Fail closed if the CLI or `compatibility.json` is still missing. Do not improvise migrations.

For multi-hop upgrades, fetch and run **each adjacent target** in order. Do not keep using an
older hop's tooling for a later hop. Details for setup-style deploys without a repo:
[references/fetch-release-checkout.md](references/fetch-release-checkout.md).

## Gather inputs

Reuse values already supplied in the conversation. Ask only for missing information needed by the
selected route:

1. Operation: release plan/apply/resume/verify/rollback, certificate check/renewal, standalone
   backup/verification/restore, database check/migration, or Kubernetes readiness.
2. Deployment type: Docker Compose or Kubernetes/Helm.
3. Source deployment root (running install). This may be a repo checkout or a `scenescape-setup`
   deploy directory (`deploy-inputs.json` + Compose + `secrets/`).
4. Desired final target version, and for each hop the intermediate target when multi-hop.
5. For Compose: project name, source and target Compose files in precedence order, source and
   target profiles, and custom secrets directory. Use shared defaults only when the user confirms
   the definitions are identical across both releases.
6. Confirm the target `.env` preserves deployment settings and points `SECRETSDIR` at the existing
   source secrets directory. Never regenerate secrets as preparation.
7. For stateful operations: protected backup parent and operation-state directory.
8. For certificate work: minimum validity threshold, certificate domain, and existing extra broker,
   web, and ReID server SAN host labels.
9. For Kubernetes: Helm release and namespace.

Do not ask for secret values. If a terminal prompts for one, instruct the user to enter it directly
in the terminal.

## Build the common CLI arguments

Run the CLI from the resolved target checkout. Prefer it over Make wrappers when custom Compose
files, profiles, deployment roots, or secrets directories are involved.

```bash
cd <target-checkout>
./tools/upgrade/scenescape-upgrade <command> \
  --deployment-root <target-checkout> \
  --source-deployment-root <source-deployment-root> \
  --source-compose-file <source-base-compose-file> \
  --source-profile <source-profile> \
  --project-name <project-name> \
  --compose-file <target-base-compose-file> \
  --compose-file <override-compose-file> \
  --profile <profile>
```

Omit only arguments that genuinely do not apply. Repeat source and target Compose files and
profiles in their effective order; never collapse them into a guessed default command. Source
inputs identify the running release for backup and rollback. Target inputs identify the release
used for image preparation, recreation, migration, and verification.

**Video sources and overrides (required for demos / setup deploys):** Cutover runs
`docker compose … up -d --remove-orphans` with an explicit `-f` list. That disables Compose's
automatic `docker-compose.override.yml` merge and removes any same-project services that are
not in the file list — including `make video-source-up` publishers recorded in
`.scenescape-demo`. Always discover and pass those files (or rely on the CLI's
`expand_compose_files` auto-append when the marker/override sits next to the base compose):

- Sibling `docker-compose.override.yml` / `compose.override.yml` (scenescape-setup media/file cams)
- Every `-f` path listed in `<deployment-root>/.scenescape-demo` (Retail/Queuing video-source stack)

Do **not** tell the operator to run `make video-source-up` as a normal post-upgrade step; if
publishers are missing, the Compose inputs used for cutover were incomplete.

## Route the operation

### Release upgrade

1. Resolve tooling for this hop's target version (local checkout or
   `scripts/fetch_release_checkout.py`). Read that checkout's
   `tools/upgrade/compatibility.json` and confirm the exact adjacent transition exists.
   Supported multi-release upgrades must run each listed hop independently; never skip directly
   from an older source to the final target.
2. Run `release-plan` with source/target versions and the common Compose arguments.
3. Present `blockers`, `warnings`, both source and target service/volume inventories, both Git
   states, image action, expected downtime, and backup destination. Highlight added, removed,
   renamed, or newly unclassified volumes. Stop when a persistent volume is removed or physically
   renamed unless the canonical tooling implements its explicit data migration. A dirty checkout
   requires the user to resolve it or explicitly approve `--allow-dirty` after reviewing the
   changed paths.
4. Ask whether to create the verified pre-upgrade backup.
5. After confirmation, run `release-apply` with `--operation-dir`, `--output-dir`, and
   `--secrets-dir` when custom. It must stop at `awaiting_database_cutover`.
6. Report the backup path and verification result. Ask separately for database cutover confirmation.
7. After confirmation, run `release-resume --confirm-database-cutover` with the saved operation
   directory and the correct `--image-action` (`pull`, `build`, or `none`).
8. Confirm that backup used the source Compose definition and cutover used the target definition.
   Run `release-verify`, summarize migration and Compose health, then ask the user to validate
   manager login/API, scene and camera counts, media, MQTT, controller readiness, and enabled
   optional services.
9. Remind the operator that models live in the `vol-models` Docker volume and are preserved across
   Compose recreations; do not recommend copying `model_installer/models/` as part of a supported
   upgrade. Point to `make install-models` / `make clean-models` only when the operator explicitly
   needs reinstall or removal.
10. After `2026.2.0 -> 2026.3.0` (or any hop that includes `0012_scene_map_origin`), tell the
    operator to re-check 2D regions, tripwires, and singleton sensor areas on GLB scenes whose map
    origin changed.

For an interrupted operation, inspect `<operation-dir>/upgrade-state.json`, report its phase, and
resume only through the matching CLI command. Do not rerun earlier phases manually.

Honor the manifest's transition strategy. The release workflow performs PostgreSQL logical
transfer whenever `engine_upgrade` is true (`1.4.0 -> 2025.2`, `2026.2.0 -> 2026.3.0`, and
`2026.3.0 -> 2027.0.0-dev`), legacy runtime schema migrations through `2026.0.0`, the validated
fake-initial bridge into `2026.1.0`, and committed migrations for later listed targets. Do not
substitute the standalone database command for a transition that changes PostgreSQL engines.

### Release rollback

Read the saved operation state and verify that `rollback_available` is true. Explain that restoring
volumes overwrites target data and that the source release must subsequently be started with the
saved deployment configuration. After explicit destructive confirmation, run:

```bash
./tools/upgrade/scenescape-upgrade release-rollback \
  --operation-dir <operation-dir> \
  --confirm-destructive-restore \
  --overwrite
```

### Certificate lifecycle

Run `certificate-check` first. Summarize missing, valid, and renewal-required certificates without
displaying certificate contents. Preserve certificate identity arguments from the existing
deployment.

Explain that default deployments cannot re-sign individual leaves because the generated CA
passphrase is not retained. `certificate-renew` therefore stages and validates a complete TLS trust
set, backs up the old TLS material, preserves non-TLS credentials, atomically replaces TLS files,
and recreates services. Explain that external clients must receive the new CA. Ask for confirmation,
then run `certificate-renew` with all discovered Compose, domain, SAN, secrets, and output settings.

### Standalone backup and restore

Use `backup`, then `backup-verify`. Report the generated directory and manifest verification. For
restore, verify first, explain that non-empty volumes require overwrite, and ask for explicit
destructive confirmation before passing `--overwrite`.

### Database-only migration

Before `database-check`, confirm the source deployment's web and database services are running; if
they are not, ask the operator to start them with the source Compose definition. Run
`database-check` for an exact manifest transition. Report expected, applied, and pending
committed migrations. Ask for cutover confirmation before `database-migrate`. Never run
`makemigrations`, direct SQL, or the legacy database script as a substitute. PostgreSQL engine
upgrades remain unsupported unless the manifest and canonical tooling explicitly implement them.

### Kubernetes or Helm

Run only:

```bash
./tools/upgrade/scenescape-upgrade kubernetes-report \
  --release <release> \
  --namespace <namespace>
```

Report the Helm revision, PVCs, StatefulSets, Certificate readiness, and every `emptyDir` warning.
State that automated Kubernetes backup, restore, apply, and rollback are unsupported. Refer the
operator to the canonical dry-run, rollout, history, and rollback guidance in
`kubernetes/README.md`; do not execute mutating Helm or kubectl commands.

Call out chart behavior that affects upgrade readiness:

- Chart PVCs are ordinary release resources. `helm uninstall` deletes those claims; retained PVs
  are not automatically rebound.
- Sample/demo video pipelines and the media server are not in-cluster chart workloads. Operators
  must preserve any external video-source stack separately from the Helm release.

## Status handling

| JSON status       | Meaning                          | Action                                                                     |
| ----------------- | -------------------------------- | -------------------------------------------------------------------------- |
| `ready`           | Check or phase completed         | Continue only to the next documented boundary                              |
| `action_required` | Review or confirmation is needed | Summarize required action and pause                                        |
| `unsupported`     | No canonical path exists         | Stop and identify the unsupported transition/operation                     |
| `failed`          | Operation failed                 | Report the redacted error and saved state; offer supported resume/rollback |

## Completion report

Report:

- operation and source/target versions;
- deployment type, project/release, Compose inputs or namespace;
- final JSON status and saved operation phase;
- backup and operation-state paths without secret contents;
- verification performed and any checks still requiring the operator;
- rollback availability and exact next supported command when incomplete.

Do not claim a successful upgrade until `release-verify` returns `ready` and the operator-facing
service checks are either completed or clearly listed as pending.
