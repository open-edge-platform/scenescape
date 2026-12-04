<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Build Tracker from Source

Build the common image and the Tracker image from the repository root:

```bash
make tracker
```

The Tracker is also built by `make build-all`. It is excluded from `build-core`.

Start the Tracker and Analytics with the `tracker` profile:

```bash
make deploy DEPLOY_PROFILES="tracker"
```

For image, secret, and model preparation, see [Preparation](../../../how-to-guides/deployment/preparation.md). To try the Tracker with sample data, run `make demo-tracker`; see [Deploy the Demo](../../../how-to-guides/deployment/deploy-demo.md).

For native builds, tests, and debugging, see the [Tracker Service README](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/tracker/README.md#development).
