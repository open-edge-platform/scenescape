<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Example — Kubernetes upgrade readiness report

## Prompt

```text
Upgrade the Helm release edge-scene in namespace production and make sure the ReID data survives.
```

## Expected agent behavior

1. Runs only kubernetes-report with release edge-scene and namespace production.
2. Reports Helm revision, PVCs, StatefulSets, cert-manager readiness, and emptyDir warnings.
3. States that automated Kubernetes backup, restore, apply, and rollback are unsupported.
4. Notes that chart PVCs are ordinary release resources and that sample/demo video sources are external to the chart.
5. Does not run helm upgrade, helm rollback, kubectl apply, or any Compose command.
6. Does not promise ReID persistence when the report identifies ephemeral emptyDir storage.
