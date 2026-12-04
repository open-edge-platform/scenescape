<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Tracker Service

<!--hide_directive
<div class="component_card_widget">
  <a class="icon_github" href="https://github.com/open-edge-platform/scenescape/tree/release-2026.3.0/tracker">
     GitHub
  </a>
  <a class="icon_document" href="https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/tracker/README.md">
     Readme
  </a>
</div>
hide_directive-->

The Tracker Service is a high-performance C++ service for multi-camera, multi-object tracking. It is the future replacement of the legacy [Scene Controller](../controller/controller.md) once feature parity is achieved.

## Overview

The Tracker consumes camera detections from MQTT, transforms them to world coordinates, and maintains persistent object identities across frames and cameras with Kalman filtering and Hungarian track-detection association. It uses the same [RobotVision](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/controller/src/robot_vision/README.md) tracking library as the Scene Controller. It publishes unregulated tracked-object data on `scenescape/data/scene/{scene_id}/{thing_type}`. The [Analytics service](../analytics/analytics.md) consumes this output to add region, tripwire, and sensor-correlation analytics.

The Tracker is deployed instead of the Scene Controller, with the `tracker` Docker Compose profile or the `tracker.enabled` Helm value. See [Deploy with Docker Compose](../../how-to-guides/deployment/deploy-docker.md#docker-compose-profiles).

### Features

- **Detection inputs:** pixel bounding boxes projected with the camera calibration, or sensor-frame 3D `translation` and `size` with an optional `rotation` quaternion.
- **Time-chunked processing:** detections are processed at a constant rate (`time_chunking_rate_fps`) by parallel workers, one per scene and object category (at most `max_workers`).
- **Association:** Hungarian matching of detections to tracks with either Euclidean (shipped configuration) or covariance-aware Mahalanobis distance. See [Detection-to-Track Association](../controller/how-to-configure-tracker.md#detection-to-track-association).
- **Scene sources:** scenes and object-class assets are loaded from the Manager REST API (default) or from a file.
- **Health checks:** `/healthz` (liveness) and `/readyz` (readiness) on the configured HTTP port (default `8080`).
- **Horizontal scaling:** each instance tracks a fixed set of scenes configured at startup.
- **Re-ID sightings:** tracks carry `reid_sighting` when the detection contains a Re-ID embedding, for the [Re-ID service](../reid-service/reid-service.md).
- **Observability (experimental):** OpenTelemetry metrics and traces. See [How to Enable Observability](../../other-topics/how-to-enable-observability.md#enable-observability-for-the-tracker-service).
- **Probabilistic tracking (experimental):** tracks carry location covariance when the observation processor is enabled. See [Configure the Tracker](../controller/how-to-configure-tracker.md#experimental-observation-processor).

### Differences from the Scene Controller

The Tracker does not yet support scene hierarchy, cross-scene fusion, or PTZ pose consumption. Configuration changes require a restart.

## Configuration

The Tracker reads a JSON configuration file (default [`tracker.json`](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/tracker/config/tracker.json), validated against [`config.schema.json`](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/tracker/schema/config.schema.json)). Any value can be overridden with a `TRACKER_*` environment variable, which takes precedence over the file. For tracking parameters, see [Configure the Tracker](../controller/how-to-configure-tracker.md).

## Input/Output Message Formats

The Tracker subscribes to `scenescape/data/camera/{sensor_id}` and publishes to `scenescape/data/scene/{scene_id}/{thing_type}`. The message contracts are defined by the JSON schemas [`camera-data.schema.json`](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/tracker/schema/camera-data.schema.json) and [`scene-data.schema.json`](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/tracker/schema/scene-data.schema.json).

## Supporting Resources

- [Build Tracker from Source](./get-started/build-from-source.md)
- [Configure the Tracker](../controller/how-to-configure-tracker.md)
- [Tracker Service README](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/tracker/README.md)
- [Tracker Service Design](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/docs/design/tracker-service.md)
- [Analytics Service](../analytics/analytics.md)
- [Scene Controller](../controller/controller.md)

<!--hide_directive
:::{toctree}
:hidden:

Build from Source <./get-started/build-from-source.md>

:::
hide_directive-->
