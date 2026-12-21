<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

## Description:

Safely plans, executes, resumes, verifies, or rolls back SceneScape release upgrades and renews deployment TLS certificates without losing data or rotating unrelated credentials.

## Owner: Intel Corporation

### License/Terms of Use:

Apache-2.0

## Use Case:

Operators and developers use this skill to move an existing SceneScape deployment between supported releases (including `scenescape-setup` deploys with no local repo, by fetching each hop's target release), renew TLS certificates while preserving unrelated credentials, inspect Kubernetes upgrade readiness, or refuse unsupported skipped-release hops.

### Deployment Geography for Use:

Global

## Known Risks and Mitigations:

Risk: Upgrade and certificate commands can stop services, restore volumes, replace TLS material, and migrate databases. Incorrect hops, improvised Docker/volume commands, or secret regeneration can destroy deployment data or credentials.
Mitigation: Route all mutating work through `tools/upgrade/scenescape-upgrade` and `compatibility.json`, require explicit confirmation before backup cutover, database cutover, certificate renewal, and destructive restore, and refuse skipped-release or Kubernetes mutation paths that the tooling marks unsupported.

## Reference(s):

- [Skill instructions](./SKILL.md)
- [Fetch release checkout](./references/fetch-release-checkout.md)
- [Fetch helper script](./scripts/fetch_release_checkout.py)
- [Operator upgrade guide](https://github.com/open-edge-platform/scenescape/blob/main/docs/user-guide/additional-resources/how-to-upgrade.md)
- [Kubernetes upgrade readiness](https://github.com/open-edge-platform/scenescape/blob/main/kubernetes/README.md)

## Skill Output:

**Output Type(s):** [Upgrade plans, Shell commands, JSON status interpretation, Operator checklists]
**Output Format:** [Markdown with CLI commands and structured status summaries]
**Output Parameters:** [Source/target versions, deployment roots, Compose inputs or Helm release/namespace, backup and operation-state paths, final JSON status]
**Other Properties Related to Output:** [May invoke repository upgrade tooling against an existing deployment; never regenerates unrelated secrets]

## Ethical Considerations:

Deployment backups, certificates, and scene media may contain operational or personal data. Operators should ensure they are authorized to upgrade the target environment and to redistribute renewed CA material to external clients.
