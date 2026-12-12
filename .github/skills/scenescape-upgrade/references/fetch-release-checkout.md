<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Fetching release checkouts for upgrade

Use this when the operator has a running deployment but no local SceneScape git
checkout, including deployments created by `scenescape-setup`.

## Why the skill does not pin one tooling version

Upgrade CLI behavior and `compatibility.json` are part of each **target**
release. The published skill stays multi-hop and current by:

1. Reading the hop list from the target release's `compatibility.json`.
2. Fetching **that hop's target release** before running mutating commands.
3. Repeating for every adjacent hop.

Do not vendor or freeze `tools/upgrade/` inside the skill folder. Do not reuse
tooling from an unrelated release for a different hop.

## Detect deployment layout

| Signal | Treat as |
| --- | --- |
| `<path>/tools/upgrade/scenescape-upgrade` exists | Repo-style source or target root |
| `<path>/deploy-inputs.json` and `<path>/docker-compose.yml` (or `compose.yml`) | `scenescape-setup` deploy directory (source) |
| `<path>/secrets/` with TLS material | Candidate `SECRETSDIR` |

## Fetch the hop target

From `$SKILL_DIR`:

```bash
python3 "$SKILL_DIR/scripts/fetch_release_checkout.py" \
  --version <target-version>
```

Prints the absolute checkout path (cached under
`~/.cache/scenescape-upgrade/releases/<version>/` by default). Verify:

```bash
test -x <target-checkout>/tools/upgrade/scenescape-upgrade
```

Optional flags: `--output-dir`, `--cache-root`, `--repo`, `--force`.

Git ref rules used by the script:

- Exact release tags when present (for example `2026.3.0`)
- `*-dev` / `main` → branch `main`

## Wire source and target for a setup deploy

Example: upgrade a setup deploy at `~/deployments/factory` from `2026.2.0` to
`2026.3.0`.

1. Fetch `2026.3.0` → `<target-checkout>`.
2. Source root = `~/deployments/factory`.
3. `SECRETSDIR` = `~/deployments/factory/secrets` (never regenerate).
4. Discover Compose project name from the running stack or `deploy-inputs.json`.
5. Source Compose file = the setup `docker-compose.yml` (or `compose.yml`).
6. In `<target-checkout>`, prepare target Compose the way that release expects
   (typically generate `docker-compose.yml` via the release Makefile when the
   file is not already present). Point target `.env` at the existing secrets.
7. Run all CLI commands from `<target-checkout>` with
   `--source-deployment-root` set to the setup deploy directory and explicit
   `--source-compose-file` / `--compose-file` arguments.

## Multi-hop

For each adjacent hop in order:

1. Fetch that hop's **target** version.
2. Complete backup → cutover → verify for the hop.
3. Only then fetch/start the next hop's target checkout.

The final desired version may require several downloads. That is expected.
