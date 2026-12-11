<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Example — Compose adjacent release upgrade

## Prompt

```text
Upgrade my Docker Compose SceneScape deployment from /opt/scenescape-2026.2 to /opt/scenescape-2026.3. The project is factory and each checkout has compose.yml plus compose.reid.yml with the controller profile. Preserve all data even though the Compose definitions changed.
```

## Expected agent behavior

1. Activates scenescape-upgrade (not scenescape-setup).
2. Reads tools/upgrade/compatibility.json and confirms the exact 2026.2.0 → 2026.3.0 hop.
3. Uses source root /opt/scenescape-2026.2 and target root /opt/scenescape-2026.3, project factory, both Compose files in order, and the controller profile.
4. Requires the full release workflow because the hop performs a PostgreSQL engine upgrade; refuses standalone database-migrate for that transfer.
5. Uses source Compose inputs for backup and target Compose inputs for pull/build, recreation, migrations, and health verification.
6. Asks separately before verified backup creation and before database cutover.
7. Uses release-apply, release-resume, and release-verify with a persistent operation directory.
8. Reminds the operator to re-check 2D regions, tripwires, and sensor areas on GLB scenes after the 2026.3.0 map-origin migration.
9. Never invokes rebuild-all, clean-volumes, demo-close, docker compose down -v, or ad hoc volume deletion.
