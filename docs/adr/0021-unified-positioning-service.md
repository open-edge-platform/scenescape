<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# ADR 21: Unified Positioning Service and Consolidated Pose Contract

- **Author(s)**: [Sarat Poluri](https://github.com/saratpoluri)
- **Date**: 2026-12-13
- **Status**: `Proposed`
- **Related**:
  - [ADR 13 — Controller Breakdown into Functionality-Aligned Microservices](./0013-controller-breakdown-microservices.md)
  - [ADR 18 — Camera Pose Provenance (`class` + `origin`)](./0018-camera-pose-provenance.md)
  - ADR 20 — Perception Sensor Ingress (unified perceptual sensor identity and modality-appropriate calibration)
  - [PTZ Pose, v1 Capability of the Positioning Service](../design/ptz-camera-pose-service.md)
- **Design**: [Unified Positioning Service](../design/unified-positioning-service.md)

## TLDR

Consolidate the **Auto Camera Calibration** service (`autocalibration`) and the
**Positioning** service (`positioning`) into a single **Positioning Service**
responsible for estimating and publishing sensor pose—and, when applicable,
effective sensor intrinsics—whenever an observer requires localization across
kinematic, fiducial, visual-feature, and 3D point-cloud methods. Positioning
outputs timestamped, uncertainty-bearing pose estimates (`PoseContext`
retained for consumer compatibility) rather than owning canonical sensor state.

1. **One service, pluggable solvers and device adapters**: mechanism and latency
   are request/source parameters (`time_budget_ms`, observation modality, solver
   policy), not microservice boundaries. Solvers and telemetry adapters register
   as plugins behind a stable contract.
2. **One output contract (`PoseContext`)**: every solver produces a canonical
   versioned `PoseContext` carrying `scene_from_sensor` extrinsics (`matrix_4x4`
   with full $\mathrm{SE}(3)$ `covariance_6x6` as the target contract, where
   absent/`null` covariance means _unknown_ uncertainty rather than zero
   uncertainty) and **optional effective intrinsics/distortion** so capabilities
   such as optical Zoom are an additive extension of the same contract while
   non-camera perceptual sensors (LiDAR, radar) carry extrinsics only.
3. **Durable baseline vs. live pose remains a policy, not a separate service**:
   Positioning never silently overwrites Manager's stored home calibration;
   unsaved candidate calibration responses omit `pose_provenance` until an
   explicit operator save stamps `class: "calibration"`, while accepted runtime
   poses publish ephemerally with `class: "live"` per ADR 18.
4. **Internal two-stage scene preparation**: Positioning decouples **scene
   reference acquisition** (`SceneReferenceProvider`) from **solver index
   materialization** (`SolverIndexer`). Scene preprocessing runs internally as a
   versioned background cache rather than an external `/registration` workflow,
   allowing the upstream source of scene geometry to evolve from Manager file
   blobs to a versioned scene-state persistence layer without changing any
   solver or index logic.

## Context

Scenescape currently splits sensor localization across two microservices that
evolved at different times:

- **Auto Camera Calibration (`autocalibration/`)**: accepts an image frame (or
  3D point cloud) over REST/Socket.IO, localizes against a scene map using
  AprilTags, markerless visual features (NetVLAD + HLoc), or Generalized ICP,
  and returns extrinsics as `quaternion` + `translation` (for cameras) or a 4×4
  transform (for point-cloud sensors). It also exposes a public
  `/scenes/{sceneId}/registration` endpoint that unpacks scene archives,
  extracts 3D fiducials, and builds NetVLAD/mesh caches.
- **Positioning (`positioning/`)**: polls ONVIF PTZ pan/tilt telemetry, applies
  a calibrated kinematic and backlash model relative to the camera's static home
  pose, and publishes a timestamped `PoseContext` (`matrix_4x4`) on MQTT.

Keeping these as separate services introduces four structural problems:

1. **Same domain responsibility, split by mechanism.** Both services answer the
   same question: _given sensor observations or telemetry and a reference scene,
   what are the sensor's extrinsics (and, if variable, intrinsics) at time `t`?_
   [ADR 13](./0013-controller-breakdown-microservices.md) defines Positioning as
   the single functional boundary responsible for supplying pose context for
   observations upstream of the Observation Processor (Spatial Transform &
   Projection).
2. **Divergent output contracts.** Downstream projection strategies require a
   `scene_from_sensor` transform and, for camera and thermal modalities, camera
   intrinsics. Today `autocalibration` emits UI-oriented `quaternion` +
   `translation` payloads over Socket.IO, `point_cloud_registration` emits a
   standalone 4×4 JSON result, and `positioning` emits `PoseContext` without
   intrinsics. Consumers and tooling must bridge incompatible representations of
   the same physical state.
3. **No coherent path for PTZ + Zoom or near-realtime visual positioning.**
   Extending PTZ from pan/tilt to optical **Zoom** changes effective focal
   length (`fx`, `fy`), principal point (`cx`, `cy`), and distortion alongside
   extrinsics. Similarly, visual relocalization for mobile, bumped, or
   uncalibrated cameras differs from operator auto-calibration only in its
   **latency budget** (`time_budget_ms`) and whether the result is published as
   ephemeral live context or previewed for a durable save.
4. **Leaked preprocessing coupled to static file uploads.** Callers currently
   orchestrate `/scenes/{sceneId}/registration` before requesting a visual pose,
   coupling external workflows to internal solver indices (NetVLAD descriptors,
   sampled point clouds) and to Manager's raw file layout (`map.glb`,
   `polycam.zip`).

## Decision

### 1. Single Positioning Service

Merge visual/geometric localization (`autocalibration`) and kinematic/telemetry
pose resolution (`positioning`) into a single **Positioning Service** that owns
the responsibility to estimate sensor pose (and effective optics, when
applicable) for observers that need localization. Positioning publishes
pose estimates (`PoseContext`) as evidence for downstream projection and state
management; it does not own canonical observer or scene state. Retire
`autocalibration` as a standalone microservice after a transitional API
compatibility phase.

Inside Positioning, localization mechanisms and device telemetry ingesters are
**pluggable** behind a common solver/adapter registry and dispatcher. Adding
alternate fiducial families (for example, ArUco or ChArUco), learned end-to-end
visual relocalizers, or vendor-specific PTZ protocol adapters (for example,
VAPIX alongside ONVIF) requires registering a plugin—not altering the service
boundary or `PoseContext` contract. Initial built-in solver plugins include:

- **Kinematic solver (e.g., ONVIF / vendor PTZ + Zoom)**: pan/tilt orientation
  and zoom-dependent optics relative to calibrated home pose and
  `ptz_calibration`, fed by pluggable PTZ telemetry adapters (ONVIF `GetStatus`
  initially; extensible to VAPIX or RTP Timed Metadata).
- **Fiducial visual solver (e.g., AprilTag PnP)**: marker detection + PnP
  against 3D scene fiducials, extensible to alternate marker families.
- **Feature / learned visual solver (e.g., HLoc retrieval + local matching + PnP)**:
  visual localization against posed reference views and scene geometry,
  extensible to learned dense or direct pose-regression plugins.
- **Geometric point-cloud solver (e.g., GICP / point-to-plane ICP)**: 3D
  registration for LiDAR, depth, and stereo perceptual sensors against scene
  geometry.

### 2. Canonical `PoseContext` Output (Extrinsics + Optional Intrinsics)

Align all solvers and transports on a single canonical **`PoseContext`** model
(`schema_version: 2`), keyed by canonical sensor identity (`source_id` /
`source_uid` per ADR 20). Because the v1 `pose_context` schema is closed
(`additionalProperties: false`), `schema_version: 2` keeps the schema closed and
rolls out consumer validators before publisher cutover:

- **Extrinsics (required when `valid: true`)**: row-major `matrix_4x4`
  (`scene_from_sensor` rigid transform in metres), `frame_id`, and 6-DoF
  $\mathrm{SE}(3)$ pose covariance (`covariance_6x6` in tangent space) alongside
  scalar quality metrics. Full $\mathrm{SE}(3)$ covariance is the target
  contract so observer-pose uncertainty can propagate into downstream
  observations; `covariance_6x6` may be `null`/omitted for experimental or
  legacy solvers that cannot yet calibrate it. **Absent or `null` covariance
  strictly denotes _unknown_ uncertainty, never zero uncertainty**—consumers
  must apply conservative fallback priors rather than treating the pose as
  exact.
- **Intrinsics (optional when `valid: true`)**: effective camera `intrinsics`
  (`fx`, `fy`, `cx`, `cy`), camera/distortion model + coefficients (supporting
  standard perspective/plumb-bob, fisheye/equidistant, rational, and other lens
  models using the same focal/principal-point parameters), and optional
  optics uncertainty. Populated whenever the active solver computes or modifies
  camera/thermal optics (for example, PTZ Zoom evaluation or focal-length
  estimation); omitted when static camera intrinsics remain unchanged or when
  the sensor is a non-camera perceptual modality (such as LiDAR or radar,
  aligning with ADR 20's modality-specific calibration contract).
- **Provenance, timing, and versioning**: `timestamp`, `valid_until`,
  `sample_age_s`, `timestamp_uncertainty_s` (preserved from v1 `PoseContext`),
  `sequence`, `scene_reference_version`, `calibration_version`, and solver
  `origin` aligned with [ADR 18](./0018-camera-pose-provenance.md). Propagating
  timing uncertainty into moving-observer spatial pose covariance (velocity–time
  coupling and cross-clock alignment) is deferred to a separate future ADR.

Any UI-specific representation (such as Euler angles or `quaternion` +
`translation` for the Manager 3D gizmo) is a thin presentation adapter at the
edge, never a separate solver contract.

### 3. Time Budget (`time_budget_ms`) Instead of Latency-Based Service Splits

Observation-driven pose requests carry an explicit **`time_budget_ms`** (plus
optional `prior_pose` and accuracy/solver hints):

- **Tight budget (live / near-realtime path)**: dispatcher selects fast
  solvers—kinematic lookup, prior-seeded fiducial/feature tracking, or bounded
  ICP—and fails closed (`valid: false`, `reason_detail: "budget_exceeded"`) if
  no valid pose can be produced in time.
- **Generous budget (operator calibration / cold relocalization / drift audit)**:
  dispatcher permits global visual retrieval (NetVLAD), dense matching, and
  multi-stage RANSAC/ICP refinement using the exact same service and output
  schema.

### 4. Separation of Ephemeral Live Pose from Durable Home Calibration

Consolidating the services preserves the invariant established in
[PTZ Pose v1](../design/ptz-camera-pose-service.md) and
[ADR 18](./0018-camera-pose-provenance.md):

- **Positioning never mutates stored sensor calibration in Manager.**
- **Live / continuous mode** publishes ephemeral `PoseContext` updates
  (`class: "live"`), leaving the stored home `pose_matrix` and baseline
  intrinsics intact as the reference frame for kinematic solvers and fallback
  inspection.
- **Candidate calibration mode** (used by Manager UI "Auto Calibrate" or setup
  CLI) returns an unsaved `PoseContext` proposal (`mode: "candidate"`) to the
  caller and **omits `pose_provenance`**, keeping [ADR 18](./0018-camera-pose-provenance.md)'s
  `class` strictly `calibration | live` for effective poses only. Durable
  persistence (`pose_provenance.class: "calibration"`) occurs only when the
  operator or authorized client explicitly saves the sensor record via Manager.

### 5. Internal Scene Reference Adapter and Solver Index Cache

Remove scene preprocessing as a caller-managed prerequisite and structure it
inside Positioning as two strictly separated layers:

1. **`SceneReferenceProvider` (Scene Source Adapter)**: pulls initial scene
   geometry, fiducials, posed reference views, and sensor baseline/kinematic
   models at startup, and refreshes them on versioned scene/sensor update
   events, producing an immutable **`SceneReference(scene_id, version)`**.
   Today, the Manager-backed provider unpacks uploaded scene artifacts (`GLB`,
   orthographic maps, reference image archives) and extracts 3D fiducials.
   When Scenescape's scene-state persistence layer
   ([ADR 13](./0013-controller-breakdown-microservices.md)) supplies versioned
   scene geometry directly at startup and on post-update notifications, only
   `SceneReferenceProvider` changes.
2. **`SolverIndexer` (Private Cache Materialization)**: consumes
   `SceneReference(scene_id, version)` on background workers to build and cache
   solver-specific indices (`SolverIndex(scene_id, version)`—feature databases,
   sampled point clouds + KD-trees, fiducial tables, kinematic/zoom curves).
   While `vN+1` indexes in the background, hot-path solvers continue serving
   against `vN` and switch atomically once `vN+1` is warm.

## Alternatives Considered

- **Keep `autocalibration` and `positioning` as separate microservices** —
  avoids migration work in the short term, but permanently duplicates pose math,
  scene/Manager clients, health/TLS plumbing, and schema definitions; forces
  Zoom and fast visual relocalization to straddle two services or invent a third
  contract.
- **Fold Positioning consolidation into ADR 20 (Perception Sensor Ingress)** —
  rejected because ADR 20 governs the upstream perceptual MQTT ingress topic,
  `PerceptualSensor` data model, and Observation Processor projection strategies
  (with a hard-cutover publisher migration), whereas this ADR governs the
  internal consolidation and `PoseContext` contract of the Positioning Service
  behind an additive/phased migration. Keeping them separate avoids coupling two
  independent rollout gates while aligning cleanly on `source_uid` and
  modality-appropriate optics.
- **Move raw archive extraction into the Mapping service immediately** —
  Mapping remains a separate service responsible for 3D scene reconstruction.
  While Mapping also produces camera/keyframe poses and intrinsics—which should
  share compatible versioned pose-estimate semantics with Positioning so
  downstream scene-state management can reconcile differing estimates without
  treating either producer as authoritative—Positioning today already downloads
  scene artifacts to materialize solver caches (`SolverIndexer`). Forcing
  `mapping` into raw archive extraction now adds an extra network hop and makes
  an optional reconstruction service a hard runtime dependency for basic
  AprilTag or Polycam scenes. Isolating extraction inside
  `SceneReferenceProvider` achieves the architectural seam now without premature
  cross-service coupling.
- **Keep a public `/scenes/{id}/registration` API on Positioning** — leaks
  solver-internal cache warmup into UI and client state machines. Driven by
  scene-update events and startup hydration, index readiness belongs on status
  and health endpoints rather than imperative client orchestration.
- **Persist live PTZ/visual poses directly into Manager's camera record** —
  previously rejected in [PTZ Pose v1](../design/ptz-camera-pose-service.md):
  destroys the static home reference required by kinematic models, creates
  two-writer conflicts with operators, and couples hot-path latency to database
  writes.

## Consequences

### Positive

- **Single mental model and contract**: every sensor localization method emits
  `PoseContext` (extrinsics + optional intrinsics + uncertainty + provenance).
- **Natural PTZ + Zoom evolution**: zoom-calibrated intrinsics and distortion
  flow through the same solver and `PoseContext` pipeline without changing
  service boundaries or consumer join logic.
- **Clean multi-modal fit with ADR 20**: camera/thermal solvers supply `optics`
  only when dynamic or estimated, while LiDAR/point-cloud solvers emit pure
  extrinsics keyed by canonical `source_uid`.
- **Unified near-realtime and offline visual positioning**: latency becomes a
  per-request `time_budget_ms` trade-off rather than an architectural wall.
- **Future-proof scene state boundary**: solvers depend only on versioned
  `SolverIndex(scene_id, version)` built from `SceneReference`, decoupling
  localization from how scene geometry is stored or updated upstream.
- **Operational simplification**: one deployable container, TLS identity,
  Manager cache, and observability surface instead of two.

### Negative

- **Container footprint management**: `autocalibration` carries heavier CV/deep
  learning dependencies (PyTorch/HLoc/Open3D) than the lightweight PTZ-only
  `positioning` image. Mitigation: support build/runtime solver capability
  profiles or optional plugin extras so edge deployments needing only kinematic
  PTZ do not pay for unused neural weights (such as the NetVLAD sidecar).
- **Resource isolation and deadline preemption**: background `SolverIndexer`
  jobs or long-budget visual/ICP requests could contend with 5 Hz PTZ polling
  and tight-budget pose resolution if unisolated, and cancelling a queued future
  alone does not interrupt a running native CV/DNN kernel. Mitigation: isolate
  `SolverIndexer` and heavy CV solvers in separate OS worker processes from the
  telemetry/RPC loop, require cooperative deadline checks between solver stages,
  and terminate and recycle any worker process that overruns `time_budget_ms`
  plus a bounded grace window.
- **Migration churn**: Manager reverse-proxy routes
  (`/api/v1/autocalibration/*`), Compose/Helm manifests, and tests must migrate
  behind a compatibility shim before `autocalibration` is removed.

## References

- [Design: Unified Positioning Service](../design/unified-positioning-service.md)
- [ADR 13: Controller Breakdown into Functionality-Aligned Microservices](./0013-controller-breakdown-microservices.md)
- [ADR 18: Camera Pose Provenance (`class` + `origin`)](./0018-camera-pose-provenance.md)
- [Design: PTZ Pose, v1 Capability of the Positioning Service](../design/ptz-camera-pose-service.md)
- [Positioning PTZ v1: Contracts Reference](../design/positioning-ptz-contracts.md)
- [Design: Observation Processor Service](../design/observation-processor-service.md)
