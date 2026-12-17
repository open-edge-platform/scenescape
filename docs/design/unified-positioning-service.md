<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Design Document: Unified Positioning Service

- **Author(s)**: [Sarat Poluri](https://github.com/saratpoluri)
- **Date**: 2026-12-13
- **Status**: `Proposed`
- **Related ADRs**:
  - [ADR 21 — Unified Positioning Service and Consolidated Pose Contract](../adr/0021-unified-positioning-service.md)
  - [ADR 13 — Controller Breakdown into Functionality-Aligned Microservices](../adr/0013-controller-breakdown-microservices.md)
  - [ADR 18 — Camera Pose Provenance (`class` + `origin`)](../adr/0018-camera-pose-provenance.md)
  - ADR 20 — Perception Sensor Ingress (canonical `source_uid` and modality-scoped calibration)

---

## 1. Overview

The **Unified Positioning Service** consolidates Scenescape's sensor
localization capabilities—currently split between `positioning` (continuous
ONVIF PTZ orientation) and `autocalibration` (on-demand AprilTag, markerless
visual feature, and 3D point-cloud localization)—into a single deployable
microservice with one canonical output contract (`PoseContext`).

Given an incoming sensor observation (image frame, 3D point cloud, or PTZ/Zoom
telemetry), optional prior pose, and a request `time_budget_ms`, Positioning
estimates and publishes the sensor's **`scene_from_sensor` extrinsics** and,
whenever dynamic or estimated, its **effective intrinsics and distortion**,
evaluated against a versioned, internally indexed scene reference. Positioning
supplies these pose estimates (`PoseContext`) without owning canonical observer
or scene state.

Scene preprocessing (archive unpacking, 3D fiducial extraction, feature
indexing, and mesh sampling) runs asynchronously inside Positioning behind a
two-stage `SceneReferenceProvider` → `SolverIndexer` pipeline hydrated at
startup and refreshed on scene-state updates, eliminating imperative
`/scenes/{id}/registration` orchestration by external callers.

### Documentation map

| Document                                                                                      | Owns                                                                                     |
| --------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| [ADR 21](../adr/0021-unified-positioning-service.md)                                          | Architectural decision to merge `autocalibration` and `positioning`                      |
| This design doc                                                                               | Unified service architecture, solver interface, extended `PoseContext`, caching/indexing |
| [PTZ Pose Design](./ptz-camera-pose-service.md) & [Contracts](./positioning-ptz-contracts.md) | PTZ pan/tilt math, backlash/settle FSM, and consumer dwell admission rules               |
| [Observation Processor Design](./observation-processor-service.md)                            | Downstream 2D→world projection consuming camera pose and intrinsics                      |

## 2. Goals

- **Single positioning boundary**: host kinematic (PTZ + Zoom), visual
  (AprilTag, feature-based relocalization), and geometric (point-cloud ICP)
  solvers in one service aligned with [ADR 13](../adr/0013-controller-breakdown-microservices.md).
- **Aligned output format (`PoseContext`)**: emit extrinsics (`matrix_4x4` +
  target full $\mathrm{SE}(3)$ `covariance_6x6`) and optional effective optics
  (`intrinsics` + `distortion`) identically across solvers and transports.
- **Natural PTZ + Zoom extension**: extend kinematic positioning from pan/tilt
  extrinsics to zoom-dependent intrinsics and distortion without changing
  downstream contract structure or service topology.
- **Budget-driven execution**: select or bound localization algorithms using
  request `time_budget_ms` rather than splitting fast and slow solvers into
  separate microservices.
- **Decoupled scene reference & non-blocking cache updates**: isolate upstream
  scene-geometry retrieval (`SceneReferenceProvider`) from solver index
  materialization (`SolverIndexer`), supporting startup hydration and atomic
  `vN → vN+1` index swaps on scene updates.
- **Preserve baseline vs. live pose safety**: never overwrite durable home
  calibration in Manager from runtime localization paths.

## 3. Non-Goals

- Performing 2D-to-3D object projection, raycasting object detections onto
  surfaces, or multi-object tracking (owned by Observation Processor and Tracker
  per [ADR 13](../adr/0013-controller-breakdown-microservices.md)).
- Generating 3D scene reconstructions from raw video streams (owned by the
  Mapping service, which stays separate from this consolidation; keyframe/camera
  pose and intrinsics estimates produced by Mapping should use compatible
  versioned pose-estimate semantics so downstream scene-state management can
  reconcile Mapping and Positioning estimates without treating either service as
  authoritative).
- Silently mutating Manager's persisted camera/sensor records on live pose
  updates.
- Replacing consumer-side dwell gating ([`positioning_dwell.py`](../../scene_common/src/scene_common/positioning_dwell.py))
  in Phase 1; inline observation enrichment (`Observation → Positioning →
Observation Processor`) is enabled by the gRPC contract below and rolled out
  separately.
- Requiring heavy neural weights (NetVLAD) to be downloaded when a deployment
  enables only kinematic PTZ or AprilTag solvers.

## 4. Background / Context

### 4.1 Why two services no longer make sense

Historically, `autocalibration` was built as an interactive UI helper ("click
Auto Calibrate once during setup, wait several seconds, preview quaternion +
translation, click Save"), while `positioning` was built for continuous 5 Hz
ONVIF pan/tilt polling ("read home pose, compose axis rotations, publish
`PoseContext` on MQTT").

In practice, both services estimate sensor pose/optics relative to a scene:

| Dimension          | Legacy `autocalibration`                        | Legacy `positioning` (PTZ v1)             | Unified Positioning Service                                        |
| ------------------ | ----------------------------------------------- | ----------------------------------------- | ------------------------------------------------------------------ |
| Core task          | Observation → sensor pose estimate              | Telemetry + home baseline → pose estimate | Observation / telemetry + scene reference → `PoseContext` estimate |
| Extrinsics output  | `quaternion` + `translation` or ad-hoc 4×4 JSON | `PoseContext.pose.matrix_4x4`             | `PoseContext.pose.matrix_4x4` (+ optional `covariance_6x6`)        |
| Intrinsics output  | Input-only (unchanged)                          | Omitted (home intrinsics assumed static)  | Optional `PoseContext.optics` (`intrinsics`, `distortion`)         |
| Latency model      | Unbounded async background job                  | Fixed ~5 Hz in-memory math                | Explicit `time_budget_ms` + isolated worker pools                  |
| Scene preparation  | Public `/scenes/{id}/registration` + DB markers | Read-only camera REST + MQTT invalidation | Internal `SceneReferenceProvider` → versioned `SolverIndexer`      |
| Persistence policy | Caller saves via Manager UI                     | Read-only; never writes Manager           | Read-only; `live` vs `candidate` modes preserve home baseline      |

When Positioning expands to **PTZ + Zoom** (dynamic intrinsics) and
**observation-driven visual positioning** (relocalizing bumped, mobile, or
periodically verified cameras within a latency budget), maintaining two
services forces duplicated scene caches, split configuration invalidation, and
translation shims between incompatible pose payloads.

### 4.2 Preparing for evolving scene-geometry sources

Today, Positioning must read raw scene files from Manager (`map.glb`,
orthographic maps, `polycam.zip`, camera records). Under
[ADR 13](../adr/0013-controller-breakdown-microservices.md), authoritative scene
geometry and state move toward a dedicated **Scene State Persistence Service**
that provides versioned scene representations at startup and emits update
notifications when the scene changes.

Because `SolverIndexer` already runs inside Positioning to build algorithm-local
acceleration structures (NetVLAD descriptors, sampled point clouds, KD-trees),
routing raw extraction through the Mapping service today would introduce an
unnecessary network hop and runtime dependency. Instead, keeping extraction
inside Positioning—strictly isolated inside `SceneReferenceProvider`—avoids
cross-service overhead now while making the future transition to a persistence
service a single adapter swap.

## 5. Proposed Design

### 5.1 Internal Architecture

```mermaid
flowchart TB
  subgraph Upstream["Scene & Config Sources"]
    MGR["Manager / Scene Persistence\n(scene geometry, baseline calibration,\nupdate notifications)"]
  end

  subgraph Inputs["Sensor & Client Inputs"]
    ONVIF["PTZ+Zoom Telemetry Adapter\n(e.g., ONVIF, VAPIX)"]
    OBS["Observation / Calibration Caller\n(RGB frame, point cloud, budget)"]
  end

  subgraph Positioning["Unified Positioning Service"]
    SRP["SceneReferenceProvider\n(World Source Adapter)"]
    REF["Immutable SceneReference\n(scene_id, ref_version)"]
    IDX["SolverIndexer\n(Background Worker Pool)"]
    CACHE["Versioned SolverIndex Cache\n(active ref_version per scene)"]

    DISP["Solver Dispatcher & Plugin Registry\n(budget, modality, policy)"]

    subgraph Solvers["Pluggable Pose & Optics Solvers (Initial Examples)"]
      S_KIN["Kinematic Plugin\n(PTZ + Zoom Optics)"]
      S_TAG["Fiducial Plugin\n(e.g., AprilTag PnP)"]
      S_VIS["Visual Plugin\n(e.g., HLoc / Learned Reloc)"]
      S_ICP["Geometric Plugin\n(e.g., Point-Cloud GICP)"]
    end

    SRP --> REF --> IDX --> CACHE
    CACHE -. "lock-free read (vN)" .-> Solvers
    DISP --> S_KIN & S_TAG & S_VIS & S_ICP
  end

  subgraph Outputs["Outputs"]
    MQTT["MQTT: scenescape/positioning/pose/{source_id}\n(retained PoseContext, class=live)"]
    RPC["gRPC / REST Response\n(PoseContext: live or candidate)"]
  end

  MGR -->|"startup pull + update events"| SRP
  ONVIF -->|"PTZSample (pan, tilt, zoom)"| DISP
  OBS -->|"ResolvePoseRequest\n(observation, time_budget_ms, mode)"| DISP
  Solvers --> MQTT
  Solvers --> RPC
```

Positioning enforces three internal module boundaries:

1. **`SceneReferenceProvider`**: the _only_ module aware of how scene assets and
   sensor baselines are stored upstream (Manager REST + media volume + MQTT
   invalidation today; Scene State Persistence gRPC/events later). Emits an
   immutable `SceneReference(scene_id, scene_reference_version)`.
2. **`SolverIndexer`**: transforms a `SceneReference` into solver-specific
   in-memory/on-disk acceleration structures (`SolverIndex`) off the hot path
   and atomically promotes the active version per scene.
3. **`SolverDispatcher` + Solver/Adapter Plugins**: an open plugin registry for
   both device telemetry adapters (ONVIF initially; extensible to vendor
   protocols such as VAPIX without changing `PTZSample` or downstream contracts)
   and pose/optics solvers (stateless or per-source bounded-state evaluators
   that take `(Observation, PriorPose?, time_budget_ms, SolverIndex[vN])` and
   return a canonical `PoseContext`). Alternate fiducials, learned visual
   relocalizers, or new 3D registration methods plug into this registry without
   changing external APIs.

### 5.2 Canonical `PoseContext` Contract

In `controller/src/schema/metadata.schema.json` (and its verbatim Tracker copy
`tracker/schema/pose-context.schema.json`, enforced by `ptz_schema_sync_test`),
`pose_context`, `pose`, and `quality` are **closed objects**
(`additionalProperties: false`) with integer `schema_version: 1`. Unmodified v1
validators therefore reject any added fields.

`PoseContext` `schema_version: 2` **keeps `additionalProperties: false`** while
explicitly adding optional properties for optics, $\mathrm{SE}(3)$ covariance,
provenance, scene-reference lineage, and closed-`quality` fields
(`inlier_ratio`, `angular_uncertainty_deg`), and extending the closed
`reason_detail` enum (including `budget_exceeded`, `scene_index_warming`,
`insufficient_matches`, and `reprojection_error_high`). Rollout is
**consumer-first**: consumer schemas and parsers in `scene_common`, Controller,
Observation Processor, and Tracker are updated first to accept both
`schema_version: 1` and `schema_version: 2` before Positioning switches MQTT
emission to `schema_version: 2` (or while v2 fields are gated behind
configuration during mixed-version upgrades):

```json
{
  "schema_version": 2,
  "source_id": "cam-west-ptz-01",
  "sequence": 4821,
  "timestamp": "2026-12-13T08:15:30.120Z",
  "valid_until": "2026-12-13T08:15:31.120Z",
  "sample_age_s": 0.012,
  "timestamp_uncertainty_s": 0.008,
  "valid": true,
  "mode": "live",
  "motion_state": "stationary",
  "scene_reference_version": "scene:warehouse-a:v14",
  "calibration_version": "cam-west-ptz-01:v7",
  "pose_provenance": {
    "class": "live",
    "origin": "positioning.ptz_zoom"
  },
  "pose": {
    "frame_id": "scene:warehouse-a",
    "transform_direction": "scene_from_sensor",
    "matrix_layout": "row_major",
    "matrix_4x4": [
      [0.70710678, -0.70710678, 0.0, 12.4],
      [0.5, 0.5, -0.70710678, 8.15],
      [0.5, 0.5, 0.70710678, 4.2],
      [0.0, 0.0, 0.0, 1.0]
    ],
    "translation_unit": "m",
    "covariance_6x6": null
  },
  "optics": {
    "intrinsics_3x3": [
      [1840.5, 0.0, 962.1],
      [0.0, 1841.2, 538.4],
      [0.0, 0.0, 1.0]
    ],
    "distortion_model": "plumb_bob",
    "distortion_coeffs": [-0.12, 0.08, 0.0, 0.0, 0.0],
    "zoom_position": 0.45
  },
  "quality": {
    "score": 0.94,
    "temporal_score": 0.98,
    "calibration_score": 0.92,
    "reprojection_rms_px": 0.84,
    "inlier_ratio": null,
    "angular_uncertainty_deg": 0.18
  }
}
```

#### Contract invariants

- **`source_id`**: canonical sensor UID (maps 1:1 to `source_uid` once ADR 20
  Perception Sensor Ingress lands; scoped `source_key` aliases resolve to
  canonical UID at ingress).
- **`timestamp_uncertainty_s`**: retained from v1 `PoseContext` so timing
  uncertainty is carried alongside each sample. Propagating timing uncertainty
  into moving-observer spatial pose covariance (coupling observer velocity with
  clock/capture uncertainty) will be specified in a separate future ADR.
- **`pose.matrix_4x4`**: always row-major `scene_from_sensor` in metres,
  orthonormal rotation (`det = +1`), bottom row `[0, 0, 0, 1]`. No solver emits
  bare Euler angles or standalone quaternions as its canonical output.
- **`pose.covariance_6x6`**: full 6-DoF $\mathrm{SE}(3)$ tangent-space pose
  covariance is the target contract across solvers so observer-pose uncertainty
  propagates into downstream observations. Solvers that do not yet estimate
  calibrated covariance (such as initial experimental plugins) may set
  `covariance_6x6` to `null`/absent. **An absent or `null` `covariance_6x6`
  means _unknown_ uncertainty, never zero uncertainty**; downstream consumers
  must apply configured fallback covariance rather than assuming a noiseless
  observer pose.
- **`optics` (optional)**:
  - Carries camera-model-neutral effective intrinsics (`fx`, `fy`, `cx`, `cy` in
    `intrinsics_3x3`) paired with `distortion_model` (for example, `plumb_bob`,
    `fisheye`, or `rational`) and `distortion_coeffs` so standard perspective,
    wide-angle, and fisheye cameras share one representation.
  - Present when the solver computes or modifies camera intrinsics/distortion
    (for example, PTZ + Zoom evaluation or focal calibration).
  - Omitted (`null` / absent) when sensor intrinsics are unchanged from the
    baseline calibration (for example, pan/tilt-only PTZ, fixed-lens visual
    relocalization, or non-camera 3D point-cloud sensors).
  - Downstream consumers (Controller, Observation Processor, Tracker) use
    `PoseContext.optics` when present and fall back to static baseline camera
    intrinsics when omitted.
- **`pose_provenance` (optional)**: present on effective runtime poses
  (`mode: "live"`), stamping `class: "live"` and extensible `origin`
  (`positioning.ptz`, `positioning.ptz_zoom`, `positioning.apriltag`,
  `positioning.visual_reloc`, `positioning.pointcloud_icp`) per
  [ADR 18](../adr/0018-camera-pose-provenance.md). **Omitted** on unsaved
  `CANDIDATE_CALIBRATION` proposals (`mode: "candidate"`), because a proposal is
  neither persisted calibration nor an accepted live pose; `class: "calibration"`
  is stamped by Manager only after an explicit durable save.
- **Payload guards**: `positioning_schema_guards` validates matrix rigidity,
  finite values, positive focal lengths (`fx > 0`, `fy > 0`) when `optics` is
  present, and symmetry/positive-semi-definiteness when `covariance_6x6` is
  populated.

### 5.3 PTZ + Zoom as a Natural Extension

Because `PTZPosition` in `docs/user-guide/api-docs/positioning/v1/ptz.proto`
already carries `optional double zoom = 3`, adding Zoom requires **no new
service and no split pipeline**:

1. **Calibration profile (`ptz_calibration` v2 / additive `zoom` block)**:
   - Maps normalized ONVIF `zoom` (`[zoom_min, zoom_max]`) to effective
     `fx(z)`, `fy(z)`, principal-point shift `cx(z)`, `cy(z)` (zoom-center
     wander across optical travel), and zoom-indexed distortion coefficients
     `k1(z), k2(z), p1(z), p2(z)` using monotone piecewise/polynomial curves
     plus optional zoom backlash/settle thresholds.
   - Records `home_zoom` alongside `home_pan` and `home_tilt` so baseline
     home calibration has a well-defined optical state.
2. **Settle & dwell gating**:
   - `PTZResolver` extends stationarity checks to `(pan, tilt, zoom)`: while the
     zoom motor slews or settles (`|Δzoom| > settle_zoom_threshold`),
     `motion_state` reports `slewing`/`settling` (`reason_detail`
     `moving`/`settling`) and `valid` is `false`, so consumers fail closed
     identically to pan/tilt slews rather than projecting boxes with mid-zoom
     focal lengths.
3. **Unified evaluation**:
   - On each accepted `PTZSample`, `S_KIN` computes `pose.matrix_4x4` from
     `(pan, tilt)` + home pose and, when a `zoom` calibration block is present,
     populates `PoseContext.optics` from `zoom`. Cameras with pan/tilt-only v1
     calibration continue omitting `optics`.

### 5.4 Request Time Budget (`time_budget_ms`) and Execution Modes

All on-demand / observation-driven calls pass through a common request envelope:

| Field            | Description                                                                                                                       |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `source_id`      | Sensor UID                                                                                                                        |
| `scene_id`       | Target scene UID                                                                                                                  |
| `observation`    | Frame (`image_bytes` + baseline `intrinsics` if known), `point_cloud_bytes`, or `PTZSample`                                       |
| `prior_pose`     | Optional 4×4 initial guess + covariance (seeds local search / ICP)                                                                |
| `time_budget_ms` | Maximum wall-clock budget for solver execution                                                                                    |
| `intent`         | `LIVE` (ephemeral runtime pose) or `CANDIDATE_CALIBRATION` (operator/setup proposal, no publish)                                  |
| `solver_hint`    | `auto` (default) or an extensible registered solver capability/plugin ID (e.g., `kinematic`, `fiducial`, `visual`, `point_cloud`) |

Dispatcher behavior by `time_budget_ms`:

- **Ultra-low budget (`≤ 10 ms`)**: kinematic evaluation (`PTZ + Zoom`) or
  cached pose lookup only.
- **Near-realtime observation budget (`10–150 ms`)**:
  - `FIDUCIAL` (AprilTag detection + RANSAC PnP),
  - `VISUAL_FEATURE` in **local/prior-guided mode** (frustum-culled reference
    keyframes around `prior_pose` + lightweight sparse matching, skipping global
    NetVLAD scan if a tight prior exists, or top-`K` small retrieval),
  - `POINT_CLOUD` bounded-iteration GICP seeded with `prior_pose`.
- **Calibration / cold-relocalization budget (`150 ms – 10 s`)**:
  - Full global NetVLAD retrieval (`top-50`), dense/quadtree matching
    (QTA-LoFTR), multi-trial RANSAC PnP, or multi-scale coarse-to-fine ICP,
    plus diagnostic correspondences (`calibration_points_2d/3d`) when
    `intent == CANDIDATE_CALIBRATION`.

If the deadline expires before convergence or quality gates fail, Positioning
returns `PoseContext(valid=false, invalid_reason="no_pose_available" |
"invalid_pose", reason_detail="budget_exceeded" | "insufficient_matches" |
"reprojection_error_high")`.

### 5.5 Durable Baseline vs. Ephemeral Live Pose Policy

| Mode / Trigger                        | Publishes MQTT `positioning/pose/{id}`? | Writes Manager DB? | `pose_provenance` on `PoseContext`                                       |
| ------------------------------------- | --------------------------------------- | ------------------ | ------------------------------------------------------------------------ |
| Continuous telemetry (PTZ+Zoom)       | Yes (retained)                          | Never              | `{ "class": "live", "origin": "positioning.*" }`                         |
| Observation request (`intent=LIVE`)   | Optional / inline response              | Never              | `{ "class": "live", "origin": "positioning.*" }`                         |
| UI / CLI Auto Calibrate (`CANDIDATE`) | No (returned to caller for preview)     | Never              | Omitted (`"calibration"` stamped only if caller saves record in Manager) |

- If a sensor has `pose_locked: true` ([ADR 18](../adr/0018-camera-pose-provenance.md)),
  downstream consumers ignore `class: "live"` overrides, while
  `CANDIDATE_CALIBRATION` requests remain available to authorized operators in
  the calibration UI (subject to PTZ home-position guard `isPTZAwayFromHome`).

### 5.6 Scene Reference Acquisition, Caching, and Invalidation

Positioning eliminates caller-managed `/registration` by splitting scene
handling into **what the scene contains** vs. **how solvers search it**.

#### Stage 1: `SceneReferenceProvider` (What is pulled and when)

`SceneReference` is an immutable, solver-agnostic value object:

```python
@dataclass(frozen=True)
class SceneReference:
  scene_id: str
  version: str                         # monotonic / content-addressed digest
  mesh_or_map: GeometryAsset | None    # GLB mesh or scaled 2D ortho map
  fiducials_3d: tuple[Fiducial3D, ...] # tag family, ID, 3D pose/corners
  reference_views: tuple[PosedView, ...] # RGBD/RGB keyframes + K + pose
  sensors: Mapping[str, SensorBaseline]  # home pose_matrix, K, ptz_calibration
```

- **Compatibility with Mapping outputs**: Mapping remains separate from
  Positioning, but `PosedView` and `SensorBaseline` use the same coordinate
  frame, `scene_from_sensor` transform, intrinsics/distortion, covariance, and
  versioned estimate semantics as `PoseContext`. Mapping and Positioning pose
  estimates for the same camera or keyframe may differ; sharing compatible
  pose-estimate semantics lets downstream scene-state persistence
  ([ADR 13](../adr/0013-controller-breakdown-microservices.md)) reconcile both
  sources of evidence without treating either producer as authoritative state.

- **At service startup**: `SceneReferenceProvider` queries all active scenes and
  configured sensors, builds `SceneReference(scene_id, v0)`, and enqueues index
  materialization.
- **On scene / sensor change**:
  - Camera baseline or `ptz_calibration` change (`scenescape/cmd/camera/config/{id}`):
    updates `sensors[id]` immediately (sub-second reload; kinematic `SolverIndex`
    re-validates without rebuilding heavy scene visual/mesh indices).
  - Scene geometry / dataset change (`scenescape/cmd/scene/update` or database
    update notification): produces `SceneReference(scene_id, vN+1)` and triggers
    background re-indexing.
- **Transitional v1 compatibility inside `ManagerSceneReferenceProvider`**:
  while Manager still stores raw `map.glb` / `polycam.zip` and the 2D/3D UI
  expects AprilTag marker rows and `map_processed` in Manager's database, the
  Manager-backed provider unpacks the dataset, raycasts 3D AprilTag poses into
  `SceneReference.fiducials_3d`, and syncs those markers to Manager. When a
  dedicated scene-state persistence service supplies pre-structured geometry and
  fiducials, `PersistenceSceneReferenceProvider` replaces
  `ManagerSceneReferenceProvider` with zero solver changes.

#### Stage 2: `SolverIndexer` (What is cached and when it swaps)

| Cached artifact in `SolverIndex(scene_id, version)`       | Used by solver | Invalidated when                                   |
| --------------------------------------------------------- | -------------- | -------------------------------------------------- |
| Validated `PTZCalibration` + `home_pose` + zoom LUT       | `S_KIN`        | `calibration_version` changes for that `source_id` |
| 3D fiducial corner table (`tag_id → corners_scene`)       | `S_TAG`        | `SceneReference` geometry / `fiducials_3d` changes |
| Global descriptor DB (`NetVLAD`) + keyframe KP/depth      | `S_VIS`        | `SceneReference.reference_views` or mesh changes   |
| Downsampled scene point cloud + surface normals + KD-tree | `S_ICP`        | `SceneReference.mesh_or_map` changes               |

**Update lifecycle**:

1. `SolverIndexer` runs in a bounded background process pool. Large immutable
   index artifacts (such as NetVLAD `.h5` descriptors and sampled `.ply` clouds)
   are keyed on disk by `(scene_id, content_hash)` so container restarts reuse
   warm indices without recomputing.
2. While `SolverIndex(scene_id, vN+1)` is building, hot-path requests continue
   reading `SolverIndex(scene_id, vN)` lock-free.
3. Once `vN+1` passes validation, the cache pointer swaps atomically to `vN+1`
   and `vN` is garbage-collected once in-flight readers complete.
4. Every emitted `PoseContext` stamps `scene_reference_version: vN+1` so
   downstream consumers and diagnostics know the exact scene version against
   which the pose was resolved.
5. During cold startup before `v0` finishes indexing for a heavy modality (e.g.
   `VISUAL_FEATURE`), lightweight modalities (`S_KIN`, `S_TAG` once fiducials
   load) serve immediately, while requests requiring the unready index return
   `valid: false, reason_detail: "scene_index_warming"` (and readiness is
   reported per scene/capability on `/status`).

### 5.7 Transport and API Surface

1. **MQTT (asynchronous live fan-out — unchanged topic contract)**:
   - `scenescape/positioning/pose/{source_id}`: retained `PoseContext` (now
     supporting optional `optics` and `scene_reference_version`).
   - `scenescape/positioning/status/{resolver_id}`: retained status + LWT,
     extended with per-scene index readiness summary.
2. **gRPC (`scenescape.positioning.v1.PositioningService` — synchronous / inline
   observation path)**:
   - `ResolvePose(ResolvePoseRequest) returns (PoseContext)`: unary mTLS RPC
     carrying observation payload (or reference), `prior_pose`, `time_budget_ms`,
     and `intent`. Supports both inline observation enrichment ([ADR 13](../adr/0013-controller-breakdown-microservices.md))
     and low-latency on-demand relocalization.
   - `SubmitPTZSample(PTZSample) returns (SubmitPTZSampleAck)`: retained from
     `ptz.proto` for external telemetry producers.
   - `GetSceneReadiness(SceneReadinessRequest) returns (SceneReadinessResponse)`:
     reports active `scene_reference_version` and warm solver capabilities per
     scene.
3. **Transitional Manager REST / Socket.IO Compatibility Shim**:
   - During migration, Positioning exposes a thin HTTP/Socket.IO adapter for the
     legacy `/v1/cameras/{id}/calibration`, `/v1/perceptual-sensors/{id}/localization`,
     and `/v1/scenes/{id}/registration` endpoints (turning `registration` into
     an idempotent check/trigger on `SolverIndexer` status and mapping
     `CANDIDATE_CALIBRATION` `PoseContext.pose.matrix_4x4` back to
     `quaternion` + `translation` + correspondences for the existing Manager JS
     UI).
   - Once Manager UI reads `PoseContext` directly and observes scene index
     readiness from status, the compatibility shim and `/api/v1/autocalibration/`
     proxy alias are removed.

### 5.8 Workload Isolation and Deployment Profiles

To prevent heavy visual indexing from starving 5 Hz PTZ polling:

- **Realtime telemetry & RPC process**: handles PTZ telemetry polling,
  in-memory `S_KIN` math (< 0.5 ms), MQTT publish, and gRPC ingress/deadline
  tracking without blocking on CPU/GPU vision kernels.
- **Isolated CPU/GPU Solver Workers**: `S_TAG`, `S_VIS`, `S_ICP`, and third-party
  solver plugins execute in separate OS worker processes with bounded admission
  queues. Because Python future cancellation alone does not interrupt an
  in-flight native C++/OpenCV/PyTorch call, per-request `time_budget_ms` is
  enforced at two levels:
  1. **Cooperative stage-boundary checks**: multi-stage solvers check remaining
     budget before each stage (e.g., global retrieval → local feature matching →
     RANSAC PnP / coarse-to-fine ICP) and abort early with `budget_exceeded`.
  2. **Hard supervisor backstop**: if a worker process fails to return within
     `time_budget_ms` plus a small grace window, the supervisor returns
     `budget_exceeded` to the caller immediately and terminates + respawns the
     wedged/overrunning worker process so pool capacity is reclaimed cleanly.
- **Background Indexer Worker**: low-priority isolated OS process (`nice` / CPU
  quota bounded) for `SceneReferenceProvider` unpacking and `SolverIndexer`
  materialization.
- **Capability Profiles (`POSITIONING_CAPABILITIES`)**: configurable set
  (`kinematic`, `fiducial`, `visual_feature`, `point_cloud`). If
  `visual_feature` is disabled, the NetVLAD model init container/sidecar is
  skipped automatically.

## 6. Alternatives Considered

| Alternative                                                              | Why rejected                                                                                                                                                        |
| ------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Keep `autocalibration` for visual/ICP and add Zoom only to `positioning` | Leaves visual relocalization on a separate contract (`quaternion`+`translation`), prevents hybrid visual+PTZ drift verification, duplicates scene I/O.              |
| Delegate archive/fiducial extraction to `mapping` right now              | `mapping` is an optional neural reconstruction service; requiring it for AprilTag/Polycam extraction adds network hops when Positioning already indexes the assets. |
| Block observation RPCs while building solver indices on cache miss       | Violates bounded-latency SLA and causes cascading timeouts on scene updates; background build + atomic `vN → vN+1` swap keeps hot path predictable.                 |
| Always include `optics` in every `PoseContext`                           | Doubles payload size on 5 Hz fixed-zoom PTZ streams with static data; optional `optics` (present on dynamic/estimated intrinsics) stays under guard budgets.        |

## 7. Risks and Mitigations

| Risk                                                                                       | Mitigation                                                                                                                                       |
| ------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Heavy HLoc/ICP jobs starve 5 Hz PTZ polling or overrun `time_budget_ms` inside native code | Isolate CV solvers and `SolverIndexer` in separate OS processes; enforce stage-boundary deadline checks plus worker kill-and-recycle on overrun. |
| Unified Docker image grows large due to PyTorch / HLoc / Open3D dependencies               | Use multi-stage Docker targets (`positioning-slim` for kinematic/fiducial vs full `positioning`) or gated model sidecars via capability flags.   |
| Zoom intrinsics curve drift or unmodeled focus-breathing degrades projection               | Require measured per-camera `zoom` calibration blocks with RMS validation gates (`ptz_calibration` v2) and fail closed while zoom is slewing.    |
| Legacy UI breaks when `/scenes/{id}/registration` becomes automatic                        | Keep `/scenes/{id}/registration` as a thin compatibility status/trigger shim until `calibration.js` migrates to Positioning readiness events.    |

## 8. Rollout / Migration Plan

1. **Phase 1 — Consumer-First Schema Update & Package Consolidation**:
   - Update closed `pose_context` schemas (`additionalProperties: false`
     preserved) in `controller/src/schema/metadata.schema.json` and
     `tracker/schema/pose-context.schema.json`, plus `positioning_schema_guards`
     and consumer parsers, to accept integer `schema_version` `1` and `2`
     (adding optional `optics`, `covariance_6x6`, `scene_reference_version`,
     `mode`, and `pose_provenance`; optional closed-`quality` fields
     `inlier_ratio` and `angular_uncertainty_deg`; extending the closed
     `reason_detail` enum with `budget_exceeded`, `scene_index_warming`,
     `insufficient_matches`, and `reprojection_error_high`; accepting
     `scene_from_camera` and `scene_from_sensor` in `transform_direction`).
     Publish `schema_version: 2` on MQTT only once updated consumers are
     deployed.
   - Port solver engines (`atag`, `markerless/reloc`, `point_cloud`) into
     `positioning/src/positioning/solvers/` behind the common solver interface
     and `time_budget_ms` dispatcher.
2. **Phase 2 — `SceneReferenceProvider` & `SolverIndexer`**:
   - Implement `ManagerSceneReferenceProvider` and content-addressed
     `SolverIndexer` with startup hydration, MQTT invalidation, and atomic
     version swap.
   - Expose the REST/Socket.IO compatibility shim on `positioning` and point
     Manager's `/api/v1/autocalibration/` reverse proxy to `positioning`.
3. **Phase 3 — PTZ + Zoom Solver**:
   - Extend `ptz_calibration.schema.json` with optional `zoom` optics/backlash
     curves, zoom settle gating in `PTZResolver`, and `PoseContext.optics`
     consumption in Controller and Observation Processor.
4. **Phase 4 — Retire `autocalibration` Service**:
   - Migrate Manager UI (`calibration.js`, `scenecamera.js`) to consume
     `PoseContext` and scene readiness directly.
   - Remove the `autocalibration` Compose service, Helm deployment, Makefile
     image target, and legacy compatibility routes.

## 9. Testing & Monitoring

- **Contract & Guard Unit Tests**: schema + `positioning_schema_guards` coverage
  for `PoseContext` with and without `optics`, invalid focal lengths, non-rigid
  matrices, and `covariance_6x6` validation.
- **Solver Parity Tests**: verify ported AprilTag, markerless HLoc, and
  point-cloud ICP solvers match existing `tests/sscape_tests/autocalibration/`,
  `markerless/`, and functional accuracy thresholds, outputting equivalent
  `matrix_4x4` poses.
- **Time-Budget & Isolation Tests**: inject concurrent long-budget `S_VIS`
  requests and scene re-indexing while asserting 5 Hz `S_KIN` polling experiences
  zero dropped sequences or jitter beyond threshold.
- **Zoom Conformance Vectors**: extend `tests/data/ptz/dwell_conformance.json`
  with zoom slew/settle transitions and zoom-interpolated `K`/distortion checks.
- **Metrics & Health**: per-solver latency histograms, `budget_exceeded` counters,
  active `scene_reference_version` gauge per scene, and indexer build duration /
  failure counters.

## 10. Open Questions

- **Single image vs. `positioning` + `positioning-lite` image variants**:
  whether edge deployments prefer a single full image (with optional NetVLAD
  init container disabled) or two build targets (`kinematic+fiducial` vs `full`)
  in CI.
- **Autofocus interaction with Zoom**: whether supported PTZ cameras exhibit
  material focal-length variation from autofocus at fixed zoom stops, or if a
  zoom-only curve (`K(zoom)`) meets the reprojection RMS gate across working
  distances.

## 11. References

- [ADR 21 — Unified Positioning Service and Consolidated Pose Contract](../adr/0021-unified-positioning-service.md)
- [ADR 13 — Controller Breakdown into Functionality-Aligned Microservices](../adr/0013-controller-breakdown-microservices.md)
- [ADR 18 — Camera Pose Provenance (`class` + `origin`)](../adr/0018-camera-pose-provenance.md)
- [PTZ Pose, v1 Capability of the Positioning Service](./ptz-camera-pose-service.md)
- [Positioning PTZ v1: Contracts Reference](./positioning-ptz-contracts.md)
- [Observation Processor Service](./observation-processor-service.md)
