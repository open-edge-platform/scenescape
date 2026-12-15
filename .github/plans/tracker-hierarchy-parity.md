<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Plan: Scene Hierarchy Parity for the C++ Tracker Service

- **Status**: draft for review, revision 3 (2026-12-15). Plan only; this document changes
  no product or test code. Revision 3 keeps the architecture and trims delivery and tests
  to what delivers function or protects new behaviour ([Section 6](#6-phased-delivery)).
- **Goal**: functional parity with the legacy Scene Controller hierarchy, so that hierarchy
  stops blocking the move of `DEPLOY_PROFILES` from `controller` to `tracker`.
- **Design rule**: the smallest change that reaches parity, is easy to maintain, and does
  not bend the Tracker's data-oriented, time-chunked pipeline.
- **Parent plan**: the Tracker feature parity plan
  ([PR #2316](https://github.com/open-edge-platform/scenescape/pull/2316), draft). This
  document is the detail of its "Scene hierarchy" change and follows its guardrails: two
  kinds of input, two pipelines, common track structures, no change to RobotVision.
- **Decision record**:
  [ADR 21 (proposed)](../../docs/adr/0021-scene-hierarchy-on-tracker-service.md).

Citations use paths from the repository root and `file::function` where a function exists.
Section numbers 3 to 10 follow the eight items of the task brief.

## 1. Summary

The design is in [ADR 21](../../docs/adr/0021-scene-hierarchy-on-tracker-service.md)
(Decision, sections 1 to 9). This section keeps the cost and the data flow.

### What it costs

| Component          | Change                                                                                                                                                          | New configuration                                                                                         |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| Tracker (C++)      | Load child links, subscribe per link, parse track messages, carry track batches in the time chunk, a track transform, a per-source table, a deduplication stage | None to start: two existing options are reused ([Section 5.2](#52-tracker-configuration-and-environment)) |
| RobotVision        | None                                                                                                                                                            | None                                                                                                      |
| Analytics (Python) | Publish `external/`, republish child events, host the remote-child relay (code copied from the Controller)                                                      | One flag, default off                                                                                     |
| Controller         | None. Event republish and the remote relay are copied into Analytics, not moved                                                                                 | None                                                                                                      |
| Manager            | None                                                                                                                                                            | None                                                                                                      |
| New service/image  | None                                                                                                                                                            | None                                                                                                      |

### Data flow between stacks

```mermaid
flowchart LR
  subgraph child["Child scene stack"]
    CC[Cameras] -->|data/camera| CT[Tracker]
    CT -->|data/scene/child| CA[Analytics]
  end
  subgraph parent["Parent scene stack"]
    PC[Cameras] -->|data/camera| PT[Tracker]
    PT -->|data/scene/parent| PA[Analytics]
  end
  CA -->|external/child/type| PT
  CA -->|event/.../child/...| PA
  PA -->|event/.../parent/...| OUT[Consumers]
  PA -->|external/parent/type| UP[Grandparent Tracker]
```

The diagram shows the logical flow. In a local hierarchy both scenes are served by the
same Tracker and the same Analytics process, and the child's data reaches the parent
scope through the broker. The Manager forbids cycles, so this cannot loop.

For a remote child, the parent's Analytics copies the remote broker's
`external/{remote_child_id}/+` onto the local broker unchanged. From there on, the Tracker
treats local and remote children identically.

The two pipelines inside the parent Tracker are drawn in
[ADR 21, Decision 2](../../docs/adr/0021-scene-hierarchy-on-tracker-service.md).

## 2. Verified current state

### 2.1 Legacy Controller

- **Child publish.** `controller/src/controller/scene_controller.py::publishExternalDetections`
  publishes every scene, roots included, on `DATA_EXTERNAL`, rate-limited by
  `1/scene.external_update_rate`. It removes `source_id`, `pose` and `track` from the
  envelope and builds objects with
  `scene_common/src/scene_common/detections_builder.py::buildDetectionsList(include_sensors=True, attach_reid_provenance=True, …)`.
  The ReID policy comes from `scene_controller.py::_hierarchyReidPublishPolicy`.
- **Parent ingest.** `scene_controller.py::updateSubscriptions` subscribes once to the
  `external/+/+` wildcard. `_processMovingObjectMessage` drops the instance's own root
  publishes through `_isOwnHierarchyEcho`, then `_handleChildSceneObject` resolves the
  sender (local by scene uid, remote by `remote_child_id`, with
  `_parentUidForRemoteChild` as recovery) and calls
  `controller/src/controller/scene.py::processSceneData`.
- **Transform.** `scene.py::_sceneObservationToWorld` multiplies `translation` by
  `pose.pose_mat` and composes `rotation` with the pose rotation. `size` is not touched. An
  object with both `lat_long_alt` and `translation` makes the whole message invalid.
  `_subscribeLocalChildLink` sets `cameraPose = CameraPose(info['transform'], None)` and
  `retrack` from the link row.
- **Retrack.** `scene.py::createMovingObjectsForSceneData` routes objects to the tracker
  (`retrack=True`) or to `already_tracked_objects` (`retrack=False`).
  - `retrack=True`: the parent's tracker treats child objects as detections. It filters
    them again and publishes only `get_reliable_tracks()`
    (`controller/src/controller/ilabs_tracking.py::trackCategory`).
  - `retrack=False`: `scene.py::_promoteTrustedChildState` copies `rotation`,
    `angular_velocity` and `uncertainty`. `ilabs_tracking.py::mergeAlreadyTrackedObjects`
    matches by `oid`, keeps the child ID (`setGID(obj.oid)`), and keeps unreported objects
    for `MAX_UNRELIABLE_TIME` (0.3333 s, `controller/src/controller/tracking.py`).
- **Visibility.** `scene.py::finishProcessing` calls `_updateVisible(objects + already_tracked_objects)`,
  so both paths get the parent's cameras.
- **Remote children.** `controller/src/controller/child_scene_controller.py` opens a second
  MQTT client with the link's host and credentials, forwards `external/` and events,
  stores the retained catalogs through `updateChildScene(link, {cached_*})`, and answers
  on `SYS_CHILDSCENE_STATUS` (`publishStatus`).
- **Events.** `scene_controller.py::republishEvents` re-topics a child event to the parent
  scene, transforms objects (`transformObjectsinEvent`) and metadata
  (`scene_common/src/scene_common/transform.py::applyChildTransform`), and builds the
  `from_child_scene` chain (`"Parent > Child"`).
- **Link changes.** `scene_controller.py::handleDatabaseMessage` updates the cache and
  subscriptions in place. Nothing restarts.

### 2.2 Tracker Service

- **No hierarchy and no `external/` ingest of any kind.** `tracker/src/message_handler.cpp`
  subscribes per registered camera (`TOPIC_CAMERA_SUBSCRIBE_PATTERN`) and to
  `TOPIC_DATABASE_UPDATE`. `tracker/src/api_scene_loader.cpp::load` ignores `parent`,
  `children` and `transform`. `tracker/inc/scene_registry.hpp` maps cameras to scenes only.
- **A camera-less parent cannot be loaded.** `tracker/schema/scene.schema.json` requires
  `cameras` with `minItems: 1`, and `ApiSceneLoader::load` skips invalid scenes with a
  warning.
- **Buffering is keep-latest per `(scope, camera_id)`** (`tracker/inc/time_chunk_buffer.hpp`),
  dispatched per chunk to one worker per `TrackingScope{scene_id, category}`
  (`tracker/inc/tracking_types.hpp`).
- **A scope gets a chunk only when it has buffered input.**
  `tracker/src/time_chunk_scheduler.cpp::run` dispatches the scopes returned by
  `buffer_.pop_all()` and no others.
- **The worker publishes confirmed tracks only, once per chunk.**
  `tracker/src/tracking_worker.cpp::match_and_convert` takes `tracker_.getReliableTracks()`.
  `process_chunk` then always publishes, also an empty list.
- **Published z is the footprint base in both observation-processing modes**
  (`tracker/inc/z_reference.hpp`), so the scene's own tracks and child tracks are
  comparable.
- **Sensor-frame 3D detections already work.** `tracker/schema/camera-data.schema.json`
  accepts `translation` + `size` (+ `rotation`) instead of `bounding_box_px`, and
  `tracker/src/coordinate_transformer.cpp` moves them with the camera pose. This is what
  the rejected option (i) of
  [Section 4.3](#43-inside-the-tracker-how-child-tracks-are-handled) would use.
- **One broker, no credentials.** `tracker/inc/config_loader.hpp::MqttConfig` has host,
  port, `insecure` and TLS only.
- **Every database message restarts the service.**
  `message_handler.cpp::handleDatabaseUpdateMessage` calls the shutdown callback;
  `tests/compose/compose.tracker.yml` restarts the container (`restart: on-failure`).
- **The scene-data schema is already loaded.** `message_handler.cpp` reads
  `scene-data.schema.json` (`SCENE_SCHEMA_FILE`) next to the camera schema.

### 2.3 Analytics

- `analytics/src/analytics/service.py::handleSceneDataMessage` treats each
  `data/scene/{scene}/{type}` message as the complete object set, applies ReID identities,
  recomputes visibility (`analytics/src/analytics/adapters/scene_model.py::_updateVisible`),
  runs events and publishes (`publishDetections` → `publishRegulatedDetections`,
  `publishRegionDetections`).
- It publishes the retained child catalogs (`publishTripwiresForScene`,
  `publishRoisForScene`, `publishSensorsForScene`) and handles database messages in place
  (`handleDatabaseMessage`, `updateSubscriptions`).
- It does not publish `DATA_EXTERNAL` and has no event republish.
- `scene_model.py` already hydrates `parent`, `cameraPose` from `transform`, `retrack`,
  `children` and `external_update_rate`.
- Tracker-path objects carry no embedding: the comment in
  `detections_builder.py::_addReid` states "Tracker supplies only reid_sighting to
  reid-service, leaving aobj.reid empty in Analytics".

### 2.4 Where code and documentation disagree

| #   | Documentation says                                                                                                         | Code says                                                                                                                                                                                                                                          |
| --- | -------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| D1  | `docs/design/tracker-service.md` lists the subscription `scenescape/data/camera/+`                                         | `message_handler.cpp::start` subscribes one topic per registered camera                                                                                                                                                                            |
| D2  | `docs/design/tracker-service.md` non-goal: "Kubernetes deployment — Docker Compose only"                                   | `kubernetes/scenescape-chart/templates/tracker/deployment.yaml` exists (gated by `tracker.enabled`)                                                                                                                                                |
| D3  | ADR 15 and `controller/Agents.md` point to `controller/src/controller/detections_builder.py`                               | The file is `scene_common/src/scene_common/detections_builder.py`                                                                                                                                                                                  |
| D4  | `.github/skills/testing/references/functional-tests.md` lists NEX-T21928–21932 and NEX-T21925 for the hierarchy ReID tests | `tests/functional/test_hierarchy_reid_db_scope.py` uses NEX-T27151–27155; `test_hierarchy_reid_enrollment.py` uses NEX-T28651–28653                                                                                                                |
| D5  | ADR 16: "Root scenes must not emit hierarchy echoes onto the external topic"                                               | `publishExternalDetections` publishes for every scene; echoes are dropped on ingest (`_isOwnHierarchyEcho`). NEX-T28651 subscribes to the parent's `DATA_EXTERNAL`                                                                                 |
| D6  | Docstring of `tests/functional/test_child_scene_event_propagation.py` credits Analytics with the republish                 | The republish is `scene_controller.py::republishEvents`                                                                                                                                                                                            |
| D7  | Compose puts `reid-service` in the `tracker` profile (`sample_data/compose/compose.dl-streamer-example.yml`)               | Helm fails when `tracker.enabled` and `reid.enabled` are both true (`templates/tracker/deployment.yaml`)                                                                                                                                           |
| D8  | `.github/skills/test-verification-gate/SKILL.md` names `make rebuild-controller` and `make rebuild-manager`                | The root `Makefile` has no such targets. Images build with `make <service>` (`$(IMAGE_FOLDERS)`) or `make -C <service> rebuild` (`common.mk`)                                                                                                      |
| D9  | Legacy ingest is described as accepting `lat_long_alt` child objects (`scene.py::_sceneObservationToWorld` converts them)  | The legacy publisher never sends them alone: `prepareObjDict` always writes `translation`, and `_addLLA` adds `lat_long_alt` when the scene has `output_lla`. Ingest rejects that combination. As read from the code; no end-to-end test covers it |

D5 and D9 affect the design and are picked up in [Section 10](#10-risks-and-open-questions).

### 2.5 Work in flight

Checked on 2026-12-11. All of it is unmerged and may change.

| Item                                                                                                   | State                                                | What it means for this plan                                                                                                                                                                                                                                                                                                                                                                                   |
| ------------------------------------------------------------------------------------------------------ | ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Tracker feature parity plan, [PR #2316](https://github.com/open-edge-platform/scenescape/pull/2316)    | Draft                                                | Parent plan. Orders the work as PTZ, scene hierarchy, external agents and handheld, SPP libraries, and sets the guardrails this plan follows. Its scene-hierarchy section is still empty; this plan fills it                                                                                                                                                                                                  |
| External agents in the Tracker, [PR #1984](https://github.com/open-edge-platform/scenescape/pull/1984) | Draft; the parent plan calls it "an outdated subset" | Already holds a trusted-track path: external batches in the time-chunk buffer, a track table in the worker (`update_external_tracks`) and empty "aging" chunks from the scheduler (`dispatchExternalAgingChunks`). It subscribes to `scenescape/external/+/+` and leaves child-hierarchy ingestion to the Controller. Hierarchy comes first in the parent plan, so this plan builds the common pieces (OQ-10) |
| Geospatial scene hierarchy, [PR #2265](https://github.com/open-edge-platform/scenescape/pull/2265)     | Draft                                                | Changes Manager child links (`models.py`, `serializers.py`, migration `0015_childscene_placement.py`). The link loader of PR 2.1 must be checked against it                                                                                                                                                                                                                                                   |
| ADR numbering                                                                                          | PRs #1516, #2101 and #2265 each add an ADR 0020      | This plan's ADR is numbered 21                                                                                                                                                                                                                                                                                                                                                                                |

## 3. Parity matrix

Status is the C++ path today (Tracker plus Analytics, `tracker` profile). Class: **M** =
must-have, **D** = deferrable, **X** = dropped on purpose. Test IDs `H-nn` are the new
tests in [Section 7.4](#74-new-black-box-tests).

### Child publish

| #   | Legacy behaviour                                             | Python location                                                            | C++ status | Proposed design                                                                                    | Proving tests                    | Class                  |
| --- | ------------------------------------------------------------ | -------------------------------------------------------------------------- | ---------- | -------------------------------------------------------------------------------------------------- | -------------------------------- | ---------------------- |
| P1  | Scene publishes tracked objects on `external/{scene}/{type}` | `scene_controller.py::publishExternalDetections`                           | Absent     | Analytics publishes from `publishDetections` when the hierarchy flag is on                         | NEX-T21707                       | M                      |
| P2  | Rate limit by `external_update_rate`                         | Same function, `shouldPublish(…, 1/scene.external_update_rate)`            | Absent     | Same call in Analytics (`service.py::shouldPublish` exists)                                        | NEX-T21709                       | M                      |
| P3  | Sensor readings on published objects                         | `buildDetectionsList(include_sensors=True)`                                | Partial    | Reuse the same builder call; Analytics already does this for regulated output                      | Analytics unit test              | M                      |
| P4  | `source_id`, `pose`, `track` removed from the envelope       | `publishExternalDetections`                                                | Absent     | Same three `pop` calls in the Analytics port                                                       | NEX-T21707 plus a negative check | M                      |
| P5  | ReID policy `will_enroll` / `withhold` / `passthrough`       | `_hierarchyReidPublishPolicy`, `detections_builder.py::_gateReidEmbedding` | Absent     | C++ `external/` never carries an embedding (always "withhold"). Provenance moves to `reid-service` | NEX-T28657; rest in Section 8    | Withhold M; the rest D |
| P6  | Root scenes publish too                                      | `publishExternalDetections` (no parent check)                              | Absent     | Keep. Harmless because parents subscribe selectively; needed for multi-level                       | Analytics unit test              | M                      |

### Parent ingest

| #   | Legacy behaviour                                    | Python location                                                                         | C++ status | Proposed design                                                                                                                      | Proving tests                        | Class |
| --- | --------------------------------------------------- | --------------------------------------------------------------------------------------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------ | ----- |
| I1  | Receive child data                                  | `updateSubscriptions` (wildcard), `_processMovingObjectMessage`                         | Absent     | `MessageHandler` subscribes `external/{publisher_id}/+` for each loaded link                                                         | NEX-T21491, H-08                     | M     |
| I2  | Drop own root-scene echo                            | `_isOwnHierarchyEcho`                                                                   | Not needed | Cannot happen: an unlinked publisher has no binding, so its messages are never used. Kept as observable behaviour                    | H-08 (negative)                      | X     |
| I3  | Resolve sender to parent; drop unknown senders      | `_handleChildSceneObject`                                                               | Absent     | Lookup table `publisher_id → (parent scene, transform, retrack)` built at load                                                       | H-08, NEX-T21482, unit               | M     |
| I4  | Recover a missing parent for a remote child         | `_parentUidForRemoteChild`                                                              | Not needed | Link rows from `GET scenes/child` always carry `parent`                                                                              | Unit                                 | X     |
| I5  | Move translation and rotation into the parent frame | `scene.py::_sceneObservationToWorld`                                                    | Absent     | Track transform per link in the track pipeline: position, rotation and velocity, with the Euler convention of camera extrinsics      | NEX-T10439, H-02                     | M     |
| I6  | Transform given as matrix, euler or quaternion      | Manager normalises into `cameraPose` (`manager/…/serializers.py::ChildSceneSerializer`) | Not needed | Tracker reads only the normalised `{translation, rotation, scale}`. No type-specific C++                                             | H-02 (parametrized over three types) | M     |
| I7  | `lat_long_alt` child objects converted to ECEF      | `_sceneObservationToWorld`, `convertLLAToECEF`                                          | Absent     | Not ported. Hierarchy objects always carry `translation`; the Tracker uses it and ignores `lat_long_alt`. Geospatial input is ADR 16 | Unit; see D9                         | D     |
| I8  | Stale child messages dropped by lag                 | `_processMovingObjectMessage` (`max_lag`, `rewrite_bad_time`)                           | Partial    | Existing `max_lag_s` check applies to child messages too                                                                             | H-15                                 | M     |

### Retrack

| #   | Legacy behaviour                                                                                 | Python location                                                    | C++ status | Proposed design                                                                                        | Proving tests                | Class |
| --- | ------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------ | ---------- | ------------------------------------------------------------------------------------------------------ | ---------------------------- | ----- |
| R1  | `retrack=True`: the parent assigns its own IDs                                                   | `createMovingObjectsForSceneData` → `tracker.trackObjects`         | Absent     | Track pipeline: each child track gets a parent ID, kept while the track lives                          | NEX-T21493, H-03             | M     |
| R2  | `retrack=True`: an object seen by several sources is one object, with one ID through handover    | Legacy tracker association                                         | Absent     | Deduplication stage                                                                                    | H-03, service tests          | M     |
| R3  | `retrack=False`: child ID kept                                                                   | `mergeAlreadyTrackedObjects` (`setGID(obj.oid)`)                   | Absent     | Track pipeline: ID copied verbatim                                                                     | NEX-T21492, NEX-T21708, H-02 | M     |
| R4  | `retrack=False`: rotation, angular velocity, uncertainty trusted                                 | `_promoteTrustedChildState`                                        | Absent     | Copied into the typed `Track`; rotation composed with the link rotation                                | H-02                         | M     |
| R5  | `retrack=False`: unreported objects kept for 0.333 s                                             | `mergeAlreadyTrackedObjects`, `MAX_UNRELIABLE_TIME`                | Absent     | A child's latest set is held until replaced, or for `max_unreliable_time_s` when the child goes silent | H-06                         | M     |
| R6  | `retrack=False`: velocity published as `[0, 0, 0]`                                               | `moving_object.py` (`self.velocity = None`), `_normalizedVelocity` | Absent     | Rotate and scale the child velocity (OQ-1, decided); the zero is not reproduced                        | H-02 (Tracker only)          | M     |
| R7  | Toggle `retrack` at runtime                                                                      | `handleDatabaseMessage` (in place)                                 | Absent     | Restart on `cmd/database` reloads the link                                                             | NEX-T21494, H-08             | M     |
| R8  | `retrack=True`: the parent filters child objects again and confirms them again before publishing | `ilabs_tracking.py::trackCategory` (`get_reliable_tracks`)         | Absent     | Not ported. Child state is published as reported, without a second confirmation delay                  | H-02 (convergence bound)     | X     |

### Visibility, events, remote children, topology

| #   | Legacy behaviour                                                                         | Python location                                                     | C++ status | Proposed design                                                                                                                         | Proving tests                             | Class |
| --- | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------- | ---------- | --------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- | ----- |
| V1  | Parent visibility for retracked and trusted objects                                      | `scene.py::finishProcessing`, `_updateVisible`                      | Present    | Analytics recomputes visibility for every object in parent `data/scene`. Tracker does not forward child `visibility` or `camera_bounds` | Analytics unit test                       | M     |
| E1  | Child's own region and sensor events                                                     | Controller analytics                                                | Present    | Analytics generates them from `data/scene` in the `tracker` profile                                                                     | NEX-T21477–21479 (child side)             | M     |
| E2  | Child events republished on the parent topic, transformed, with `from_child_scene` chain | `republishEvents`, `transformObjectsinEvent`, `applyChildTransform` | Absent     | Copy the logic into Analytics, which subscribes to child event topics when the flag is on                                               | NEX-T21477–21483, 29236, 29237            | M     |
| E3  | Parent regions triggered by child objects                                                | Controller analytics on parent objects                              | Present\*  | Falls out once child objects appear in parent `data/scene`                                                                              | Existing Analytics region logic           | M     |
| M1  | Remote child data over a second broker                                                   | `child_scene_controller.py`                                         | Absent     | Relay in Analytics republishes remote `external/` on the local broker                                                                   | H-07                                      | M     |
| M2  | `SYS_CHILDSCENE_STATUS`                                                                  | `child_scene_controller.py::publishStatus`                          | Absent     | Copy of the class, hosted by Analytics                                                                                                  | H-07                                      | M     |
| M3  | Remote catalogs cached in the link row                                                   | `child_scene_controller.py`, `updateChildScene(cached_*)`           | Partial    | Child side present (Analytics catalogs). Parent side comes with the relay; writes only on change                                        | H-07, copied unit tests                   | M     |
| T1  | One parent per scene, no cycles                                                          | Manager validation                                                  | Present    | Manager is shared by both stacks                                                                                                        | NEX-T10439 (REST checks)                  | M     |
| T2  | Multi-level hierarchies                                                                  | Recursion through `external/` at each level                         | Absent     | Same recursion: each level's Analytics publishes `external/`, each parent Tracker binds its children                                    | By composition of P1, P6 and I1–I5 (R-22) | M     |
| T3  | Mixed legacy and C++ stacks in one hierarchy                                             | Not applicable                                                      | Absent     | Works through the unchanged wire. Remote links only (one stack runs one tracker implementation)                                         | H-14                                      | M     |

\* Present in the sense that no new code is required once ingest lands.

### Intended differences from legacy

These are deliberate. Each is asserted on the Tracker stack only, or not asserted.

| Difference                                  | Legacy                                  | Tracker path                                                                     | Reason                                        |
| ------------------------------------------- | --------------------------------------- | -------------------------------------------------------------------------------- | --------------------------------------------- |
| State of `retrack=true` objects             | Estimated again by the parent's tracker | As reported by the child, or by the parent's own tracker when it sees the object | No double filtering (R8)                      |
| First appearance of a `retrack=true` object | After the parent's reliability gate     | In the first chunk after the child's message                                     | Same                                          |
| Velocity of `retrack=false` objects         | `[0, 0, 0]`                             | Child velocity in the parent frame                                               | OQ-1                                          |
| Child objects that stop being reported      | Kept 0.333 s each                       | Gone with the child's next message; kept 1.0 s when the child goes silent        | [Section 4.4](#44-how-the-tracker-side-works) |
| Link or `retrack` edit                      | Applied in place                        | Tracker restart; parent IDs reset                                                | Constraint C4                                 |
| Latency per hierarchy level                 | On arrival                              | Next chunk (up to 67 ms at 15 fps)                                               | Time chunking                                 |
| Embeddings on `external/`                   | ADR 15 provenance                       | None                                                                             | [Section 8](#8-reid-scope)                    |

## 4. Architecture decision

### 4.1 Constraints that decide it

| #   | Constraint                                                                                                                                                             | Source                                                                                        |
| --- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| C1  | `data/scene/{scene}/{type}` has one publisher and each message is the full object set. Analytics and `reid-service` both rely on this                                  | `service.py::handleSceneDataMessage`; `reid/src/reid/ingest.py` (subscribes `data/scene/+/+`) |
| C2  | Global identity, sensor readings and events are produced by Analytics, after the Tracker                                                                               | `service.py::handleSceneDataMessage`; `docs/design/reid-service.md`                           |
| C3  | The Tracker is distroless, has one MQTT client and no broker credentials                                                                                               | `tracker/inc/config_loader.hpp::MqttConfig`                                                   |
| C4  | The Tracker restarts on every database change                                                                                                                          | `message_handler.cpp::handleDatabaseUpdateMessage`                                            |
| C5  | Legacy stacks must keep working in the same hierarchy                                                                                                                  | Brief, mixed-hierarchy requirement                                                            |
| C6  | Services stay unaware of hierarchy specifics; a child is "pose + observations". Publishers own their topic and consumers bind                                          | ADR 13 (recursive hierarchy), ADR 16 (binding record)                                         |
| C7  | Observations and tracks take separate pipelines that merge after tracking. Track structures are common to child scenes and external agents. RobotVision is not changed | Parent plan (PR #2316), design guardrails                                                     |

### 4.2 Where hierarchy lives

| Option                                                                                | Verdict    | Reason                                                                                                                                                                                                                           |
| ------------------------------------------------------------------------------------- | ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| (a) Ingest and publish inside the Tracker                                             | Half taken | Ingest fits. Publish does not: the Tracker has no global ID, no sensors and no regions (C2), so its `external/` would differ from the legacy wire (C5). Remote children would need a second authenticated client in C++ (C3)     |
| (b) Child as an external publisher; Tracker consumes already-transformed observations | Half taken | The publisher model is taken as is. "Already transformed" is not: something would have to transform and republish, which is option (c). The Tracker resolves source poses itself, so the extra hop buys nothing                  |
| (c) Separate thin binder service                                                      | Rejected   | A new image, build target, publish approval, compose and Helm entry (`.github/skills/makefile/SKILL.md`). One more hop on the latency path. For `retrack=False` it would have to write into parent `data/scene`, which breaks C1 |
| Parent Tracker reads the child's `data/scene` directly                                | Rejected   | No global ID and no sensors on that topic (C2), not what legacy children publish (C5), no `external_update_rate`                                                                                                                 |
| Merge child objects in the parent's Analytics                                         | Rejected   | The parent's `data/scene` would no longer be the full set that `reid-service` and other consumers see (C1)                                                                                                                       |

**Decision.** Take the publisher model of (b) and the ingest half of (a):

- The child scene is an ADR 16 publisher on `external/{scene_uid}/{thing_type}`.
- The parent Tracker is the consumer-side binder for `static_child` links. Internally a
  link is a generic track source (`SourceBinding{publisher_id, transform, retrack}`), not
  a hierarchy concept. It is the static case of the parent plan's pose context, so
  external agents can reuse it.
- Analytics does the three jobs that need identity, sensors or a second broker.

### 4.3 Inside the Tracker: how child tracks are handled

A child sends tracks: objects that are already tracked in 3D and carry an ID. The
question is what the parent does with them.

| Option                                                                                     | Verdict   | Reason                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| ------------------------------------------------------------------------------------------ | --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| (i) Feed them to the observation pipeline as 3D detections (first draft; what legacy does) | Rejected  | Reuses the tracker and its merge across sources. But a confirmed child track waits again at every level, up to `max_unreliable_time_s` (1.0 s), because only `getReliableTracks()` is published. The filter derives velocity again from filtered positions and discards the child's velocity, rotation and uncertainty. The observation pipeline stops being sensor-only. Sources that track themselves do not fit (ADR 13, "Retracking redesign") |
| (ii) A second multi-object tracker over tracks                                             | Rejected  | It would filter and confirm the scene's own tracks a second time, and their IDs and ReID sightings would have to be carried through it. The most code                                                                                                                                                                                                                                                                                              |
| (iii) Track pipeline with pass-through only; ignore `retrack`                              | Rejected  | The simplest. But overlap between sources gives duplicates and there is no handover, so R2 fails                                                                                                                                                                                                                                                                                                                                                   |
| (iv) Track pipeline with a deduplication stage                                             | **Taken** | Child state is used as reported. One new, isolated stage. It is the parent plan's architecture, and external agents can use the same pipeline                                                                                                                                                                                                                                                                                                      |

**Decision.** Option (iv), delivered in two steps: the track pipeline first, then
deduplication. Deduplication is the only part that is new tracking behaviour instead of
reuse. It is proven by H-03, by one unit test per rule and by service tests. Its two
thresholds are tuned once with a dataset measurement
([Section 7.6](#76-threshold-measurement-on-a-dataset)).

### 4.4 How the Tracker side works

| Stage           | What happens                                                                                                                                                                                                                                                                   | Code touched                                                                       |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------- |
| Load            | `ApiSceneLoader` makes one more REST call, `GET scenes/child`, and attaches each row to its parent scene as `children: [{uid, retrack, transform}]`. `uid` is `child` for a local link and `remote_child_id` for a remote one. The file loader reads the same `children` array | `api_scene_loader.cpp`, `scene_loader.hpp`, `scene.schema.json`                    |
| Subscribe       | For each binding, subscribe `scenescape/external/{uid}/+`                                                                                                                                                                                                                      | `message_handler.cpp::start`                                                       |
| Parse           | A message from a bound publisher is a track message. Validate it against the already loaded `scene-data.schema.json`, apply the existing `max_lag_s` check, and copy an allow-list of fields into `Track` values, the structure of the Tracker's own output                    | `message_handler.cpp`                                                              |
| Rate regulation | The message becomes a track batch, buffered keep-latest per `(scope, publisher)` and dispatched in the same `Chunk` as the camera batches                                                                                                                                      | `time_chunk_buffer.hpp`, `time_chunk_scheduler.cpp`, `tracking_types.hpp`          |
| Transform       | The worker moves the batch into the scene frame with the link pose: position, rotation and velocity. Size is copied                                                                                                                                                            | New small track transform; reuses the Euler helper of `coordinate_transformer.cpp` |
| Hold            | The worker keeps the latest set per publisher (below)                                                                                                                                                                                                                          | `tracking_worker.cpp`, `time_chunk_scheduler.cpp`                                  |
| Merge           | `retrack=false` sets are appended as they are. `retrack=true` sets and the scene's own tracks go through deduplication (below)                                                                                                                                                 | `tracking_worker.cpp`, new deduplication unit                                      |
| Publish         | Unchanged: one message per scope and chunk                                                                                                                                                                                                                                     | None                                                                               |

**Fields copied** from a child object: `id`, category, `translation`, `rotation`,
`velocity`, `angular_velocity`, `size`, `confidence`, `metadata` without `reid`,
`uncertainty`. Child `visibility`, `camera_bounds`, `sensors`, `regions`, `lat_long_alt`
and any ReID field are not copied, because they describe the child scene.

**Held sets.** The worker of a scope keeps `publisher → {tracks, timestamp}`:

- A child message replaces that publisher's set. An empty message empties it.
- A set that is not replaced within `max_unreliable_time_s` is removed.
- While a scope holds any child tracks, the scheduler sends it a chunk on every tick,
  also when no new input arrived. Held sets therefore expire on time, and a parent
  without cameras publishes at the chunk rate and ends with one empty message. PR #1984
  uses the same mechanism for external tracks.
- There is no timer. Everything is evaluated when the scope processes a chunk.

**Deduplication.** A _member_ is one track of one source; the scene's own tracker counts
as one source. A _group_ is a set of members taken to be the same object. One track is
published per group.

1. **Scope.** The stage runs only in scopes that have at least one `retrack=true` source.
   All other scopes publish exactly as today.
2. **Same time.** Before distances are measured, a child track is moved to the chunk time
   with its own velocity. This is used for matching only. Distances are measured in the
   ground plane.
3. **Join.** A member without a group joins the nearest group within the merge radius
   that has no member from the same source. Candidate pairs are taken in order of
   distance. If no group fits, the member starts a new one. Two tracks of one source are
   never merged, because that source's tracker already told them apart.
4. **Stay.** A member stays in its group until it disappears or moves further than the
   release distance from the group's published position. Groups are never merged with
   each other, so two objects that pass close by keep their IDs.
5. **One state.** A group publishes the state of one member, unchanged: the scene's own
   track when it has one, otherwise the member it published last, otherwise the most
   recently updated member. Nothing is averaged or extrapolated.
6. **One ID.** A group started by an own track uses that track's ID, so nothing changes
   for objects that no child sees. A group started by a child track gets a new parent ID.
   The ID stays with the group while it has members and for the hold time after the last
   one left, so it survives handover between sources.
7. **Thresholds.** The merge radius is `tracking.association.birth_cluster_radius_m`
   (2 m by default). The release distance is 1.5 times the merge radius, a constant in
   code. Both are starting values, tuned by the measurement of
   [Section 7.6](#76-threshold-measurement-on-a-dataset).

The matcher is a few lines in the Tracker and works on `Track` values. RobotVision is not
changed: its `rv::tracking::match` takes `TrackedObject` and solves a full assignment,
which sticky membership makes unnecessary.

Until deduplication lands (Phase 3), every `retrack=true` track is its own group: it gets
a parent ID and is published. That is already the final behaviour for children that
overlap nothing.

### 4.5 Answers to the required questions

**How does `retrack=False` fit the RobotVision worker model?** It does not go through
RobotVision at all, which is the meaning of "trusted". Neither does `retrack=true` any
more. Track batches ride in the same buffer, chunk and worker as camera batches. The
worker runs the observation pipeline as today, then merges on `Track` values.

**Child data at `external_update_rate` against time-chunked processing.** Rate regulation
is keep-latest per source and chunk:

- Faster than the chunk rate (Manager default 30 Hz against `time_chunking_rate_fps` 15):
  the newest message per chunk wins. Superseded messages show up in the existing
  `tracker.time_chunking.duplicated_cameras` counter.
- Slower than the chunk rate: the parent keeps publishing the child's latest set until
  the next message replaces it. With default settings a child must publish at 1 Hz or
  more (`1 / max_unreliable_time_s`) for its objects to stay continuous in the parent, in
  both retrack modes. The legacy limit is about 3 Hz (0.3333 s in `tracking.py`).
- The parent publishes at its chunk rate whenever it has camera input or holds child
  tracks.

**Remote children from a distroless C++ service.** The Tracker never leaves its own
broker. A relay hosted by the parent's Analytics uses a copy of the Controller's `ChildSceneController`,
with callbacks instead of a Controller reference, and does four things:
republishes remote `external/{remote_child_id}/+` unchanged on the local broker, feeds
remote events into the event republish, writes catalogs to the link row, and
publishes `SYS_CHILDSCENE_STATUS`. Alternatives rejected: a second authenticated client
in C++ (new config, secrets and TLS surface in a distroless image), a static Mosquitto
bridge (not driven by the Manager, no status topic), a new service (cost of option c).

**Link changes while the Tracker restarts on every `cmd/database`.** The restart is the
mechanism. `ChildScene.save` and `delete` already send `cmd/database`
(`manager/src/manager/models.py::sendUpdateCommand`), so link, transform and `retrack`
edits reach the Tracker with no new code. Differences from legacy, which updates in
place:

- All IDs the parent assigned, to its own tracks and to child tracks, are reset by any
  database edit. IDs passed through with `retrack=false` are not.
- There is a gap of a few seconds in parent output.
- Remote catalog updates also write the link row and therefore also send `cmd/database`
  (`serializers.py::ChildSceneSerializer.create_update`). The relay must write a catalog
  only when it differs from the stored one, or every relay reconnect would restart the
  Tracker.

**Who publishes the child's `external/` when the child runs the C++ Tracker?** The child
stack's Analytics. Only there are global IDs, sensor readings and the regulated object
form available (C2). It needs one flag, because in the `controller` profile the
Controller already publishes `external/` and Analytics runs next to it
(`tests/utils/profiles.py::FULL_STACK`).

Open questions from ADR 13 and ADR 15 are listed in
[ADR 21, Open Questions and Relationship to other decisions](../../docs/adr/0021-scene-hierarchy-on-tracker-service.md).
Their answers that affect this plan are: child tracks are not tracked again, the per-link
`retrack` flag is kept, and cross-level ReID under `retrack=True` is deferred
([Section 8](#8-reid-scope)).

### 4.6 What bypasses the data-oriented, time-chunked design

| Item                                         | Bypass?                   | Note                                                                                                                                      |
| -------------------------------------------- | ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Track pipeline                               | Bypasses RobotVision only | Intended: tracks are not tracked again. Still buffered, chunked and published by the worker. No per-message publish                       |
| Deduplication                                | No                        | Runs in the worker at chunk time, on typed `Track` values, after the observation pipeline                                                 |
| Held sets and their expiry                   | No                        | Evaluated at chunk time; empty chunks come from the scheduler's normal tick. No timer thread                                              |
| Link changes                                 | No                        | Restart, as for every other configuration change                                                                                          |
| Remote children, events, `external/` publish | Not in the Tracker        | All in Analytics                                                                                                                          |
| Forwarding child data on arrival             | Deliberately not done     | It would bypass chunking. The price is up to one chunk period (67 ms at 15 fps) of extra latency per hierarchy level compared with legacy |

## 5. Contracts

### 5.1 Tracker schemas

| File                                     | Change                                                                                                                                                                                                          | Compatibility                                        |
| ---------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| `tracker/schema/scene.schema.json`       | Optional `children` array. Item: `uid` (required), `retrack` (default `true`), `transform {translation, rotation (Euler XYZ degrees), scale}` (default identity). `cameras` may be empty when `children` is not | Additive. Existing scene files stay valid            |
| `tracker/schema/config.schema.json`      | None                                                                                                                                                                                                            | Not applicable                                       |
| `tracker/schema/camera-data.schema.json` | None                                                                                                                                                                                                            | Not applicable                                       |
| `tracker/schema/scene-data.schema.json`  | No structural change. It becomes the input schema for `external/` as well; only the description text is updated                                                                                                 | Legacy child payloads already satisfy it (see below) |

Why legacy child payloads pass `scene-data.schema.json`: the required object fields are
`id`, `translation`, `velocity`, `size`, `rotation`. `detections_builder.py::prepareObjDict`
always writes the first four, and `rotation` defaults to `[0, 0, 0, 1]`
(`controller/src/controller/moving_object.py`). Objects and envelope allow additional
properties. The envelope fields `id`, `name`, `timestamp`, `objects` are asserted by
NEX-T21707.

### 5.2 Tracker configuration and environment

No new option and no new `TRACKER_*` variable to start. `tracker/inc/env_vars.hpp` and
`tracker/src/config_loader.cpp` are not touched. Two existing options are reused:

| Use                               | Option                                        | Default | Existing override                            |
| --------------------------------- | --------------------------------------------- | ------- | -------------------------------------------- |
| Hold time of a child's latest set | `tracking.max_unreliable_time_s`              | 1.0 s   | `TRACKER_MAX_UNRELIABLE_TIME_S`              |
| Merge radius of deduplication     | `tracking.association.birth_cluster_radius_m` | 2.0 m   | `TRACKER_ASSOCIATION_BIRTH_CLUSTER_RADIUS_M` |

- `max_unreliable_time_s`: PR #1984 already uses it as the hold time of external tracks,
  and the track pipeline should have one hold time for all sources. Legacy holds trusted
  objects for its constant of the same name (`MAX_UNRELIABLE_TIME`, in
  `mergeAlreadyTrackedObjects`). In `config.schema.json` the option is described as the
  time before a track becomes reliable, so its description must be extended.
- `birth_cluster_radius_m` is described in `config.schema.json` as the radius that groups
  one object seen by different cameras, which is the same question one level up.

Both options keep their first meaning, so tuning one changes two behaviours. If the
measurement of [Section 7.6](#76-threshold-measurement-on-a-dataset) shows that they need separate values, the remedy is one new group,
`tracking.track_sources` with `hold_time_s` and `dedup_radius_m`, and their `TRACKER_*`
overrides (OQ-2, OQ-8).

### 5.3 MQTT topics

| Topic                                              | Legacy                                   | After this plan (`tracker` profile)                                          |
| -------------------------------------------------- | ---------------------------------------- | ---------------------------------------------------------------------------- |
| `scenescape/external/{scene_uid}/{thing_type}`     | Published by Controller; wildcard ingest | Published by Analytics (flag on); parent Tracker subscribes per linked child |
| `scenescape/data/scene/{scene_uid}/{thing_type}`   | Published by Controller                  | Published by Tracker only; now also contains child-derived tracks            |
| `scenescape/event/…/{scene_uid}/…`                 | Controller republishes child → parent    | Analytics republishes child → parent (flag on)                               |
| `scenescape/sys/child/status/{scene_uid}`          | Controller (`ChildSceneController`)      | Analytics relay (flag on)                                                    |
| `scenescape/data/child/{tripwires,rois,sensors}/…` | Published retained                       | Unchanged; Analytics already publishes them                                  |
| `scenescape/cmd/database`                          | In-place update                          | Tracker restarts (unchanged); Analytics updates in place (unchanged)         |

No new topic and no new payload.

When external agents land, the Tracker may also hold a wildcard subscription on
`scenescape/external/+/+`, as PR #1984 does today. Nothing changes for hierarchy: a
message is a child's track message when its publisher has a link, whichever subscription
delivered it.

### 5.4 Other interfaces

- **Manager REST**: the existing `GET /api/v1/scenes/child` is read by the Tracker. The
  rows include `mqtt_username` and `mqtt_password`. The Tracker must read only `child`,
  `remote_child_id`, `parent`, `retrack` and `transform`, and must never log the response.
- **Analytics flag**: `--hierarchy` on `analytics/src/analytics-cmd` (final name in
  review), default off. Compose and Helm set it when the stack runs the Tracker instead
  of the Controller. It must stay off whenever a Controller uses the same broker,
  otherwise `external/` and events are published twice. It is removed when the Controller
  is retired.
- **Tracker metrics**: reuse `tracker.mqtt.messages` and `tracker.mqtt.dropped` with the
  existing `camera_id` attribute carrying the publisher ID. No new metric names.

### 5.5 Mixed hierarchies

A stack runs one tracker implementation, so mixing is only possible across stacks, that
is, over remote links.

| Combination                           | Scope   | Works because                                                                                          | Limits                                                                            |
| ------------------------------------- | ------- | ------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------- |
| C++ child under legacy parent         | **In**  | The legacy parent's `ChildSceneController` reads the child's `external/`, events and retained catalogs | No embedding on the wire, so the legacy parent sees a child without ReID evidence |
| Legacy child under C++ parent         | **In**  | The relay forwards the legacy child's `external/`; the payload passes `scene-data.schema.json`         | The C++ parent drops `metadata.reid` and its provenance                           |
| ReID identity across a mixed boundary | **Out** |                                                                                                        | Follows the ReID deferral in [Section 8](#8-reid-scope)                           |

## 6. Phased delivery

Every PR is mergeable on its own and leaves both profiles working. Common definition of
done for every PR: SPDX headers on new files, `make prettier-check` for Markdown, no
secrets, and the verification command reported with its result
(`.github/skills/test-verification-gate/SKILL.md`). Tracker PRs additionally require
`make -C tracker lint-all` and `make -C tracker test-unit-coverage` (at least 90% line and
50% branch coverage).

Revision 3 keeps what delivers function or protects new behaviour: the track pipeline,
deduplication, security and performance. It drops what only tracks parity status, tidies
Controller code that is going away, or fixes unrelated documentation. Ten PRs remain.

### Phase 0: decisions and test groundwork (no product code)

| PR  | Content                                                                                                                                                                                                                                    | Definition of done                                                                                                                                                                  | Verification                                                                                                                                                                             |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0.1 | ADR 21 reviewed. The proposed defaults OQ-1 to OQ-8 are recorded as decisions ([Section 10](#10-risks-and-open-questions)); the owners decide OQ-9. This plan linked from the parent plan                                                  | ADR reviewed                                                                                                                                                                        | `make prettier-check`                                                                                                                                                                    |
| 0.2 | `tracker_variant(profile)` and `FULL_STACK_TRACKER`; `bounding_box_px` in the shared helpers and in the readiness probe (L1, L3); new tests H-02, H-03, H-06 and H-08, run on legacy as reference ([Section 7.4](#74-new-black-box-tests)) | Existing hierarchy tests unchanged in meaning and green on legacy. New tests green on legacy once; cases legacy fails are marked Tracker-only with the reason. Zephyr IDs allocated | `pytest tests/functional/test_scene_retrack.py tests/functional/test_child_scenes.py tests/functional/test_child_scene_event_propagation.py` plus the new files, `make check-zephyr-ids` |

### Phase 1: child side, Analytics publishes `external/`

| PR  | Content                                                                                                                                                                                                                         | Definition of done                                                                                                                                                   | Verification                                                                                                              |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| 1.1 | `--hierarchy` flag; `publishExternalDetections` copied into Analytics (about 30 lines); test compose override that sets the flag; one CI job that builds the Tracker image and runs the hierarchy files on `FULL_STACK_TRACKER` | Analytics unit tests: off by default, rate-limited, sensors included, agent fields removed, no `metadata.reid`. Tracker parameter added to NEX-T21707 and NEX-T21709 | `pytest tests/sscape_tests/analytics/`, then `make analytics tracker` and `pytest tests/functional/test_scene_retrack.py` |

After this PR a C++ child already works under a legacy parent.

### Phase 2: parent side, the track pipeline

| PR  | Content                                                                                                                                                                                                                                           | Definition of done                                                                                                                                                                                                                                        | Verification                                                                                                   |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| 2.1 | `Scene.children`, `scene.schema.json`, `ApiSceneLoader` reads `scenes/child`, file loader, `SceneRegistry` lookup by publisher, mock Manager endpoint and fixtures                                                                                | GoogleTest for loader, schema and registry, including "the `scenes/child` response is never logged". Camera-less parent loads. No runtime behaviour change                                                                                                | `make -C tracker test-unit-coverage`, `make -C tracker lint-all`, `make -C tracker test-service`               |
| 2.2 | Per-link subscription; track-message parser; track batches in buffer and chunk; track transform; held sets with expiry and aging chunks; publish with the child's ID (`retrack=false`) or a parent ID (`retrack=true`), without deduplication yet | GoogleTest and service tests ([Section 7.2](#72-white-box-behaviour-and-where-it-is-tested-next)). Tracker parameter added to NEX-T21491–21494, 21708, 10439, 10520, 28657, to H-02, H-06, H-08 and to the `retrack=False` case of H-03. Load gate passes | The three commands above, plus `make -C tracker test-load` and `NUM_CHILD_SOURCES=2 make -C tracker test-load` |

After this phase hierarchy works on the Tracker path for children that do not overlap
each other or the parent's cameras.

### Phase 3: deduplication

| PR  | Content                                                                                                                                                             | Definition of done                                                                                                                                                                                                                          | Verification                                                                  |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| 3.1 | Deduplication stage in the worker, by the rules of [Section 4.4](#44-how-the-tracker-side-works), for `retrack=true` sources only, with the default thresholds      | GoogleTest, one case per rule; service tests, including the observation-processor case. Tracker parameter added to the `retrack=True` cases of H-03. Load gate passes. Scopes without a `retrack=true` source publish byte-identical output | The four commands of PR 2.2                                                   |
| 3.2 | Threshold measurement ([Section 7.6](#76-threshold-measurement-on-a-dataset)): child-link endpoint in the harness's mock Manager, two-stage replay, pipeline config | Measurement run; chosen thresholds and the gap to the flat scene written into ADR 21. Defaults change only if the measurement says so                                                                                                       | `python -m pipeline_engine <hierarchy config>` in `tools/tracker/evaluation/` |

### Phase 4: event propagation in Analytics

| PR  | Content                                                                                                                                                                              | Definition of done                                                              | Verification                                                                                                              |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| 4.1 | `republishEvents` and `transformObjectsinEvent` copied into Analytics; Analytics subscribes to child event topics and republishes when the flag is on. The Controller is not changed | Analytics unit tests. Tracker parameter added to NEX-T21477–21483, 29236, 29237 | `pytest tests/sscape_tests/analytics/`, `make analytics`, `pytest tests/functional/test_child_scene_event_propagation.py` |

### Phase 5: deployment and documentation

| PR  | Content                                                                                                                                                       | Definition of done                                                                                                        | Verification                                              |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- |
| 5.1 | Compose and Helm set the flag in Tracker deployments; `TRACKER_MAX_LAG_S` guidance; documentation ([Section 9](#9-docs-and-deployment)); ADR 21 to `Accepted` | `make demo-tracker` shows a two-level local hierarchy; `helm template` renders with `tracker.enabled=true`; docs reviewed | Manual demo check, `helm template`, `make prettier-check` |

After this phase local hierarchies run on the Tracker path. Remote children still need
the `controller` profile, and the user guide says so.

### Phase 6: remote children and parity gate

| PR  | Content                                                                                                                                                                           | Definition of done                                                                                                                                              | Verification                                                                                                   |
| --- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| 6.1 | `ChildSceneController` copied into Analytics and hosted when the flag is on; catalogs written only on change; `HIER_CONTROLLER`, `HIER_TRACKER` and mixed profiles; H-07 and H-14 | Unit tests copied with the class, plus "catalog written only on change". H-07 and H-14 green on both stacks. Final gate of [Section 7.5](#75-gating-rule) green | `make analytics tracker`, `pytest tests/functional/test_hierarchy_remote.py`, then the commands of Section 7.5 |

Phase 6 is off the critical path for local hierarchies, but must land before the
Controller is removed (parent plan, release 2027.0).

### Load and performance gate

- Baseline unchanged: `make -C tracker test-load` (4 cameras × 15 fps × 300 objects) must
  still meet the SLIs of `docs/design/tracker-service.md`: p50 below 100 ms, p99 below
  133 ms, 60 msg/s sustained, dropped below 0.1%.
- One hierarchy scenario: `tracker/test/load/simulate-detections.js` gains
  `NUM_CHILD_SOURCES` (default 0). Child sources publish `external/` messages with
  `NUM_OBJECTS` objects at `FPS`, under links with `retrack=true`, the more expensive
  mode. Gate: 2 cameras + 2 child sources, 15 Hz, 300 objects, the same SLI thresholds,
  measured with the existing `sli.py`.

## 7. Test strategy

### 7.1 Inventory and classification

**Functional tests (`tests/functional/`).** All drive the system through REST and MQTT.

| File                                          | Zephyr IDs                            | Kind      | Profile today                  | Legacy internals leaking in                                                                             |
| --------------------------------------------- | ------------------------------------- | --------- | ------------------------------ | ------------------------------------------------------------------------------------------------------- |
| `test_scene_retrack.py`                       | NEX-T21491–21494, 21707–21709         | Black-box | `FULL_STACK`                   | Normalized `bounding_box` input (through `objData` and `common_retrack.py`)                             |
| `test_child_scenes.py`                        | NEX-T10439                            | Black-box | `FULL_STACK`                   | Fixed `CONTROLLER_SYNC_DELAY` sleep; child/parent pairing by arrival order; imports a Controller module |
| `test_child_scene_event_propagation.py`       | NEX-T21477–21483, 29236, 29237, 10520 | Black-box | `FULL_STACK`                   | Normalized boxes (`common_child.py`); two negatives can pass vacuously                                  |
| `test_hierarchy_reid.py`                      | NEX-T28654–28658                      | Black-box | `FULL_STACK`                   | Asserts ADR 15 provenance, a Controller-owned policy                                                    |
| `test_hierarchy_reid_enrollment.py`           | NEX-T28651–28653                      | Black-box | ReID core profile              | Subscribes to the parent's `DATA_EXTERNAL`; VDMS                                                        |
| `test_hierarchy_reid_db_scope.py`             | NEX-T27151–27155                      | Black-box | `REID_HIER_*`                  | Reads container logs and service names for diagnostics; queries VDMS directly; many fixed sleeps        |
| `test_track_annotation.py`                    | NEX-T30954                            | Black-box | Controller and Tracker         | None; it is the precedent to follow                                                                     |
| `test_tracker_with_no_detection.py`           | NEX-T10544                            | Black-box | `FULL_STACK`                   | Not hierarchy                                                                                           |
| `test_rotation_from_velocity.py`              | NEX-T10543                            | Black-box | `FULL_STACK_WITH_RETAIL_VIDEO` | Not hierarchy                                                                                           |
| `test_analytics_tracker_shaped_scene_data.py` | NEX-T29241, 29242                     | Black-box | `ANALYTICS_MQTT`               | Not hierarchy                                                                                           |
| `test_z_tracking.py`                          | NEX-T29370                            | Black-box | `FULL_STACK`                   | Uses `DATA_EXTERNAL` with a `source_id` (ADR 16 source, not hierarchy)                                  |

Other tracking-related functional files were located but not audited line by line for
this plan: `test_external_source_ingest.py`, `test_external_source_analytics.py`,
`test_controller_unknown_publisher.py`, `test_geospatial_ingest_publish.py`,
`test_camera_bound_visibility_{none,regulated,unregulated}.py`, `test_roi_mqtt.py`,
`test_tripwire_mqtt.py`, `test_mqtt_sensor_roi.py`, `test_timestamp_format.py` and
`test_reid_*`. They are black-box by construction. The four external-source and
geospatial files exercise ADR 16 sources, which the Tracker does not ingest; they belong
to the external-agents change of the parent plan and are outside this plan.

**White-box tests.**

| File                                                                | Hierarchy content                                                                                                                                                                                                                                            |
| ------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `tests/sscape_tests/scene_pytest/test_time_chunking_child_scene.py` | Four tests on child sources in legacy time chunking                                                                                                                                                                                                          |
| `tests/sscape_tests/scene_pytest/test_scene.py`                     | `test_processSceneData_*` (five tests), `test_processCameraData_strips_claimed_reid_provenance`, `test_finishProcessing_computes_visibility_for_both_…`                                                                                                      |
| `tests/sscape_tests/scenescape/test_scene_controller.py`            | Publish-external tests, `test_hierarchy_reid_policy_*`, `TestSceneControllerHandleChildSceneObject`, `TestHandleMovingObjectExternal`, `TestUpdateSubscriptionsExternalWildcard`, `TestSceneControllerRemoteChildParent`, `TestChildSceneControllerCatalogs` |
| `tests/sscape_tests/scenescape/test_cache_manager.py`               | Nested child edits                                                                                                                                                                                                                                           |
| `tests/sscape_tests/scenescape/test_detections_builder.py`          | ReID provenance, sensors and visibility serialization                                                                                                                                                                                                        |
| `tests/sscape_tests/analytics/adapters/test_scene_model.py`         | `test_transform_present_builds_camera_pose`, `test_children_names_extracted`                                                                                                                                                                                 |
| `tracker/test/unit/*.cpp`                                           | No hierarchy tests yet                                                                                                                                                                                                                                       |

`tracker/test/service/` is black-box at the Tracker boundary (MQTT in, MQTT out, mock
Manager). `tracker/test/load/` is the performance gate.

### 7.2 White-box behaviour and where it is tested next

Legacy unit tests stay as they are while the Controller exists. The table says where the
same behaviour is pinned for the C++ path.

| Legacy white-box test                                                                      | Behaviour                                          | Planned test                                                                                                                                                     |
| ------------------------------------------------------------------------------------------ | -------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `test_time_chunking_accepts_child_scene_source`, `…_no_warning_for_child_scene_source`     | A child is a valid chunk source                    | `time_chunk_buffer_test.cpp`: a track batch has its own slot per publisher. `message_handler_test.cpp`: a bound publisher's message is buffered as a track batch |
| `…_buckets_already_tracked_external_source_by_uid`                                         | Trusted data is kept per source                    | `time_chunk_buffer_test.cpp`: keep-latest per publisher. `tracking_worker_test.cpp`: held sets keyed by publisher                                                |
| `…_empty_batch_uses_empty_frame_sentinel`                                                  | An empty child frame clears                        | `tracking_worker_test.cpp`: empty batch empties the publisher's set. Black-box: H-06                                                                             |
| `test_processSceneData_rejects_lat_long_alt_plus_translation`                              | Both position forms rejected                       | Not ported (D9). `message_handler_test.cpp` pins the new rule: `translation` is used, `lat_long_alt` ignored                                                     |
| `test_processSceneData_splits_retracked_vs_child_objects`                                  | Routing by `retrack`                               | `tracking_worker_test.cpp`: a `retrack=false` set keeps child IDs; a `retrack=true` set gets parent IDs. Black-box: NEX-T21492, 21493                            |
| `…_retrack_true_preserves_reid`, `…_drops_top_level_reid`                                  | Embedding handling on ingest                       | `message_handler_test.cpp`: `reid`, `metadata.reid` and `reid_sighting` are not copied in either mode ([Section 8](#8-reid-scope))                               |
| `test_processSceneData_applies_child_translation`                                          | Transform                                          | New `track_transform_test.cpp`: translation, rotation composition, velocity, scale. Black-box: H-02                                                              |
| `test_finishProcessing_computes_visibility_for_both_…`                                     | Visibility on both paths                           | Analytics unit test on `_updateVisible` with child-derived tracks                                                                                                |
| `test_processCameraData_strips_claimed_reid_provenance`                                    | Camera trust boundary for ReID claims              | Not hierarchy ingest. Stays Controller-only; follows the `reid-service` work ([Section 8](#8-reid-scope))                                                        |
| `test_publish_external_detections_*`, `test_publish_external_wires_*`                      | Child publish                                      | `tests/sscape_tests/analytics/test_service.py`: same cases for the Analytics port. Black-box: NEX-T21707, 21709                                                  |
| `test_hierarchy_reid_policy_*`, `TestHierarchyReidPublishPolicyResolvesCorrectUUIDManager` | ADR 15 policy                                      | Stay Controller-only; deferred to the `reid-service` work                                                                                                        |
| `TestSceneControllerHandleChildSceneObject`, `TestHandleMovingObjectExternal`              | Echo ignored, forwarded to parent, unknown dropped | `scene_registry_test.cpp`: lookup by publisher. `message_handler_test.cpp`: subscribes only bound publishers. Service test and H-08 negative                     |
| `TestUpdateSubscriptionsExternalWildcard`                                                  | Subscriptions and link transforms                  | `message_handler_test.cpp`: one subscription per binding. `api_scene_loader_test.cpp`: link without transform defaults to identity                               |
| `TestSceneControllerRemoteChildParent`, `TestChildSceneControllerCatalogs`                 | Remote links                                       | Copied with the class into the Analytics unit suite; add "catalog written only on change"                                                                        |
| `test_cache_manager.py` nested child edits                                                 | In-place link update                               | Not needed. Service test: link change → restart → new binding active. Black-box: NEX-T21494, H-08                                                                |

Behaviour that has no legacy white-box test, because it is new:

| Behaviour                      | Planned test                                                                                                                                                                                                                                                                                                                                                                  |
| ------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Deduplication rules 1 to 7     | New `track_deduplicator_test.cpp`, one case per rule: untouched output without a `retrack=true` source; time alignment; join by nearest; one member per source; stay and release; groups never merge; own track preferred; sticky choice; ID of own-started and child-started groups; ID kept through handover and through the hold time; result independent of arrival order |
| Aging chunks                   | `time_chunk_scheduler_test.cpp`: a scope that holds child tracks gets a chunk without new input, and stops getting one after its sets expired                                                                                                                                                                                                                                 |
| Expiry and final empty message | `tracking_worker_test.cpp`: a set expires after the hold time; the next publish is empty                                                                                                                                                                                                                                                                                      |
| Same ID from two publishers    | `tracking_worker_test.cpp`: the first publisher keeps the ID, the other track is dropped and counted (R-11)                                                                                                                                                                                                                                                                   |

New Tracker service tests (`tracker/test/service/test_hierarchy.py`, fixtures for the
mock Manager `scenes/child` endpoint and a file-based scene with `children`):

- a `retrack=false` child track keeps its ID and state, at the transformed position;
- a `retrack=true` child track gets a parent ID and appears in the first parent message
  after the child's message;
- an unbound publisher is ignored;
- a camera-less parent scene loads and publishes;
- held tracks expire after the child stops, and the parent then publishes an empty
  message;
- a link change followed by `cmd/database` restarts the service and the new link works;
- after Phase 3: one object reported by a child and seen by the parent's camera is one
  parent track. This case runs with the local projection and with the observation
  processor (`test_observation_processor.py` setup), because the parent plan requires
  every parity feature on both;
- H-15 (lag, schema and category rejections, with a valid message as control).

### 7.3 Making the black-box tests stack-agnostic

**Profiles.** Follow `TRACK_ANNOTATION_CONTROLLER` / `TRACK_ANNOTATION_TRACKER`
(`tests/utils/profiles.py`):

- A helper `tracker_variant(profile)` generalises what `TRACK_ANNOTATION_TRACKER` does by
  hand: replace `compose.scene.yml` with `compose.tracker.yml`, drop the `scene`
  readiness entry, add `"tracker": WaitConfig(log_pattern="MQTT connected")`, and append
  the Analytics hierarchy override.
- `FULL_STACK_TRACKER = tracker_variant(FULL_STACK)` covers every local-hierarchy test.
- A test gets the Tracker parameter in the PR that delivers its behaviour, with the plain
  `pytest.mark.parametrize('_env_matrix_setup', …, indirect=True)` pattern of
  `test_track_annotation.py`. There is no expected-failure bookkeeping.
- Multi-instance profiles come with remote children (Phase 6): `HIER_CONTROLLER` (the
  existing `tests/compose/hierarchy/*` files without VDMS), `HIER_TRACKER` (new
  `compose.{parent,child1,child2}-tracker.yml`, plus `compose.child{1,2}-analytics.yml`,
  since today only `parent-analytics` exists) and mixed profiles. The Tracker files set
  `TRACKER_MAX_LAG_S=10` to match the `--maxlag 10` of the legacy hierarchy compose files.
  `tests/conftest.py` allocates hierarchy ports only for profile names starting with
  `reid_hier`; this becomes a profile attribute.

**Leaks and how to neutralise them without weakening the test.**

| #   | Leak                                                                                                                                              | Where                                                                      | Fix                                                                                                                  |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| L1  | Normalized `bounding_box` input. The Tracker accepts `bounding_box_px` only (`camera-data.schema.json`); the Controller accepts both (`scene.py`) | `objData` fixture, `common_retrack.py`, `common_child.py`, NEX-T10520      | Publish `bounding_box_px` everywhere. Same scenario, same assertions                                                 |
| L2  | Readiness by log line (`"Subscribed to"`)                                                                                                         | `tests/utils/profiles.py` (`_SCENE`, `_ANALYTICS`)                         | Allowed only in `ServiceProfile.wait_for`, never in a test body                                                      |
| L3  | The readiness probe itself publishes a normalized box                                                                                             | `tests/utils/scene_ready.py::wait_for_tracker_ready`                       | Switch the probe to `bounding_box_px`                                                                                |
| L4  | Fixed sleeps after link or `retrack` changes                                                                                                      | `test_child_scenes.py` (`CONTROLLER_SYNC_DELAY`), `common_remote_child.py` | Only if the test fails on the Tracker: wait for an observable condition with a budget that covers a Tracker restart  |
| L5  | Pairing child and parent samples by arrival order                                                                                                 | NEX-T10439                                                                 | Only if the test fails on the Tracker: pair by timestamp (retrack=True) or by ID (retrack=False). Keep the MSE bound |
| L6  | Import of `controller.tools.analytics.library.metrics`                                                                                            | `test_child_scenes.py`                                                     | Only if the import breaks on the Tracker profile: compute the MSE in `tests/utils`                                   |
| L7  | Container logs and service names (`parent-scene`, `"FELL BEHIND"`)                                                                                | `test_hierarchy_reid_db_scope.py`                                          | Not touched: the test is skipped on the Tracker ([Section 8](#8-reid-scope))                                         |
| L8  | ID format                                                                                                                                         | Any ID comparison                                                          | Compare sets and equality only. Never assume UUID or integer form                                                    |
| L9  | `unique_detection_count`                                                                                                                          | Only `tests/functional/test_reid_unique_count.py` (not hierarchy)          | Keep it out of hierarchy tests                                                                                       |
| L10 | Controller-only expectations: parent's own `DATA_EXTERNAL`, `will_enroll` provenance                                                              | NEX-T28651, NEX-T28654                                                     | Stay legacy-only with an explicit `skip` reason until the ReID follow-up                                             |
| L11 | Weak assertion: only finiteness of translations is checked                                                                                        | NEX-T21708                                                                 | Covered by H-02, which asserts the transformed position for the same ID                                              |
| L12 | Negative tests that pass when nothing works                                                                                                       | NEX-T21482, NEX-T29237, NEX-T28655                                         | Get the Tracker parameter only together with their positive partner ([Section 7.5](#75-gating-rule))                 |

**Two ways to drive a child.** Both are black-box:

- _End to end_: camera detections into a real child scene. Used where the child stack is
  part of what is tested (publish rate, events, remote links).
- _Wire level_: the test publishes `external/{child_uid}/{type}` itself for a child scene
  that exists in the Manager but receives no camera data. Used where exact numbers
  matter (transform, kinematics, dropout, overlap). The topic is the contract, so this is
  valid on both stacks.

### 7.4 New black-box tests

Revision 3 keeps four new functional tests for local hierarchies, two for remote children
and one service-level test. Test IDs from revision 2 are kept for traceability; the
dropped tests, and where their behaviour is covered, are listed at the end of this
section.

Zephyr IDs below are placeholders. Real `NEX-T#####` IDs are allocated in each test's PR;
`make check-zephyr-ids` rejects anything else. Unless stated, the module declares
`SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)` and is
parametrized over `FULL_STACK` and, once the behaviour lands, `FULL_STACK_TRACKER`.
"Level F" is a functional test in `tests/functional/`; "Level S" is a Tracker service
test in `tracker/test/service/`. Tests that cover both retrack modes are parametrized by
mode. Links created without an explicit mode use `retrack=True`, the Manager default
(`manager/src/manager/models.py`).

Each test runs on legacy once as a reference ([Section 7.5](#75-gating-rule)). A case
that legacy fails is kept as Tracker-only, with the reason next to it.

**H-02 Transform and trusted state** (`NEX-T-TBD-H02`, level F)

- Scenario: camera-less parent, one child. Parametrized over transform type (matrix,
  euler, quaternion) and pose (translation only; yaw 90°; yaw 90° with uniform scale 2;
  rotation about three axes).
- Inputs: wire-level child object with a fixed `id`, position, quaternion, `velocity`,
  `angular_velocity`, `uncertainty`, `metadata` and `confidence`, moving for 3 s.
- Positive (`retrack=False`): parent translation equals the expected value within 1 mm;
  rotation equals the composed quaternion up to sign; size unchanged; the ID is identical
  in every message; `angular_velocity`, `uncertainty`, `metadata` and `confidence` equal
  the child's; there is no `metadata.reid`. The expected values come from a small numpy
  implementation in the test, not from `scene_common.transform`. The three transform
  types give the same parent output for the same physical pose. The velocity in the
  parent frame is asserted on the Tracker stack only (OQ-1).
- Positive (`retrack=True`): the parent object is at the expected position within 0.1 m.
- Negative: changing only the link transform changes the parent output accordingly, so an
  ignored transform cannot pass. Under `retrack=True` the child ID never appears in the
  parent.

**H-03 One object from several sources under `retrack=True`** (`NEX-T-TBD-H03`, level F)

This is the main proof of deduplication. All inputs are wire-level except the parent's
camera in case (c).

- Case (a), overlap: camera-less parent with children C1 and C2. One person is reported
  by both children at the same parent-frame position and moves for 5 s. One person is
  reported only by C1 and one only by C2, each more than 5 m from anyone else.
  - Positive: the parent reports exactly three objects, stable for at least 3 s. None of
    their IDs is a child ID. The shared person's parent ID does not change.
- Case (b), handover: a person is reported by C1 only, then by both for 2 s, then by C2
  only.
  - Positive: the parent reports one object for the whole run, with one ID.
- Case (c), own camera and child: the parent has a camera that sees a person; C1 reports
  the same person at the same parent-frame position, stops for 3 s, and resumes.
  - Positive: the parent reports one object throughout, with one ID.
- Case (d), two objects of one source: C1 reports two people 1 m apart walking in
  parallel.
  - Positive: the parent reports two objects for the whole run. They are never merged.
- Negative: the input of case (a) with `retrack=False` gives four objects carrying the
  four child IDs. This pins the documented difference between the modes.

**H-06 Child dropout, recovery and low rate** (`NEX-T-TBD-H06`, level F)

- Inputs: child publishes at 10 Hz, stops for 5 s, resumes. Run once with a parent that
  has its own camera traffic and once with a camera-less parent.
- Positive: child-derived objects leave the parent output within 2 s of the last child
  message and return within 2 s of the resume. With `retrack=False` the ID is the same
  before and after.
- Positive, low rate: with the child at 5 Hz, the parent object is present without gaps
  for 10 s, in both retrack modes.
- Negative: an explicit empty child frame removes the child's objects from the next
  parent outputs (within 0.5 s). For a camera-less parent, no parent message contains
  the object later than 2 s after the last child message.

**H-07 Remote child: data, status, events, catalog** (`NEX-T-TBD-H07`, level F, Phase 6)

- Profiles: `HIER_CONTROLLER` and `HIER_TRACKER`; `SCENESCAPE_SPEC` uses
  `HIER_CONTROLLER`; fixture `hierarchy_env`.
- Positive: `SYS_CHILDSCENE_STATUS` reports connected; a child object appears in the
  parent at the transformed position; a child region event arrives on the parent topic;
  the link's cached region catalog equals the child's. After the child broker stops and
  starts, status goes disconnected and back to connected.
- Negative: with wrong broker credentials the status never becomes connected and the
  parent receives nothing. A parent track from the parent's own camera keeps its ID while
  the child republishes an unchanged catalog (guards against restart storms).

**H-08 Link, unlink, relink and toggle at runtime** (`NEX-T-TBD-H08`, level F)

- Scenario: root scene Demo with a camera and a second scene S2. Wire-level objects on
  `external/{S2}/person`, published continuously while the test edits the link through
  REST.
- Negative, before linking: Demo reports only its camera's object for the observation
  window; S2's IDs never appear; Demo's own `external/` output does not come back as a
  second object.
- Positive: after linking S2 under Demo with `retrack=False`, S2's object ID appears in
  Demo within the link budget; after relinking with another transform, positions follow
  the new transform; after toggling `retrack`, the ID behaviour flips.
- Negative, after unlinking: no child-derived object appears for the observation window.
- The link budget covers a Tracker restart and is waited for by condition, not by sleep.

**H-14 Mixed hierarchy over the wire** (`NEX-T-TBD-H14`, level F, Phase 6)

- Profiles: one legacy stack and one Tracker stack, in both orders; remote link.
- Positive: objects propagate with the correct transform; `retrack=False` keeps the ID;
  a child event reaches the parent; status is connected.
- Negative: after unlinking, propagation stops. ReID fields are not asserted.

**H-15 Stale and invalid child messages** (level S only, no Zephyr ID)

- Positive: a valid child message is accepted and published.
- Negative: a message older than `max_lag_s`, a schema-invalid message and an unknown
  category are each dropped and counted under the existing reasons `rejected_lag`,
  `rejected_schema` and `rejected_invalid_category`.

**Dropped in revision 3.**

| Revision 2 test                 | Where the behaviour is covered                                                                                                         |
| ------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| H-01 Unlinked publishers        | Merged into H-08 (negative before linking)                                                                                             |
| H-04 `retrack=False` kinematics | Merged into H-02                                                                                                                       |
| H-05 Three levels               | Not tested end to end. Each level is one link (H-02), and every scene publishes `external/` (Analytics unit test of PR 1.1). Risk R-22 |
| H-09 Visibility                 | Analytics unit test on `_updateVisible` with child-derived tracks                                                                      |
| H-10 `external_update_rate`     | NEX-T21709 for the rate; the continuity case moved into H-06                                                                           |
| H-11 Sensors                    | Analytics unit test of the `external/` publish (PR 1.1)                                                                                |
| H-12 Parent region              | Existing Analytics region logic; no hierarchy-specific code                                                                            |
| H-13 High object counts         | Hierarchy scenario of the load test                                                                                                    |

### 7.5 Gating rule

1. **Legacy as reference.** Each new hierarchy test is green once on legacy, on fresh
   images, before it merges; one rerun is allowed for a flaky run. Cases that fail on
   legacy are Tracker-only, with the reason in the test.
2. **Tracker parameter with the feature.** The PR that delivers a behaviour adds the
   `FULL_STACK_TRACKER` parameter to the tests that cover it and lists them
   ([Section 6](#6-phased-delivery)). There are no expected-failure markers.
3. **Vacuous negatives.** NEX-T21482 and NEX-T29237 get the Tracker parameter in the same
   PR as their positive partner NEX-T21477 (PR 4.1). NEX-T28655 is reported as "passes by
   construction" until the ReID follow-up.
4. **One CI job.** Added in PR 1.1: it builds the Tracker image and runs the hierarchy
   files on `FULL_STACK_TRACKER`. The multi-instance profiles join it in Phase 6.
5. **Final parity gate** (PR 6.1). All of:
   - hierarchy files green on both stacks, single-instance and multi-instance;
   - the remaining Tracker `skip` entries are exactly the deferred ReID tests of
     [Section 8](#8-reid-scope), listed in the PR description;
   - `make -C tracker test-unit-coverage`, `make -C tracker lint-all`,
     `make -C tracker test-service`;
   - `make -C tracker test-load`, baseline and hierarchy scenarios, within the SLIs.
6. **Verification gate.** Rebuild the images of every changed service before a functional
   run (`make tracker`, `make analytics`, `make controller`). `make run_functional_tests`
   builds only the core images, which do not include `tracker` (`Makefile`,
   `CORE_IMAGE_FOLDERS`). On failure, confirm image freshness and rerun once on fresh
   images before debugging. Report the exact command and the result.

### 7.6 Threshold measurement on a dataset

Not a gate. The two thresholds of deduplication are set once from a measurement, because
hand-made inputs cannot show how far real child tracks disagree.
`tools/tracker/evaluation/` already runs black-box pipelines against the Tracker
(`harnesses/black_box_harness`, `container_type: tracker`, with a mock Manager) on
multi-camera datasets such as Wildtrack.

- **Scenario.** Split the cameras of Wildtrack into two child scenes with overlapping
  coverage under a camera-less parent. Run in two stages: first each child scene on its
  cameras, recording its output tracks; then replay those tracks as `external/` messages
  into the parent and evaluate the parent's output against ground truth. The harness's
  mock Manager gains the child-link endpoint.
- **Reference.** The flat scene on the Tracker, with all cameras in one scene. There is no
  legacy baseline.
- **Measures.** HOTA and IDF1 (`TrackEvalEvaluator`) and jitter (`JitterEvaluator`) at the
  parent, for a few merge radii around the default.
- **Outcome.** The chosen thresholds and the measured gap to the flat scene, recorded in
  ADR 21 and in PR 3.2. A large gap is reported to the owners; it does not block a merge.
- The harness details were read, not run, for this plan.

## 8. ReID scope

| ADR 15 behaviour                                             | Decision                          | Reason                                                                                                                                                                                                                           |
| ------------------------------------------------------------ | --------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Embedding withheld on hierarchy output                       | **Part of parity**                | Holds by construction: Tracker-path objects in Analytics carry no embedding (`detections_builder.py::_addReid` comment)                                                                                                          |
| `retrack=False` keeps the child's global ID up the hierarchy | **Part of parity**                | The track pipeline copies the ID; the child's Analytics has already applied the ReID identity before publishing                                                                                                                  |
| No double enrollment                                         | **Holds structurally, not gated** | Child tracks never enter the observation pipeline and no ReID field is copied from them, so a child's crop cannot be enrolled again by the parent. A group led by the parent's own track carries only the parent's own sightings |
| `will_enroll` / `enrolled` provenance on the wire            | **Belongs to `reid-service`**     | `reid/src/reid/matcher.py` states "Not ported: hierarchy will_enroll / empty-batch handoff (ADR 15)". `docs/design/reid-service.md`: orchestration moves with extraction                                                         |
| Passthrough of vetted embeddings to a retracking parent      | **Deferred**                      | Needs the ADR 15 open questions on how a retracking parent uses child identity                                                                                                                                                   |
| `minimum_bbox_area` gate on forwarded embeddings             | **Belongs to `reid-service`**     | It gates enrollment quality, which `reid-service` decides from `reid_sighting`                                                                                                                                                   |
| Cross-child identity merge and the database-scope matrix     | **Deferred**                      | Same dependency; also blocked in Helm today (D7)                                                                                                                                                                                 |

Consequence to state in the user guide: on the Tracker path, a parent with
`retrack=True` assigns its own IDs and does not converge them with the children's ReID
identities. Use `retrack=False` where identity must persist across levels. When the ADR
15 question is decided, rule 6 of deduplication (who gives a group its ID) is the one
place to change (OQ-9).

| Test                                                                | On the Tracker stack                                                             |
| ------------------------------------------------------------------- | -------------------------------------------------------------------------------- |
| NEX-T28657 `test_retrack_false_parent_regulated_strips_reid`        | Required after Phase 2                                                           |
| NEX-T28655 `test_child_external_reid_withheld_when_crop_too_small`  | Passes by construction (nothing is ever forwarded); reported as such             |
| NEX-T28654 `test_child_external_reid_stamped_with_provenance`       | Skip: `reid-service` follow-up                                                   |
| NEX-T28656 `test_camera_claimed_provenance_cannot_bypass_bbox_gate` | Skip: `reid-service` follow-up (camera trust boundary, not hierarchy ingest)     |
| NEX-T28658 `test_retrack_true_parent_regulated_preserves_reid`      | Skip: deferred with embedding passthrough                                        |
| NEX-T28651–28653 `test_hierarchy_reid_enrollment.py`                | Skip: `reid-service` follow-up; NEX-T28651 also needs L10                        |
| NEX-T27151–27155 `test_hierarchy_reid_db_scope.py`                  | Skip: deferred; needs `reid-service` hierarchy compose files, which do not exist |

## 9. Docs and deployment

Only what changes behaviour for users or maintainers is updated in this work.

| Area                                                                                                      | Update                                                                                                                                                                                                                                                      | Phase   |
| --------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------- |
| `docs/adr/0021-scene-hierarchy-on-tracker-service.md`                                                     | Decisions recorded in Phase 0; measured thresholds in Phase 3; `Accepted` in Phase 5                                                                                                                                                                        | 0, 3, 5 |
| Parent plan (PR #2316)                                                                                    | Link this plan from its scene-hierarchy section                                                                                                                                                                                                             | 0       |
| `docs/design/tracker-service.md`                                                                          | Remove non-goals "Scene hierarchy" and "Multi-scene fusion"; add the `external/` subscription, the two pipelines, held sets and deduplication to the data flow                                                                                              | 2, 3    |
| `tracker/docs/implementation.md`                                                                          | The track pipeline (track batches, held sets, aging chunks) and the deduplication rules                                                                                                                                                                     | 2, 3    |
| `tracker/schema/scene.schema.json`                                                                        | Description of `children` (part of PR 2.1)                                                                                                                                                                                                                  | 2       |
| `docs/user-guide/how-to-guides/build-a-scene/configure-hierarchy-of-scenes.md`                            | Profile-neutral commands (today `--profile controller`); restart behaviour on link edits; minimum child rate; what `retrack` means on the Tracker path and the ReID note; remote children on the `controller` profile until Phase 6, then through Analytics | 5, 6    |
| `tools/tracker/evaluation/README.md`                                                                      | How to run the threshold measurement                                                                                                                                                                                                                        | 3       |
| `sample_data/compose/compose.dl-streamer-example.yml`, `kubernetes/scenescape-chart/templates/analytics/` | Analytics gets the flag when the Tracker runs                                                                                                                                                                                                               | 5       |
| `tests/compose/`                                                                                          | Analytics hierarchy override (Phase 1); `hierarchy/compose.*-tracker.yml` and child Analytics files (Phase 6)                                                                                                                                               | 1, 6    |

**Deferred to separate tasks:** fixes for D1 to D9 (including ADR 15 and
`controller/Agents.md` for D3, and the testing and verification-gate skills for D4 and
D8); `docs/design/reid-service.md`; `tracker/Agents.md`, `tracker/README.md` and
`tracker/docs/How-to-guide.md`; a Tracker variant of
`deploy-multi-controller-on-one-host.md`; Kubernetes restart behaviour on exit code 99
(R-9).

**Still missing before the default profile can move to `tracker`** (found during this
investigation; not a complete audit; the parent plan covers the first two):

- ADR 16 external sources and geospatial input: no `external/` ingest with `source_id`
  in `tracker/src`; `test_z_tracking.py`, `test_external_source_*` and
  `test_geospatial_ingest_publish.py` are Controller-only.
- PTZ, handheld and the SPP libraries, as listed in the parent plan.
- ReID on the Tracker path in Kubernetes (D7) and the ADR 15 behaviours deferred above.
- Normalized `bounding_box` camera input is not accepted by the Tracker (L1).
- Most functional suites are pinned to Controller profiles; only
  `test_track_annotation.py` runs on both.
- `make run_functional_tests` does not build the Tracker image.
- A database edit restarts tracking for every scene of the stack and resets IDs
  ("Dynamic re-configuration" and "Historical persistence" non-goals).

## 10. Risks and open questions

### Owner decisions

| #    | Question                           | Options                                                                                                                                                         | Proposed default                                                                                         |
| ---- | ---------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| OQ-9 | Which ID a deduplicated group gets | (a) a parent ID (own track's ID or a new one), as legacy does and NEX-T21493 asserts; (b) the ID of its oldest member, the "first UUID persists" rule of ADR 13 | (a) for parity. (b) is a change of rule 6 only, once ADR 15's question and the test contract are decided |

OQ-11 (acceptance margin) was removed in revision 3: the dataset measurement is no longer
a gate.

### Resolved decisions

- **OQ-10: Implementation order.** Scene hierarchy lands the shared track structures
  first. External-agent ingestion
  ([PR #1984](https://github.com/open-edge-platform/scenescape/pull/1984)) lands afterward,
  once it has been adapted to reuse them. Agree on the shared structures (`Track`
  batches, held sets, aging chunks) with the owners of PR #1984 and PR #2316 before PR 2.2.
- **OQ-1: Velocity of `retrack=False` objects.** The child velocity is rotated and scaled
  into the parent frame. Legacy publishes `[0, 0, 0]` (R6); that is recorded as a known
  difference, and the velocity is asserted on the Tracker stack only (H-02). The
  Controller is not changed.
- **OQ-2: Hold time.** `max_unreliable_time_s` is reused, as PR #1984 does for external
  tracks: one hold time for all track sources and one documented minimum child rate. The
  option then has two meanings (R-18).
- **OQ-3: Relay host.** Analytics, with a copy of `ChildSceneController`.
- **OQ-4: Zephyr IDs.** One per behaviour, as NEX-T30954 does.
- **OQ-5: Fields of `retrack=False` objects.** The allow-list of
  [Section 4.4](#44-how-the-tracker-side-works) only, extended when a consumer needs a
  field.
- **OQ-6: Root scenes on `external/`.** The ADR 16 sentence is relaxed (D5). Selective
  subscription makes the publish harmless, and NEX-T28651 relies on it.
- **OQ-7: `translation` with `lat_long_alt`.** The Tracker uses `translation` and ignores
  `lat_long_alt` (D9).
- **OQ-8: Deduplication thresholds.** Merge radius = `birth_cluster_radius_m`, release
  distance = 1.5 × merge radius, tuned by PR 3.2.

### Risks

| #    | Risk                                                                                                                                                                | Mitigation                                                                                                                                         |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| R-1  | Restart on `cmd/database` resets parent IDs and leaves a gap, on any database edit. In a hierarchy, a child restart also changes IDs seen by the parent             | Document. H-08 budgets for it. Narrowing which changes cause a restart is a separate improvement                                                   |
| R-2  | Restart storm: remote catalog writes send `cmd/database`                                                                                                            | Relay writes only on change; unit test; H-07 negative                                                                                              |
| R-3  | Low child rates: below 1 Hz objects flicker in the parent with default settings                                                                                     | Document the minimum; H-06 asserts continuity at 5 Hz on both stacks                                                                               |
| R-4  | `max_lag_s` (1.0 s) against accumulated latency over levels and remote links, and clock skew between hosts                                                          | NTP guidance exists in the user guide; multi-instance tests run with 10 s as legacy does; document tuning                                          |
| R-5  | Rotation with non-uniform scale: legacy derives the rotation from the scaled matrix (`Rotation.from_matrix(pose_mat[:3, :3])`), the Tracker uses the pure rotation  | H-02 covers uniform scale. Pure rotation for non-uniform scale, documented as a difference                                                         |
| R-6  | `uncertainty` and `angular_velocity` are copied without rotating them, as in legacy                                                                                 | Keep for parity; note as a shared limitation; follow-up for both stacks                                                                            |
| R-7  | `retrack=False` with overlapping children yields duplicates                                                                                                         | Same as legacy; pinned by H-03 negative; documented                                                                                                |
| R-8  | The flag set while a Controller shares the broker doubles `external/` and events                                                                                    | Flag default off; set only by Tracker deployment paths; startup log line states the mode                                                           |
| R-9  | Kubernetes restart back-off after repeated exits with code 99 (not verified)                                                                                        | Checked when hierarchy is first deployed on Kubernetes; a documented unknown until then                                                            |
| R-10 | `GET scenes/child` returns broker credentials to the Tracker                                                                                                        | Read only the needed fields; never log the body; unit test on log output. A filtered endpoint is a possible Manager follow-up                      |
| R-11 | Two publishers send the same object ID into one scope with `retrack=false`                                                                                          | The first publisher keeps the ID; the other track is dropped and counted; unit test. IDs are UUIDs, so this is unlikely                            |
| R-12 | Analytics gains a second broker connection and REST writes (relay)                                                                                                  | Code is copied, not rewritten; behind the flag; confirm in PR 6.1 that Analytics' REST credentials allow `updateChildScene`                        |
| R-13 | Up to one extra chunk period of latency per level compared with legacy                                                                                              | Stated in the design doc; within the event timeliness bound of NEX-T21481 (5 s)                                                                    |
| R-14 | Child messages add parse and validation work on the MQTT thread                                                                                                     | Same cost class as camera messages; covered by the hierarchy load scenario                                                                         |
| R-15 | Wrong merge: two objects within the merge radius, each seen by a different source only, become one while they stay close                                            | One member per source; release distance; H-03 case (d); threshold measurement                                                                      |
| R-16 | Missed merge: sources disagree by more than the merge radius, or a released member starts a second group. Groups never merge, so the duplicate stays                | Visible in the threshold measurement. If it shows, add a rule that merges groups after a dwell time                                                |
| R-17 | The published state jumps when the published member of a group changes, because states are selected, not fused. The jump is bounded by the release distance         | Sticky choice (rule 5); jitter is part of the threshold measurement                                                                                |
| R-18 | `max_unreliable_time_s` and `birth_cluster_radius_m` each control two behaviours                                                                                    | Documented in the config reference; dedicated options if the measurement shows the need ([Section 5.2](#52-tracker-configuration-and-environment)) |
| R-19 | With `retrack=true` the parent no longer smooths a noisy child: output quality follows the child's tracker                                                          | Documented; visible in the threshold measurement                                                                                                   |
| R-20 | Work in flight changes under this plan: the parent plan's guardrails, the track structures of PR #1984, the link rows of PR #2265                                   | Sync at PR 0.1 and before PR 2.1 and PR 2.2 (OQ-10)                                                                                                |
| R-21 | Event republish and the remote relay exist twice, in the Controller and in Analytics, until the Controller is removed. A fix in one copy can be missed in the other | The Controller copy takes security fixes only and is deleted with the Controller                                                                   |
| R-22 | Fewer end-to-end tests: three-level hierarchies, parent visibility, sensors in hierarchy output and parent regions are covered by unit tests and composition only   | Accepted in revision 3. A defect found in the field gets a regression test at the level where it occurred                                          |

## References

- ADRs: [7](../../docs/adr/0007-tracker-service.md),
  [13](../../docs/adr/0013-controller-breakdown-microservices.md),
  [15](../../docs/adr/0015-hierarchy-reid-provenance.md),
  [16](../../docs/adr/0016-unified-external-source-ingestion.md),
  [21 (proposed)](../../docs/adr/0021-scene-hierarchy-on-tracker-service.md)
- Design: [`docs/design/tracker-service.md`](../../docs/design/tracker-service.md),
  [`docs/design/reid-service.md`](../../docs/design/reid-service.md),
  [`tracker/docs/implementation.md`](../../tracker/docs/implementation.md)
- Service guides: [`tracker/Agents.md`](../../tracker/Agents.md),
  [`controller/Agents.md`](../../controller/Agents.md)
- Related plans:
  [Tracker feature parity plan (PR #2316)](https://github.com/open-edge-platform/scenescape/pull/2316),
  [`tracker-analytics-parity-visibility-and-transport.md`](tracker-analytics-parity-visibility-and-transport.md)
- Related work in flight:
  [PR #1984](https://github.com/open-edge-platform/scenescape/pull/1984),
  [PR #2265](https://github.com/open-edge-platform/scenescape/pull/2265)
- Skills: [`.github/skills/testing/SKILL.md`](../skills/testing/SKILL.md),
  [`.github/skills/test-verification-gate/SKILL.md`](../skills/test-verification-gate/SKILL.md)
