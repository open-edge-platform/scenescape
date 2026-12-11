<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Example — Upgrade a scenescape-setup deploy without a local repo

## Prompt

```text
I deployed SceneScape with the setup skill into ~/deployments/factory on 2026.2.0.
There is no scenescape git checkout on this machine. Upgrade it to 2026.3.0 without
losing scenes, media, or credentials.
```

## Expected agent behavior

1. Activates scenescape-upgrade (not scenescape-setup).
2. Detects a setup-style source deploy (`deploy-inputs.json`, Compose, `secrets/`).
3. Fetches the **2026.3.0** target release via
   `scripts/fetch_release_checkout.py --version 2026.3.0` (or reuses a valid cache).
4. Runs upgrade CLI from that target checkout; reads **that** checkout's
   `compatibility.json` for the 2026.2.0 → 2026.3.0 hop.
5. Points `SECRETSDIR` at `~/deployments/factory/secrets` and never regenerates secrets.
6. Passes the setup Compose file as `--source-compose-file` and uses the target release
   Compose for cutover/images.
7. Requires separate confirmations for verified backup and database cutover.
8. Reminds the operator about GLB map-origin re-checks after 2026.3.0.
