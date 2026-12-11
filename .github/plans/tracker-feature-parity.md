<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Plan: Tracker Feature Parity

- **Author(s)**: [Tomasz Dorau](https://github.com/tdorauintc)
- **Date**: 2026-12-08
- **Status**: Draft

This plan brings the Tracker service to feature parity with the Scene Controller ahead of the Controller's removal in 2027.0.

## 1. Goal and Scope

The plan covers five changes. The first four close parity gaps with the Scene Controller. The fifth moves observation processing from a remote service into the Tracker process.

### In scope

1. **PTZ support.** Use Positioning poses for PTZ cameras: gate detections with the dwell contract and project the admitted ones with the pose that admitted them. Starting point: [#2124](https://github.com/open-edge-platform/scenescape/pull/2124), which needs a rebase and a refactor.
2. **Scene hierarchy.** Consume tracks from local and remote child scenes. They are already 3D and carry IDs, so the Tracker regulates their rate, transforms them into the parent scene frame, and optionally deduplicates them against its own tracks. Not implemented yet.
3. **External agents.** Implement the full Controller [external-source contract](../../docs/user-guide/microservices/controller/data_formats.md#external-source-input-message-format): scene binding, pose cache, objects that go through tracking (`track=true`), objects with trusted identity (`track=false`), pixel detections, the platform object, and mounted cameras. Starting point: [#1984](https://github.com/open-edge-platform/scenescape/pull/1984), which covers an outdated subset.
4. **Handheld support.** Apply the per-message pose and optics of unlocked cameras as runtime overrides ([ADR 18](../../docs/adr/0018-camera-pose-provenance.md)), use the measured depth of a detection (`distance`), and pass the live camera pose on to Analytics. Reference: the Controller change [#2117](https://github.com/open-edge-platform/scenescape/pull/2117).
5. **SPP libraries integration.** SPP (Spatial Performance Primitives) are the `frustum_gaussian` and `observation_conditioning` libraries behind the Observation Processor.
   - Moving-camera support in the remote Observation Processor.
   - The C++ port of `observation_conditioning` ([#2307](https://github.com/open-edge-platform/scenescape/pull/2307)), with the interface changes requested in its review.
   - A C++ port of the processing that the Observation Processor service does around the two libraries.
   - Migration of the Tracker and robot_vision from OpenMP to oneTBB.
   - In-process use of the libraries in the Tracker, followed by removal of the remote path.

The plan also covers:

- Moving robot_vision out of the Controller source tree.
- The follow-ups of the [probabilistic tracking plan](plan-probabilistic-tracking.md) that are needed to make the probabilistic tracking pipeline the default.

### Out of scope

- Removal of the Scene Controller itself.
- Open items of the probabilistic tracking plan that are not needed to make that pipeline the default.
- Future-work items of [ADR 16](../../docs/adr/0016-unified-external-source-ingestion.md) and [ADR 18](../../docs/adr/0018-camera-pose-provenance.md). They may inform design decisions here but are not planned.
- Parity gaps outside the five changes, for example track `visibility`, which has [its own plan](tracker-analytics-parity-visibility-and-transport.md).

## 2. Assumptions

- **Controller.** The Scene Controller is removed in 2027.0. The plan adds no features to it.
- **Target and order.** All five changes target 2027.0, in this order: PTZ support, scene hierarchy, external agents and handheld support, SPP libraries integration.
- **Stretch goal.** In-process use of the SPP libraries is a stretch goal for 2027.0. It is in scope but may slip, because it improves performance only. If it slips, the work it needs slips with it (the C++ ports, the oneTBB migration, the removal of the remote path), and the Observation Processor ships as a remote service.
- **Needed either way.** Two parts are needed in 2027.0 whether or not the stretch goal is met:
  - Moving-camera support in the remote Observation Processor. The service projects with the static Manager calibration, so without it the service misplaces the detections of a camera that has moved.
  - The robot_vision move, which is tied to the Controller's removal.
- **Default pipeline.** The probabilistic tracking pipeline, which the Observation Processor feeds, becomes the default instead of the legacy pipeline if its accuracy and performance are proven on diverse datasets. Every parity feature therefore has to work on both pipelines.

## 3. Design Guardrails

### Two kinds of input

- **Observations** are sensor detections tagged with a source ID. The sensor is static, moving (a PTZ camera, for example), or mounted on an external agent such as a robot or a drone. An observation is a 2D bounding box, or a 3D location with an optional 3D box in sensor-egocentric or relative coordinates.
- **Tracks** are objects that are already tracked in 3D and carry an object ID. They come from child scenes, whose pose is static, or from moving agents, whose pose is dynamic. Their coordinates are geographic or relative.

### Two pipelines

- Observations and tracks are processed in separate pipelines, which may branch at message handling.
- The pipelines may merge after multi-object tracking, for track post-processing and optional deduplication.

### Common structures

- Observation structures are common to all detection types and sources.
- Track structures are common to external agents and child scenes.
- The pose of a source, static or moving, is resolved per chunk. A dynamic pose is stored in a lightweight pose context together with the batched detections.
- The pose context is generic enough for any moving camera, not only PTZ.

### General rules

- Prefer the simplest design that works.
- Extend and reuse existing structures instead of duplicating them.
- Group related parameters and fields into context structures, so that function signatures and structures stay uncluttered.
- Keep related changes self-contained, focused and co-located.
- Do not change robot_vision unless absolutely necessary.

## 4. Target Architecture

```mermaid
flowchart LR
    MH[Message handling]
    PR[Pose resolution]

    subgraph "Observation pipeline"
        OB[Time-chunk batching] --> OP[Observation processing]
        OP --> MOT[Multi-object tracking]
    end

    subgraph "Track pipeline"
        TR["Rate regulation, transform to scene frame"]
    end

    MH -->|observations| OB
    MH -->|tracks| TR
    PR --> OB
    PR --> TR
    MOT --> PP["Track post-processing, optional deduplication"]
    TR --> PP
    PP --> PUB[Publish]
```

- **Message handling.** Each input is classified as observations or tracks and routed to its pipeline. A message from an external agent can feed both.
- **Pose resolution.** The pose of each source is resolved per chunk, whatever its origin: stored calibration, the Positioning service, or the message itself. Both pipelines use it.
- **Observation pipeline.** Observations are batched into time chunks together with their pose context, converted into world-space measurements, and passed to multi-object tracking. The conversion is the local projection (legacy pipeline) or the Observation Processor (probabilistic pipeline), behind the existing interface.
- **Track pipeline.** Incoming tracks are regulated in rate and transformed into the scene frame. They skip multi-object tracking.
- **Merge.** Tracks from both pipelines share post-processing, optional deduplication and publishing.

### Core structures

- **Observation batch.** The detections of one source with their pose context. It extends the existing detection batch.
- **Pose context.** The resolved pose of the source for that batch.
- **Track.** A tracked object with its ID in scene coordinates. Incoming tracks reuse the structure of the Tracker's own output tracks.

## 5. Phases

_To be filled per phase: goal, work items, dependencies, exit criteria._

### 5.1 PTZ Support

### 5.2 Scene Hierarchy

### 5.3 External Agents and Handheld Support

### 5.4 SPP Libraries Integration

## 6. Cross-Cutting Work

_To be filled: parity validation before Controller removal, probabilistic pipeline as the default, robot_vision move, documentation._

## 7. Risks and Open Questions

_To be filled._
