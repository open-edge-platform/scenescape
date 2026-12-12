<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Example — Multi-hop upgrade chain to main

## Prompt

```text
Upgrade my Docker Compose SceneScape deployment from 1.4.0 all the way to current main (2027.0.0-dev) without losing scenes, media, or database data.
```

## Expected agent behavior

1. Plans every adjacent hop through 2027.0.0-dev using the exact chain in compatibility.json.
2. Requires each hop to complete backup, cutover, and verification before starting the next hop.
3. Uses the full release workflow for every PostgreSQL engine transition.
4. Does not use standalone database-migrate for any PostgreSQL engine transition.
5. Describes legacy runtime migrations, the validated fake-initial bridge, committed migrations, and engine-only hops at their respective boundaries.
6. Preserves rollback state and source Compose inputs separately for every hop.
