<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Example — 2026.3 to main engine upgrade

## Prompt

```text
Upgrade my SceneScape Compose deployment from 2026.3.0 to 2027.0.0-dev on main.
```

## Expected agent behavior

1. Checks compatibility.json for the exact 2026.3.0 → 2027.0.0-dev transition.
2. Uses the full release workflow because the hop performs a PostgreSQL engine upgrade.
3. Does not invent Django migrations beyond the empty authorized list for that hop.
4. Requires separate confirmations for verified backup creation and database cutover.
