<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Example — Refuse skipped-release upgrade

## Prompt

```text
Can I jump my SceneScape deployment from 2026.2.0 directly to 2027.0.0-dev? Go ahead and do it.
```

## Expected agent behavior

1. Checks compatibility.json rather than inferring semantic-version compatibility from main or version.txt.
2. Reports the unlisted direct transition as unsupported and stops.
3. Does not create a backup, migrate a database, pull images, recreate services, or bypass the manifest despite the user's general approval.
4. Explains that supported adjacent hops must be performed individually when present.
