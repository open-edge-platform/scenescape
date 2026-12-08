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

The plan also covers moving robot_vision out of the Controller source tree.

### Out of scope

- Removal of the Scene Controller itself.
- Open items of the [probabilistic tracking plan](plan-probabilistic-tracking.md).
- Future-work items of [ADR 16](../../docs/adr/0016-unified-external-source-ingestion.md) and [ADR 18](../../docs/adr/0018-camera-pose-provenance.md). They may inform design decisions here but are not planned.
- Parity gaps outside the five changes, for example track `visibility`, which has [its own plan](tracker-analytics-parity-visibility-and-transport.md).

## 2. Assumptions

_To be filled: release assumptions and what may slip._

## 3. Design Guardrails

_To be filled: input kinds, pipelines, common structures, generic rules._

## 4. Target Architecture

_To be filled: data flow and the core structures (observation, track, pose context)._

## 5. Phases

_To be filled per phase: goal, work items, dependencies, exit criteria._

### 5.1 PTZ Support

### 5.2 Scene Hierarchy

### 5.3 External Agents and Handheld Support

### 5.4 SPP Libraries Integration

## 6. Cross-Cutting Work

_To be filled: parity validation before Controller removal, robot_vision move, documentation._

## 7. Risks and Open Questions

_To be filled._
