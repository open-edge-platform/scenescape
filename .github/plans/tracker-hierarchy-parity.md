<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Plan: Scene Hierarchy Parity for the C++ Tracker Service

- **Status**: draft for review. Plan only; this document changes no product or test code.
- **Goal**: functional parity with the legacy Scene Controller hierarchy, so that hierarchy
  stops blocking the move of `DEPLOY_PROFILES` from `controller` to `tracker`.
- **Design rule**: the smallest change that reaches parity, is easy to maintain, and does
  not bend the Tracker's data-oriented, time-chunked pipeline.
- **Location**: kept in `.github/plans/` as requested. The lasting parts move into ADR 0020
  and `docs/design/tracker-service.md` during delivery ([Section 9](#9-docs-and-deployment)).

Citations use paths from the repository root and `file::function` where a function exists.
Section numbers 3 to 10 follow the eight items of the task brief.

## 1. Summary

### The design in six points

1. **The wire does not change.** A child scene publishes its tracked objects on
   `scenescape/external/{child_scene_uid}/{thing_type}`, exactly as the legacy Controller
   does today. Legacy and C++ stacks can therefore sit in the same hierarchy.
2. **To the parent Tracker a child is one more source with a pose.** A child link is loaded
   as a source of the parent scene, next to its cameras. The link transform plays the role
   of camera extrinsics. The Tracker subscribes only to the children that are linked.
3. **`retrack=True` needs no new tracking code.** Child objects enter the existing
   sensor-frame 3D detection path and are fused by RobotVision with the parent's cameras
   and other children. Overlap between sources is deduplicated by the tracker itself.
4. **`retrack=False` is a small pass-through table** in the parent's worker. Child tracks
   keep their IDs and state, are moved into the parent frame, and are appended to the
   parent's output on the normal chunk cadence.
5. **Everything that needs identity, sensors or events stays in Analytics**, which already
   owns them: publishing `external/`, republishing child events to the parent, and relaying
   remote children. One flag turns all three on.
6. **Link changes need no runtime reconfiguration.** The Tracker already restarts on every
   `scenescape/cmd/database` message and reloads scenes, so it reloads links too.

### What it costs

| Component          | Change                                                                                                                | New configuration                    |
| ------------------ | --------------------------------------------------------------------------------------------------------------------- | ------------------------------------ |
| Tracker (C++)      | Load child links, subscribe per link, one message parser, a pose-only transformer, a pass-through table in the worker | None (no option, no `TRACKER_*` var) |
| Analytics (Python) | Publish `external/`, republish child events, host the remote-child relay                                              | One flag, default off                |
| `scene_common`     | Receives `republishEvents` helpers and `ChildSceneController` (moved, not rewritten)                                  | None                                 |
| Controller         | Imports the moved code; behaviour unchanged                                                                           | None                                 |
| Manager            | None                                                                                                                  | None                                 |
| New service/image  | None                                                                                                                  | None                                 |

### Data flow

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
  `scene.py::_promoteTrustedChildState` copies `rotation`, `angular_velocity` and
  `uncertainty`. `controller/src/controller/ilabs_tracking.py::mergeAlreadyTrackedObjects`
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
- **Sensor-frame 3D detections already work.** `tracker/schema/camera-data.schema.json`
  accepts `translation` + `size` (+ `rotation`) instead of `bounding_box_px`.
  `tracker/src/coordinate_transformer.cpp` moves them with `pose_matrix_` and composes the
  rotation in `applyDetectionRotation`; `size` is copied unscaled. This is the same
  operation the legacy parent applies to child objects.
- **Buffering is keep-latest per `(scope, camera_id)`** (`tracker/inc/time_chunk_buffer.hpp`),
  dispatched per chunk to one worker per `TrackingScope{scene_id, category}`
  (`tracker/inc/tracking_types.hpp`).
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

## 3. Parity matrix

Status is the C++ path today (Tracker plus Analytics, `tracker` profile). Class: **M** =
must-have, **D** = deferrable, **X** = dropped on purpose. Test IDs `H-nn` are the new
tests in [Section 7.4](#74-new-black-box-tests).

### Child publish

| #   | Legacy behaviour                                             | Python location                                                            | C++ status | Proposed design                                                                                    | Proving tests                    | Class                  |
| --- | ------------------------------------------------------------ | -------------------------------------------------------------------------- | ---------- | -------------------------------------------------------------------------------------------------- | -------------------------------- | ---------------------- |
| P1  | Scene publishes tracked objects on `external/{scene}/{type}` | `scene_controller.py::publishExternalDetections`                           | Absent     | Analytics publishes from `publishDetections` when the hierarchy flag is on                         | NEX-T21707, H-01                 | M                      |
| P2  | Rate limit by `external_update_rate`                         | Same function, `shouldPublish(…, 1/scene.external_update_rate)`            | Absent     | Same call in Analytics (`service.py::shouldPublish` exists)                                        | NEX-T21709, H-10                 | M                      |
| P3  | Sensor readings on published objects                         | `buildDetectionsList(include_sensors=True)`                                | Partial    | Reuse the same builder call; Analytics already does this for regulated output                      | H-11                             | M                      |
| P4  | `source_id`, `pose`, `track` removed from the envelope       | `publishExternalDetections`                                                | Absent     | Same three `pop` calls in the Analytics port                                                       | NEX-T21707 plus a negative check | M                      |
| P5  | ReID policy `will_enroll` / `withhold` / `passthrough`       | `_hierarchyReidPublishPolicy`, `detections_builder.py::_gateReidEmbedding` | Absent     | C++ `external/` never carries an embedding (always "withhold"). Provenance moves to `reid-service` | NEX-T28657; rest in Section 8    | Withhold M; the rest D |
| P6  | Root scenes publish too                                      | `publishExternalDetections` (no parent check)                              | Absent     | Keep. Harmless because parents subscribe selectively; needed for multi-level                       | H-05                             | M                      |

### Parent ingest

| #   | Legacy behaviour                                    | Python location                                                                         | C++ status | Proposed design                                                                                                                      | Proving tests                        | Class |
| --- | --------------------------------------------------- | --------------------------------------------------------------------------------------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------ | ----- |
| I1  | Receive child data                                  | `updateSubscriptions` (wildcard), `_processMovingObjectMessage`                         | Absent     | `MessageHandler` subscribes `external/{publisher_id}/+` for each loaded link                                                         | NEX-T21491, H-01                     | M     |
| I2  | Drop own root-scene echo                            | `_isOwnHierarchyEcho`                                                                   | Not needed | Cannot happen: no wildcard, so an unlinked publisher is never received. Kept as observable behaviour                                 | H-01 (negative)                      | X     |
| I3  | Resolve sender to parent; drop unknown senders      | `_handleChildSceneObject`                                                               | Absent     | Lookup table `publisher_id → (parent scene, transform, retrack)` built at load                                                       | H-01, NEX-T21482, unit               | M     |
| I4  | Recover a missing parent for a remote child         | `_parentUidForRemoteChild`                                                              | Not needed | Link rows from `GET scenes/child` always carry `parent`                                                                              | Unit                                 | X     |
| I5  | Move translation and rotation into the parent frame | `scene.py::_sceneObservationToWorld`                                                    | Partial    | Pose-only `CoordinateTransformer` per link; the 3D-detection maths already exists                                                    | NEX-T10439, H-02                     | M     |
| I6  | Transform given as matrix, euler or quaternion      | Manager normalises into `cameraPose` (`manager/…/serializers.py::ChildSceneSerializer`) | Not needed | Tracker reads only the normalised `{translation, rotation, scale}`. No type-specific C++                                             | H-02 (parametrized over three types) | M     |
| I7  | `lat_long_alt` child objects converted to ECEF      | `_sceneObservationToWorld`, `convertLLAToECEF`                                          | Absent     | Not ported. Hierarchy objects always carry `translation`; the Tracker uses it and ignores `lat_long_alt`. Geospatial input is ADR 16 | Unit; see D9                         | D     |
| I8  | Stale child messages dropped by lag                 | `_processMovingObjectMessage` (`max_lag`, `rewrite_bad_time`)                           | Partial    | Existing `max_lag_s` check applies to child messages too                                                                             | H-15                                 | M     |

### Retrack

| #   | Legacy behaviour                                                   | Python location                                                    | C++ status | Proposed design                                                                                     | Proving tests                | Class |
| --- | ------------------------------------------------------------------ | ------------------------------------------------------------------ | ---------- | --------------------------------------------------------------------------------------------------- | ---------------------------- | ----- |
| R1  | `retrack=True`: child objects are observations; parent assigns IDs | `createMovingObjectsForSceneData` → `tracker.trackObjects`         | Absent     | Child message becomes a `DetectionBatch` of 3D detections in the parent scope                       | NEX-T21493, H-03             | M     |
| R2  | `retrack=True`: overlap between children and cameras is merged     | Legacy tracker association                                         | Absent     | RobotVision multi-source association, unchanged                                                     | H-03                         | M     |
| R3  | `retrack=False`: child ID kept                                     | `mergeAlreadyTrackedObjects` (`setGID(obj.oid)`)                   | Absent     | Pass-through table keyed by `(publisher_id, id)`; ID copied verbatim                                | NEX-T21492, NEX-T21708, H-04 | M     |
| R4  | `retrack=False`: rotation, angular velocity, uncertainty trusted   | `_promoteTrustedChildState`                                        | Absent     | Copied into the typed `Track`; rotation composed with the link rotation                             | H-04                         | M     |
| R5  | `retrack=False`: unreported objects kept for 0.333 s               | `mergeAlreadyTrackedObjects`, `MAX_UNRELIABLE_TIME`                | Absent     | A publisher's set expires `non_measurement_time_dynamic_s` after its last message                   | H-06                         | M     |
| R6  | `retrack=False`: velocity published as `[0, 0, 0]`                 | `moving_object.py` (`self.velocity = None`), `_normalizedVelocity` | Absent     | Open question OQ-1. Proposed: rotate and scale the child velocity (correct), not reproduce the zero | H-04                         | M     |
| R7  | Toggle `retrack` at runtime                                        | `handleDatabaseMessage` (in place)                                 | Absent     | Restart on `cmd/database` reloads the link                                                          | NEX-T21494, H-08             | M     |

### Visibility, events, remote children, topology

| #   | Legacy behaviour                                                                         | Python location                                                     | C++ status | Proposed design                                                                                                                         | Proving tests                  | Class |
| --- | ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------- | ---------- | --------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------ | ----- |
| V1  | Parent visibility for retracked and trusted objects                                      | `scene.py::finishProcessing`, `_updateVisible`                      | Present    | Analytics recomputes visibility for every object in parent `data/scene`. Tracker does not forward child `visibility` or `camera_bounds` | H-09                           | M     |
| E1  | Child's own region and sensor events                                                     | Controller analytics                                                | Present    | Analytics generates them from `data/scene` in the `tracker` profile                                                                     | NEX-T21477–21479 (child side)  | M     |
| E2  | Child events republished on the parent topic, transformed, with `from_child_scene` chain | `republishEvents`, `transformObjectsinEvent`, `applyChildTransform` | Absent     | Move the logic to `scene_common`; Analytics subscribes to child event topics when the flag is on                                        | NEX-T21477–21483, 29236, 29237 | M     |
| E3  | Parent regions triggered by child objects                                                | Controller analytics on parent objects                              | Present\*  | Falls out once child objects appear in parent `data/scene`                                                                              | H-12                           | M     |
| M1  | Remote child data over a second broker                                                   | `child_scene_controller.py`                                         | Absent     | Relay in Analytics republishes remote `external/` on the local broker                                                                   | H-07                           | M     |
| M2  | `SYS_CHILDSCENE_STATUS`                                                                  | `child_scene_controller.py::publishStatus`                          | Absent     | Same class, hosted by Analytics                                                                                                         | H-07                           | M     |
| M3  | Remote catalogs cached in the link row                                                   | `child_scene_controller.py`, `updateChildScene(cached_*)`           | Partial    | Child side present (Analytics catalogs). Parent side moves with the relay; writes only on change                                        | H-07, moved unit tests         | M     |
| T1  | One parent per scene, no cycles                                                          | Manager validation                                                  | Present    | Manager is shared by both stacks                                                                                                        | NEX-T10439 (REST checks)       | M     |
| T2  | Multi-level hierarchies                                                                  | Recursion through `external/` at each level                         | Absent     | Same recursion: each level's Analytics publishes `external/`, each parent Tracker binds its children                                    | H-05                           | M     |
| T3  | Mixed legacy and C++ stacks in one hierarchy                                             | Not applicable                                                      | Absent     | Works through the unchanged wire. Remote links only (one stack runs one tracker implementation)                                         | H-14                           | M     |

\* Present in the sense that no new code is required once ingest lands.

## 4. Architecture decision

### 4.1 Constraints that decide it

| #   | Constraint                                                                                                                            | Source                                                                                        |
| --- | ------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| C1  | `data/scene/{scene}/{type}` has one publisher and each message is the full object set. Analytics and `reid-service` both rely on this | `service.py::handleSceneDataMessage`; `reid/src/reid/ingest.py` (subscribes `data/scene/+/+`) |
| C2  | Global identity, sensor readings and events are produced by Analytics, after the Tracker                                              | `service.py::handleSceneDataMessage`; `docs/design/reid-service.md`                           |
| C3  | The Tracker is distroless, has one MQTT client and no broker credentials                                                              | `tracker/inc/config_loader.hpp::MqttConfig`                                                   |
| C4  | The Tracker restarts on every database change                                                                                         | `message_handler.cpp::handleDatabaseUpdateMessage`                                            |
| C5  | Legacy stacks must keep working in the same hierarchy                                                                                 | Brief, mixed-hierarchy requirement                                                            |
| C6  | Services stay unaware of hierarchy specifics; a child is "pose + observations". Publishers own their topic and consumers bind         | ADR 13 (recursive hierarchy), ADR 16 (binding record)                                         |

### 4.2 Options

| Option                                                                                | Verdict    | Reason                                                                                                                                                                                                                            |
| ------------------------------------------------------------------------------------- | ---------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| (a) Ingest and publish inside the Tracker                                             | Half taken | Ingest fits. Publish does not: the Tracker has no global ID, no sensors and no regions (C2), so its `external/` would differ from the legacy wire (C5). Remote children would need a second authenticated client in C++ (C3)      |
| (b) Child as an external publisher; Tracker consumes already-transformed observations | Half taken | The publisher model is taken as is. "Already transformed" is not: something would have to transform and republish, which is option (c). The Tracker already applies a source pose to 3D detections, so the extra hop buys nothing |
| (c) Separate thin binder service                                                      | Rejected   | A new image, build target, publish approval, compose and Helm entry (`.github/skills/makefile/SKILL.md`). One more hop on the latency path. For `retrack=False` it would have to write into parent `data/scene`, which breaks C1  |
| Parent Tracker reads the child's `data/scene` directly                                | Rejected   | No global ID and no sensors on that topic (C2), not what legacy children publish (C5), no `external_update_rate`                                                                                                                  |
| Merge `retrack=False` objects in the parent's Analytics                               | Rejected   | The parent's `data/scene` would no longer be the full set that `reid-service` and other consumers see (C1)                                                                                                                        |

**Decision.** Take the publisher model of (b) and the ingest half of (a):

- The child scene is an ADR 16 publisher on `external/{scene_uid}/{thing_type}`.
- The parent Tracker is the consumer-side binder for `static_child` links. Internally a
  link is a generic posed source (`SourceBinding{publisher_id, transform, retrack}`), not a
  hierarchy concept. ADR 16 external sources can reuse the same structure later.
- Analytics does the three jobs that need identity, sensors or a second broker.

### 4.3 How the Tracker side works

| Step      | What happens                                                                                                                                                                                                                                                                   | Code touched                                                    |
| --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------- |
| Load      | `ApiSceneLoader` makes one more REST call, `GET scenes/child`, and attaches each row to its parent scene as `children: [{uid, retrack, transform}]`. `uid` is `child` for a local link and `remote_child_id` for a remote one. The file loader reads the same `children` array | `api_scene_loader.cpp`, `scene_loader.hpp`, `scene.schema.json` |
| Subscribe | For each binding, subscribe `scenescape/external/{uid}/+`                                                                                                                                                                                                                      | `message_handler.cpp::start`                                    |
| Parse     | Validate against the already loaded `scene-data.schema.json`, apply the existing `max_lag_s` check, and add a batch to the parent scope under the source slot `uid`                                                                                                            | `message_handler.cpp`                                           |
| Transform | A `CoordinateTransformer` built from extrinsics only (no intrinsics) moves translation and rotation; size is copied                                                                                                                                                            | `coordinate_transformer.cpp`, `observation_processor.cpp`       |
| Track     | `retrack=True`: the batch holds detections and goes to RobotVision like any 3D detection. `retrack=False`: the batch holds child tracks and updates the pass-through table                                                                                                     | `tracking_worker.cpp`                                           |
| Publish   | Unchanged. Pass-through tracks are appended to the scope's track list before `TrackPublisher`                                                                                                                                                                                  | `tracking_worker.cpp`                                           |

**The pass-through table** is a map `publisher_id → {tracks, last_update}` owned by the
scope's worker:

- A child message replaces that publisher's set. An empty message empties it.
- A set that has not been refreshed for `non_measurement_time_dynamic_s` is removed. The
  check runs when the scope processes a chunk; there is no timer.
- Fields copied are an allow-list: `id`, category, `translation`, `rotation`, `velocity`,
  `angular_velocity`, `size`, `confidence`, `metadata` without `reid`, `uncertainty`.
  Child `visibility`, `camera_bounds`, `sensors`, `regions` and `lat_long_alt` are not
  copied, because they describe the child scene.

### 4.4 Answers to the required questions

**How does `retrack=False` fit the RobotVision worker model?** It does not go through
RobotVision at all, which is the meaning of "trusted". It rides in the same buffer, chunk
and worker as everything else, as extra data on the batch. The worker keeps the only new
state, the table above.

**Child data at `external_update_rate` against time-chunked processing.** A child is one
slot in the keep-latest buffer, so it behaves like a camera with its own frame rate:

- Faster than the chunk rate (Manager default 30 Hz against `time_chunking_rate_fps` 15):
  the newest message per chunk wins. Superseded messages show up in the existing
  `tracker.time_chunking.duplicated_cameras` counter.
- Slower than the chunk rate: chunks without child data carry no batch for that source;
  tracks coast. With default settings a child must publish at 1.25 Hz or more
  (`1 / non_measurement_time_dynamic_s`) for its objects to stay continuous in the parent,
  in both retrack modes. The legacy limit is about 3 to 4 Hz (0.2666 s and 0.3333 s in
  `tracking.py`).
- A camera-less parent publishes at the child's rate, aligned to chunk boundaries.

**Remote children from a distroless C++ service.** The Tracker never leaves its own
broker. A relay hosted by the parent's Analytics reuses `ChildSceneController` (moved to
`scene_common`, with callbacks instead of a Controller reference) and does four things:
republishes remote `external/{remote_child_id}/+` unchanged on the local broker, feeds
remote events into the shared republish function, writes catalogs to the link row, and
publishes `SYS_CHILDSCENE_STATUS`. Alternatives rejected: a second authenticated client
in C++ (new config, secrets and TLS surface in a distroless image), a static Mosquitto
bridge (not driven by the Manager, no status topic), a new service (cost of option c).

**Link changes while the Tracker restarts on every `cmd/database`.** The restart is the
mechanism. `ChildScene.save` and `delete` already send `cmd/database`
(`manager/src/manager/models.py::sendUpdateCommand`), so link, transform and `retrack`
edits reach the Tracker with no new code. Differences from legacy, which updates in
place:

- All parent track IDs produced by retracking are reset by any database edit.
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

**ADR open questions.**

| Question                                                                              | Blocks this work? | Position taken                                                                                                            |
| ------------------------------------------------------------------------------------- | ----------------- | ------------------------------------------------------------------------------------------------------------------------- |
| ADR 13 "Retracking redesign"                                                          | No                | Port the per-link `retrack` flag as is. Object-type-based retracking and "first UUID persists" stay open                  |
| ADR 13 "Temporal fidelity control"                                                    | No                | Keep the child-side `external_update_rate`. The parent additionally samples to its chunk rate for free                    |
| ADR 13 "Scene Graph ownership" (phase 2)                                              | No                | Links are read from the Manager REST API. When the Scene Graph exists, only the loader changes                            |
| ADR 15 "How should a retracking parent use the child's global ID?" and the other five | No for parity     | They concern cross-level ReID under `retrack=True`. They block only that, and it is deferred ([Section 8](#8-reid-scope)) |

### 4.5 What bypasses the data-oriented, time-chunked design

| Item                                         | Bypass?                   | Note                                                                                                                                      |
| -------------------------------------------- | ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `retrack=False` pass-through                 | Bypasses RobotVision only | Intended. Still buffered, chunked and published by the worker. No per-message publish                                                     |
| Pass-through expiry                          | No                        | Evaluated at chunk time, no timer thread                                                                                                  |
| Link changes                                 | No                        | Restart, as for every other configuration change                                                                                          |
| Remote children, events, `external/` publish | Not in the Tracker        | All in Analytics                                                                                                                          |
| Forwarding child data on arrival             | Deliberately not done     | It would bypass chunking. The price is up to one chunk period (67 ms at 15 fps) of extra latency per hierarchy level compared with legacy |

### 4.6 ADR impact

A new ADR is recommended, because two accepted ADRs are extended and two design-doc
non-goals are reversed:

- ADR 13: hierarchy migration (phase 6) is delivered before the Scene Graph (phase 2);
  Analytics gains the hierarchy publish, event republish and remote relay.
- ADR 16: the Tracker becomes a binder for `static_child`; the binding's `retrack` is
  honoured for children; the "root scenes must not emit" sentence is relaxed (D5).
- `docs/design/tracker-service.md`: non-goals "Scene hierarchy" and "Multi-scene fusion".

**Draft TLDR for ADR 0020, "Scene hierarchy on the Tracker service path".**

> Scene hierarchy is delivered on the Tracker path without a hierarchy-aware Tracker. A
> child scene is an ADR 16 publisher on `scenescape/external/{scene_uid}/{thing_type}`.
> The parent's Tracker binds to it as one more posed source (a `static_child` binding
> with a fixed transform and a `retrack` flag) and subscribes per link. Observations with
> `retrack=true` are fused by the existing tracker; objects with `retrack=false` pass
> through with their identity. Analytics, which owns identity, sensors and events,
> publishes the hierarchy output, republishes child events and relays remote children.
> Link changes are applied by the Tracker's restart on database change. This extends
> ADR 13 (hierarchy no longer waits for the Scene Graph; the retracking redesign stays
> open) and ADR 16 (the Tracker is a binder; root scenes may publish because consumers
> subscribe selectively).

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

No new option and no new `TRACKER_*` variable. `tracker/inc/env_vars.hpp` and
`tracker/src/config_loader.cpp` are not touched. The pass-through timeout reuses
`tracking.non_measurement_time_dynamic_s`, which already has the override
`TRACKER_NON_MEASUREMENT_TIME_DYNAMIC_S` (`tracker/inc/env_vars.hpp`).

Fallback if owners want independent tuning (OQ-2): one option
`tracking.child_timeout_s` with `TRACKER_CHILD_TIMEOUT_S`.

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

### Phase 0: decisions and test groundwork (no product code)

| PR  | Content                                                                                                                                                                                                                                                  | Definition of done                                                                                        | Verification                                                                                                                                 |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| 0.1 | ADR 0020 as `Proposed`; owner decisions OQ-1 to OQ-6 recorded                                                                                                                                                                                            | ADR reviewed; decisions written into it                                                                   | `make prettier-check`                                                                                                                        |
| 0.2 | Stack-agnostic helpers: `tracker_variant(profile)`, `FULL_STACK_TRACKER`, a `both_stacks(...)` parametrize helper, pixel boxes in shared helpers, readiness probe instead of fixed sleeps ([Section 7.3](#73-making-the-black-box-tests-stack-agnostic)) | Existing hierarchy tests unchanged in meaning and green on legacy                                         | `pytest tests/functional/test_scene_retrack.py tests/functional/test_child_scenes.py tests/functional/test_child_scene_event_propagation.py` |
| 0.3 | New black-box tests H-01 to H-14 on the legacy profile only; non-ReID multi-instance profile `HIER_CONTROLLER`                                                                                                                                           | Each test green on legacy three times in a row; real Zephyr IDs allocated; `make check-zephyr-ids` passes | `pytest tests/functional/test_hierarchy_*.py` (new files), `make check-zephyr-ids`                                                           |
| 0.4 | Tracker parameter added to every hierarchy test as strict expected-failure; `HIER_TRACKER` compose files; a CI lane that builds the tracker image and runs the hierarchy suite on both stacks                                                            | Legacy lane green; tracker lane reports only expected failures                                            | `make tracker && pytest tests/functional -k "hierarchy or retrack or child_scene"`                                                           |

### Phase 1: child side, Analytics publishes `external/`

| PR  | Content                                                                                                                 | Definition of done                                                                                                                                                             | Verification                                                                                                      |
| --- | ----------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------- |
| 1.1 | `--hierarchy` flag; `publishExternalDetections` in Analytics (about 30 lines); test compose override that sets the flag | Analytics unit tests: off by default, rate-limited, sensors included, agent fields removed, no `metadata.reid`. NEX-T21707, NEX-T21709 and H-10 flipped to required on Tracker | `pytest tests/sscape_tests/analytics/`, then `make analytics` and `pytest tests/functional/test_scene_retrack.py` |

After this PR a C++ child already works under a legacy parent (half of H-14).

### Phase 2: parent side, Tracker ingest with `retrack=True`

| PR  | Content                                                                                                                                                            | Definition of done                                                                                                                                                                                                                                            | Verification                                                                                                   |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| 2.1 | `Scene.children`, `scene.schema.json`, `ApiSceneLoader` reads `scenes/child`, file loader, `SceneRegistry` lookup by publisher, mock Manager endpoint and fixtures | GoogleTest for loader, schema and registry. Camera-less parent loads. No runtime behaviour change                                                                                                                                                             | `make -C tracker test-unit-coverage`, `make -C tracker lint-all`, `make -C tracker test-service`               |
| 2.2 | Per-link subscription, `external/` parser, pose-only transformer, child source in the parent scope                                                                 | GoogleTest and service tests ([Section 7.2](#72-white-box-behaviour-and-where-it-is-tested-next)). NEX-T21493, NEX-T10439, NEX-T10520, H-01, H-12 and the `retrack=True` cases of H-02, H-03, H-09 flipped. Load gate passes, baseline and hierarchy scenario | The three commands above, plus `make -C tracker test-load` and `NUM_CHILD_SOURCES=2 make -C tracker test-load` |

### Phase 3: `retrack=False` pass-through

| PR  | Content                                                                                | Definition of done                                                                                                                                                                                                    | Verification                 |
| --- | -------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------- |
| 3.1 | Trusted tracks on the batch, pass-through table in the worker, expiry, allow-list copy | GoogleTest and service tests. NEX-T21491, 21492, 21494, 21708, 28657, H-04, H-06, H-08, H-13, the object part of H-05 and the `retrack=False` cases of H-02, H-03, H-09 flipped. Load gate with `CHILD_RETRACK=false` | Same four commands as PR 2.2 |

### Phase 4: event propagation in Analytics

| PR  | Content                                                                                                                | Definition of done                                                                      | Verification                                                                                              |
| --- | ---------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| 4.1 | Pure refactor: `republishEvents` and `transformObjectsinEvent` become a function in `scene_common`; Controller uses it | Controller unit tests and event functional tests unchanged and green on legacy          | `make run_unit_tests`, `make controller`, `pytest tests/functional/test_child_scene_event_propagation.py` |
| 4.2 | Analytics subscribes to child event topics and republishes when the flag is on                                         | Analytics unit tests. NEX-T21477–21483, 29236, 29237 and the event part of H-05 flipped | `pytest tests/sscape_tests/analytics/`, `make analytics`, same functional file                            |

### Phase 5: remote children

| PR  | Content                                                                                                      | Definition of done                                                                                                          | Verification                                                                 |
| --- | ------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| 5.1 | Pure refactor: `ChildSceneController` moves to `scene_common` and takes callbacks; Controller passes its own | `TestSceneControllerRemoteChildParent`, `TestChildSceneControllerCatalogs` move with it and pass; legacy remote tests green | `make run_unit_tests`, `make controller`, legacy H-07                        |
| 5.2 | Analytics hosts the relay when the flag is on; catalogs written only on change                               | Unit test for write-on-change. H-07 and H-14 flipped on `HIER_TRACKER` and the mixed profiles                               | `make analytics tracker`, `pytest tests/functional/test_hierarchy_remote.py` |

### Phase 6: deployment, documentation, parity gate

| PR  | Content                                                                                             | Definition of done                                                                                         | Verification                                                       |
| --- | --------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| 6.1 | Compose and Helm set the flag in Tracker deployments; `TRACKER_MAX_LAG_S` guidance for remote links | `make demo-tracker` shows a two-level local hierarchy; `helm template` renders with `tracker.enabled=true` | Manual demo check, `helm template`, `make -C tracker test-service` |
| 6.2 | Documentation ([Section 9](#9-docs-and-deployment)); ADR 0020 to `Accepted`                         | Docs reviewed                                                                                              | `make prettier-check`                                              |
| 6.3 | Parity gate: no expected-failure left; optional evaluation scenario                                 | [Section 7.5](#75-gating-rule) final gate green                                                            | Commands of Section 7.5                                            |

### Load and performance gate

- Baseline unchanged: `make -C tracker test-load` (4 cameras × 15 fps × 300 objects) must
  still meet the SLIs of `docs/design/tracker-service.md`: p50 below 100 ms, p99 below
  133 ms, 60 msg/s sustained, dropped below 0.1%.
- Hierarchy scenario: `tracker/test/load/simulate-detections.js` gains `NUM_CHILD_SOURCES`
  (default 0) and `CHILD_RETRACK`; child sources publish `external/` messages with
  `NUM_OBJECTS` objects at `FPS`. Proposed gate: 2 cameras + 2 child sources, 15 Hz, 300
  objects, both retrack modes, same SLI thresholds. `simulate-detections.test.mjs` and
  `sli.py` are extended accordingly.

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
geospatial files exercise ADR 16 sources, which the Tracker does not ingest; they stay
Controller-only and are outside this plan.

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

| Legacy white-box test                                                                      | Behaviour                                          | Planned test                                                                                                                             |
| ------------------------------------------------------------------------------------------ | -------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `test_time_chunking_accepts_child_scene_source`, `…_no_warning_for_child_scene_source`     | A child is a valid chunk source                    | `time_chunk_buffer_test.cpp`: child publisher occupies its own slot. `message_handler_test.cpp`: bound publisher's message is buffered   |
| `…_buckets_already_tracked_external_source_by_uid`                                         | Trusted data is kept per source                    | `time_chunk_buffer_test.cpp`: keep-latest per publisher. `tracking_worker_test.cpp`: table keyed by publisher                            |
| `…_empty_batch_uses_empty_frame_sentinel`                                                  | An empty child frame clears                        | `tracking_worker_test.cpp`: empty batch empties the publisher's set. Black-box: H-06                                                     |
| `test_processSceneData_rejects_lat_long_alt_plus_translation`                              | Both position forms rejected                       | Not ported (D9). `message_handler_test.cpp` pins the new rule: `translation` is used, `lat_long_alt` ignored                             |
| `test_processSceneData_splits_retracked_vs_child_objects`                                  | Routing by `retrack`                               | `message_handler_test.cpp`: detections for `retrack=true`, trusted tracks for `retrack=false`. Black-box: NEX-T21492, 21493              |
| `…_retrack_true_preserves_reid`, `…_drops_top_level_reid`                                  | Embedding handling on ingest                       | `message_handler_test.cpp`: `reid` and `metadata.reid` dropped in both modes ([Section 8](#8-reid-scope))                                |
| `test_processSceneData_applies_child_translation`                                          | Transform                                          | `coordinate_transformer_test.cpp`: pose-only translation, rotation composition, scale. Black-box: H-02                                   |
| `test_finishProcessing_computes_visibility_for_both_…`                                     | Visibility on both paths                           | Analytics unit test on `_updateVisible` with child-derived tracks. Black-box: H-09                                                       |
| `test_processCameraData_strips_claimed_reid_provenance`                                    | Camera trust boundary for ReID claims              | Not hierarchy ingest. Stays Controller-only; follows the `reid-service` work ([Section 8](#8-reid-scope))                                |
| `test_publish_external_detections_*`, `test_publish_external_wires_*`                      | Child publish                                      | `tests/sscape_tests/analytics/test_service.py`: same cases for the Analytics port. Black-box: NEX-T21707, 21709                          |
| `test_hierarchy_reid_policy_*`, `TestHierarchyReidPublishPolicyResolvesCorrectUUIDManager` | ADR 15 policy                                      | Stay Controller-only; deferred to the `reid-service` work                                                                                |
| `TestSceneControllerHandleChildSceneObject`, `TestHandleMovingObjectExternal`              | Echo ignored, forwarded to parent, unknown dropped | `scene_registry_test.cpp`: lookup by publisher. `message_handler_test.cpp`: subscribes only bound publishers. Service and H-01 negatives |
| `TestUpdateSubscriptionsExternalWildcard`                                                  | Subscriptions and link transforms                  | `message_handler_test.cpp`: one subscription per binding. `api_scene_loader_test.cpp`: link without transform defaults to identity       |
| `TestSceneControllerRemoteChildParent`, `TestChildSceneControllerCatalogs`                 | Remote links                                       | Move with the class to the `scene_common` unit suite; add "catalog written only on change"                                               |
| `test_cache_manager.py` nested child edits                                                 | In-place link update                               | Not needed. Service test: link change → restart → new binding active. Black-box: NEX-T21494, H-08                                        |

New Tracker service tests (`tracker/test/service/test_hierarchy.py`, fixtures for the
mock Manager `scenes/child` endpoint and a file-based scene with `children`):

- child source with `retrack=true` produces a parent track at the transformed position;
- child source with `retrack=false` keeps ID and state;
- an unbound publisher is ignored;
- a camera-less parent scene loads and publishes;
- trusted tracks expire after the child stops;
- a link change followed by `cmd/database` restarts the service and the new link works;
- H-15 (lag, schema and category rejections, with a valid message as control).

### 7.3 Making the black-box tests stack-agnostic

**Profiles.** Follow `TRACK_ANNOTATION_CONTROLLER` / `TRACK_ANNOTATION_TRACKER`
(`tests/utils/profiles.py`):

- A helper `tracker_variant(profile)` generalises what `TRACK_ANNOTATION_TRACKER` does by
  hand: replace `compose.scene.yml` with `compose.tracker.yml`, drop the `scene`
  readiness entry, add `"tracker": WaitConfig(log_pattern="MQTT connected")`, and append
  the Analytics hierarchy override.
- `FULL_STACK_TRACKER = tracker_variant(FULL_STACK)` covers every local-hierarchy test.
- Multi-instance: `HIER_CONTROLLER` (the existing `tests/compose/hierarchy/*` files
  without VDMS) and `HIER_TRACKER` (new `compose.{parent,child1,child2}-tracker.yml`,
  plus `compose.child{1,2}-analytics.yml`, since today only `parent-analytics` exists).
  The Tracker files set `TRACKER_MAX_LAG_S=10` to match the `--maxlag 10` of the legacy
  hierarchy compose files. Mixed profiles combine one legacy and one Tracker instance.
- `tests/conftest.py` allocates hierarchy ports only for profile names starting with
  `reid_hier`; this becomes a profile attribute.
- A decorator `both_stacks(controller_profile, tracker=...)` wraps the
  `pytest.mark.parametrize('_env_matrix_setup', …, indirect=True)` pattern of
  `test_track_annotation.py`. The `tracker` argument is `"required"`,
  `"xfail:<phase>"` or `"skip:<reason>"`, so the parity state of a test is one argument
  next to the test.

**Leaks and how to neutralise them without weakening the test.**

| #   | Leak                                                                                                                                              | Where                                                                      | Fix                                                                                                                                         |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| L1  | Normalized `bounding_box` input. The Tracker accepts `bounding_box_px` only (`camera-data.schema.json`); the Controller accepts both (`scene.py`) | `objData` fixture, `common_retrack.py`, `common_child.py`, NEX-T10520      | Publish `bounding_box_px` everywhere. Same scenario, same assertions                                                                        |
| L2  | Readiness by log line (`"Subscribed to"`)                                                                                                         | `tests/utils/profiles.py` (`_SCENE`, `_ANALYTICS`)                         | Allowed only in `ServiceProfile.wait_for`, never in a test body. Tests use the black-box probe                                              |
| L3  | The readiness probe itself publishes a normalized box                                                                                             | `tests/utils/scene_ready.py::wait_for_tracker_ready`                       | Switch the probe to `bounding_box_px`                                                                                                       |
| L4  | Fixed sleeps after link or `retrack` changes                                                                                                      | `test_child_scenes.py` (`CONTROLLER_SYNC_DELAY`), `common_remote_child.py` | Wait for an observable condition (probe object visible in the parent) with a budget that covers a Tracker restart                           |
| L5  | Pairing child and parent samples by arrival order                                                                                                 | NEX-T10439                                                                 | Pair by timestamp (retrack=True) or by ID (retrack=False). Keep the MSE bound                                                               |
| L6  | Import of `controller.tools.analytics.library.metrics`                                                                                            | `test_child_scenes.py`                                                     | Compute the MSE in the test or in `tests/utils`                                                                                             |
| L7  | Container logs and service names (`parent-scene`, `"FELL BEHIND"`)                                                                                | `test_hierarchy_reid_db_scope.py`                                          | Diagnostics only; take service names from the profile. No assertion may depend on a log line                                                |
| L8  | ID format                                                                                                                                         | Any ID comparison                                                          | Compare sets and equality only. Never assume UUID or integer form                                                                           |
| L9  | `unique_detection_count`                                                                                                                          | Only `tests/functional/test_reid_unique_count.py` (not hierarchy)          | Keep it out of hierarchy tests                                                                                                              |
| L10 | Controller-only expectations: parent's own `DATA_EXTERNAL`, `will_enroll` provenance                                                              | NEX-T28651, NEX-T28654                                                     | Stay legacy-only with an explicit `skip` reason until the ReID follow-up                                                                    |
| L11 | Weak assertion: only finiteness of translations is checked                                                                                        | NEX-T21708                                                                 | Strengthen on both stacks: parent translation equals transformed child translation for the same ID                                          |
| L12 | Negative tests that pass when nothing works                                                                                                       | NEX-T21482, NEX-T29237, NEX-T28655                                         | Cannot be expected-failures. Each is paired with a positive test and only counts once that one is required ([Section 7.5](#75-gating-rule)) |

**Two ways to drive a child.** Both are black-box:

- _End to end_: camera detections into a real child scene. Used where the child stack is
  part of what is tested (publish rate, sensors, events, remote links).
- _Wire level_: the test publishes `external/{child_uid}/{type}` itself for a child scene
  that exists in the Manager but receives no camera data. Used where exact numbers
  matter (transform, kinematics, counts, dropout). The topic is the contract, so this is
  valid on both stacks.

### 7.4 New black-box tests

Zephyr IDs below are placeholders. Real `NEX-T#####` IDs are allocated before merge;
`make check-zephyr-ids` rejects anything else. Unless stated, the module declares
`SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)` and each test
is decorated with `both_stacks(FULL_STACK, tracker=…)`. "Level F" is a functional test in
`tests/functional/`; "Level S" is a Tracker service test in `tracker/test/service/`.
Tests that cover both retrack modes are parametrized by mode, so each case can be
flipped in its own phase. Links created without an explicit mode use `retrack=True`, the
Manager default (`manager/src/manager/models.py`); this is what NEX-T10439 and the event
propagation tests do.

**H-01 Unlinked publishers are not ingested** (`NEX-T-TBD-H01`, level F and S)

- Scenario: root scene Demo with a camera; a second scene S2 that is not linked.
- Inputs: camera detections for one person in Demo; wire-level objects on `external/{S2}/person`.
- Positive: after linking S2 under Demo (default link, `retrack=True`), Demo reports a
  second object at S2's transformed position.
- Negative: before linking, Demo reports exactly one object for the whole observation
  window. Demo's own `external/` output does not come back as a second object.

**H-02 Transform correctness** (`NEX-T-TBD-H02`, level F)

- Scenario: camera-less parent, one child. Parametrized over transform type (matrix,
  euler, quaternion) and pose (translation only; yaw 90°; yaw 90° with uniform scale 2;
  rotation about three axes).
- Inputs: wire-level child object at a known position with a known quaternion.
- Positive (`retrack=False`): parent translation equals the expected value within 1 mm,
  rotation equals the composed quaternion up to sign, size unchanged. The expected values
  come from a small numpy implementation in the test, not from `scene_common.transform`.
  The three transform types give the same parent output for the same physical pose.
- Positive (`retrack=True`): the parent track converges within 0.1 m.
- Negative: changing only the link transform changes the parent output accordingly, so an
  ignored transform cannot pass.

**H-03 Two overlapping children under `retrack=True`** (`NEX-T-TBD-H03`, level F)

- Scenario: camera-less parent with children C1 and C2.
- Inputs: one person reported by both children at the same parent-frame position, moving
  for 5 s; one person only in C1; one only in C2.
- Positive: the parent reports exactly three objects, stable for at least 3 s. None of
  their IDs is a child ID. The shared person's parent ID does not change.
- Negative: the same input with `retrack=False` gives four objects carrying the four
  child IDs. This pins the documented difference between the modes.

**H-04 `retrack=False` preserves identity and kinematics** (`NEX-T-TBD-H04`, level F)

- Inputs: wire-level child object with fixed `id`, `velocity`, `rotation`,
  `angular_velocity`, `uncertainty`, `metadata` and `confidence`, moving for 3 s, under a
  link with yaw 90°.
- Positive: on parent `data/scene` and regulated output the ID is identical in every
  message; rotation is the composed quaternion; `angular_velocity`, `uncertainty`,
  `metadata` and `confidence` are equal to the child's; velocity follows OQ-1; there is
  no `metadata.reid`.
- Negative: under `retrack=True` the child ID never appears in the parent.
- Phase 0 also records which extra child fields survive on legacy (`first_seen`,
  `sensors`), as input to OQ-5.

**H-05 Three levels** (`NEX-T-TBD-H05`, level F)

- Scenario: A ← B ← C, with link transforms that do not commute.
- Positive: an object injected at C appears in B at `T_BC·p` and in A at `T_AB·T_BC·p`.
  With `retrack=False` on both links the ID is the same on all three levels. With
  `retrack=True` on B→A, A shows a new ID while B keeps C's. A region event raised in C
  arrives on A's event topic with `from_child_scene` equal to `"B > C"`.
- Negative: after unlinking B from A, A receives nothing while B still receives from C.

**H-06 Child dropout and recovery** (`NEX-T-TBD-H06`, level F)

- Inputs: child publishes at 10 Hz, stops for 5 s, resumes. The parent has its own camera
  traffic so that it keeps publishing.
- Positive: child-derived objects leave the parent output within 2 s of the last child
  message and return within 2 s of the resume. With `retrack=False` the ID is the same
  before and after.
- Negative: an explicit empty child frame removes `retrack=False` objects from the next
  parent outputs (within 0.5 s). For a camera-less parent, no parent message contains
  the object later than 2 s after the last child message.

**H-07 Remote child: data, status, events, catalog** (`NEX-T-TBD-H07`, level F)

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

- Inputs: child publishes continuously while the test edits the link through REST.
- Positive: after linking, child objects appear in the parent within the link budget;
  after relinking with another transform, positions follow the new transform; after
  toggling `retrack`, the ID behaviour flips.
- Negative: after unlinking, no child-derived object appears for the observation window.
- The link budget covers a Tracker restart and is waited for by condition, not by sleep.

**H-09 Visibility in a hierarchy** (`NEX-T-TBD-H09`, level F)

- Scenario: parent with its own camera. One child object lands inside the parent
  camera's field of view, one outside. Both retrack modes.
- Positive: the first object's `visibility` contains the parent camera ID.
- Negative: the second object's `visibility` is empty; no child camera ID ever appears;
  with a camera-less parent `visibility` is empty.

**H-10 `external_update_rate`** (`NEX-T-TBD-H10`, level F, extends NEX-T21709)

- Inputs: camera detections at 30 fps into the child; rate set to 5, 10 and 30 Hz.
- Positive: the measured `external/` rate is between 0.5× and 2× the target. At 5 Hz the
  parent object is present without gaps for 10 s in both retrack modes.
- Negative: lowering the rate from 30 to 5 Hz through REST lowers the measured rate.

**H-11 Sensors in hierarchy output** (`NEX-T-TBD-H11`, level F)

- Scenario: child scene with a sensor region.
- Positive: an object inside the region carries the sensor reading in `sensors` on the
  child's `external/` output.
- Negative: an object outside the region does not.
- What the parent shows for child sensor readings is recorded on legacy first (OQ-5).

**H-12 Parent region triggered by a child object** (`NEX-T-TBD-H12`, level F)

- Scenario: region of interest defined in the parent; child object whose transformed
  position enters it.
- Positive: an enter event on the parent's event topic, without `from_child_scene`.
- Negative: a child object outside the region raises no event.

**H-13 High object counts** (`NEX-T-TBD-H13`, level F)

- Inputs: wire-level child with N objects (N fixed in Phase 0 at what legacy sustains;
  starting point 100 objects at 10 Hz for 30 s), `retrack=False`.
- Positive: after warm-up, at least 95% of parent messages contain all N child IDs.
- Negative: an empty child frame brings the parent count to zero.
- The real stress case lives in `make -C tracker test-load`.

**H-14 Mixed hierarchy over the wire** (`NEX-T-TBD-H14`, level F)

- Profiles: one legacy stack and one Tracker stack, in both orders; remote link.
- Positive: objects propagate with the correct transform; `retrack=False` keeps the ID;
  a child event reaches the parent; status is connected.
- Negative: after unlinking, propagation stops. ReID fields are not asserted.

**H-15 Stale and invalid child messages** (level S only, no Zephyr ID)

- Positive: a valid child message is accepted and tracked.
- Negative: a message older than `max_lag_s`, a schema-invalid message and an unknown
  category are each dropped and counted under the existing reasons `rejected_lag`,
  `rejected_schema` and `rejected_invalid_category`.

### 7.5 Gating rule

1. **Legacy first.** A new or changed hierarchy test merges only after it is green on the
   legacy parameter three times in a row on fresh images.
2. **Then the Tracker parameter, expected to fail.** `both_stacks(..., tracker="xfail:<phase>")`
   adds `pytest.mark.xfail(strict=True)`. Strict means an unexpected pass fails the lane,
   so the feature PR must flip the test in the same change.
3. **Flip when the phase lands.** Each feature PR lists the tests it flips to
   `"required"` ([Section 6](#6-phased-delivery)).
4. **Vacuous negatives.** NEX-T21482, NEX-T29237 and NEX-T28655 are required on both
   stacks from the start, but count towards parity only when their positive partners
   (NEX-T21477 for the first two) are required on the same stack. NEX-T28655 is reported
   as "passes by construction" until the ReID follow-up.
5. **Final parity gate.** All of:
   - no `xfail` left in the hierarchy suite; remaining `skip` entries are exactly the
     deferred ReID tests of [Section 8](#8-reid-scope);
   - hierarchy suite green on both stacks, single-instance and multi-instance;
   - `make -C tracker test-unit-coverage`, `make -C tracker lint-all`,
     `make -C tracker test-service`;
   - `make -C tracker test-load`, baseline and hierarchy scenario, within the SLIs.
6. **Verification gate.** Rebuild the images of every changed service before a functional
   run (`make tracker`, `make analytics`, `make controller`). `make run_functional_tests`
   builds only the core images, which do not include `tracker` (`Makefile`,
   `CORE_IMAGE_FOLDERS`). On failure, confirm image freshness and rerun once on fresh
   images before debugging. Report the exact command and the result.

### 7.6 Optional: hierarchy scenario for the evaluation pipeline

`tools/tracker/evaluation/` already runs black-box pipelines against the Tracker
(`pipeline_configs/black_box_*/black_box_tracker_service*.yaml`). A hierarchy scenario
would:

- split a multi-camera dataset into two child scenes with overlapping coverage under a
  camera-less parent;
- report HOTA, MOTA and IDF1 at the parent against a flat baseline (all cameras in one
  scene);
- report ID stability across levels: with `retrack=False`, the share of frames where the
  parent ID equals the child ID (expected 100%); with `retrack=True`, ID switches at the
  parent compared with the flat baseline.

This is a quality signal, not part of the parity gate.

## 8. ReID scope

| ADR 15 behaviour                                             | Decision                          | Reason                                                                                                                                                                   |
| ------------------------------------------------------------ | --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Embedding withheld on hierarchy output                       | **Part of parity**                | Holds by construction: Tracker-path objects in Analytics carry no embedding (`detections_builder.py::_addReid` comment)                                                  |
| `retrack=False` keeps the child's global ID up the hierarchy | **Part of parity**                | The pass-through copies the ID; the child's Analytics has already applied the ReID identity before publishing                                                            |
| No double enrollment                                         | **Holds structurally, not gated** | The Tracker emits no `reid_sighting` for 3D detections (`tracker/src/observation_processor.cpp`), so child-derived parent tracks never reach enrollment                  |
| `will_enroll` / `enrolled` provenance on the wire            | **Belongs to `reid-service`**     | `reid/src/reid/matcher.py` states "Not ported: hierarchy will_enroll / empty-batch handoff (ADR 15)". `docs/design/reid-service.md`: orchestration moves with extraction |
| Passthrough of vetted embeddings to a retracking parent      | **Deferred**                      | Needs the ADR 15 open questions on how a retracking parent uses child identity                                                                                           |
| `minimum_bbox_area` gate on forwarded embeddings             | **Belongs to `reid-service`**     | It gates enrollment quality, which `reid-service` decides from `reid_sighting`                                                                                           |
| Cross-child identity merge and the database-scope matrix     | **Deferred**                      | Same dependency; also blocked in Helm today (D7)                                                                                                                         |

Consequence to state in the user guide: on the Tracker path, a parent with
`retrack=True` assigns its own IDs and does not converge them with the children's ReID
identities. Use `retrack=False` where identity must persist across levels.

| Test                                                                | On the Tracker stack                                                             |
| ------------------------------------------------------------------- | -------------------------------------------------------------------------------- |
| NEX-T28657 `test_retrack_false_parent_regulated_strips_reid`        | Required after Phase 3                                                           |
| NEX-T28655 `test_child_external_reid_withheld_when_crop_too_small`  | Passes by construction (nothing is ever forwarded); reported as such             |
| NEX-T28654 `test_child_external_reid_stamped_with_provenance`       | Skip: `reid-service` follow-up                                                   |
| NEX-T28656 `test_camera_claimed_provenance_cannot_bypass_bbox_gate` | Skip: `reid-service` follow-up (camera trust boundary, not hierarchy ingest)     |
| NEX-T28658 `test_retrack_true_parent_regulated_preserves_reid`      | Skip: deferred with embedding passthrough                                        |
| NEX-T28651–28653 `test_hierarchy_reid_enrollment.py`                | Skip: `reid-service` follow-up; NEX-T28651 also needs L10                        |
| NEX-T27151–27155 `test_hierarchy_reid_db_scope.py`                  | Skip: deferred; needs `reid-service` hierarchy compose files, which do not exist |

## 9. Docs and deployment

| Area                                                                                 | Update                                                                                                                                                                                            | Phase |
| ------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----- |
| `docs/adr/0020-…`                                                                    | New ADR ([Section 4.6](#46-adr-impact))                                                                                                                                                           | 0, 6  |
| `docs/design/tracker-service.md`                                                     | Remove non-goals "Scene hierarchy" and "Multi-scene fusion"; fix D1 and D2; add the `external/` subscription, the child source and pass-through to the data flow; note the metric attribute reuse | 2, 3  |
| `tracker/Agents.md`, `tracker/docs/implementation.md`                                | Source bindings in "Core Data Structures"; child sources in "Time-Chunk Processing Pipeline" and "Message Flow"; the pass-through rule and its one bypass                                         | 2, 3  |
| `tracker/schema/*.json`, `tracker/README.md`, `tracker/docs/How-to-guide.md`         | `children` in the scene schema, with a file-based example                                                                                                                                         | 2     |
| `docs/design/reid-service.md`                                                        | State the hierarchy position of [Section 8](#8-reid-scope)                                                                                                                                        | 6     |
| `docs/user-guide/how-to-guides/build-a-scene/configure-hierarchy-of-scenes.md`       | Profile-neutral commands (today `--profile controller`); restart behaviour on link edits; minimum child rate; `retrack` and ReID note; remote children through Analytics                          | 6     |
| `docs/user-guide/how-to-guides/build-a-scene/deploy-multi-controller-on-one-host.md` | Tracker-profile variant                                                                                                                                                                           | 6     |
| `.github/skills/testing/references/functional-tests.md`                              | `both_stacks`, new profiles, fix D4                                                                                                                                                               | 0     |
| `.github/skills/test-verification-gate/SKILL.md`                                     | Fix D8; add Tracker and Analytics to the image-freshness mapping                                                                                                                                  | 0     |
| ADR 15, `controller/Agents.md`                                                       | Fix D3                                                                                                                                                                                            | 6     |
| `sample_data/compose/compose.dl-streamer-example.yml`                                | Analytics gets the flag when the `tracker` profile is active                                                                                                                                      | 6     |
| `tests/compose/`                                                                     | Analytics hierarchy override; `hierarchy/compose.*-tracker.yml`; child Analytics files                                                                                                            | 0, 1  |
| `kubernetes/scenescape-chart/templates/analytics/`                                   | Flag set when `tracker.enabled`                                                                                                                                                                   | 6     |
| `kubernetes/scenescape-chart/templates/tracker/`                                     | No template change expected; confirm restart behaviour on exit code 99 (R-9)                                                                                                                      | 6     |

**Still missing before the default profile can move to `tracker`** (found during this
investigation; not a complete audit):

- ReID on the Tracker path in Kubernetes (D7) and the ADR 15 behaviours deferred above.
- ADR 16 external sources and geospatial input: no `external/` ingest with `source_id`
  in `tracker/src`; `test_z_tracking.py`, `test_external_source_*` and
  `test_geospatial_ingest_publish.py` are Controller-only.
- Normalized `bounding_box` camera input is not accepted by the Tracker (L1).
- Most functional suites are pinned to Controller profiles; only
  `test_track_annotation.py` runs on both.
- `make run_functional_tests` does not build the Tracker image.
- A database edit restarts tracking for every scene of the stack and resets IDs
  ("Dynamic re-configuration" and "Historical persistence" non-goals).

## 10. Risks and open questions

### Owner decisions

| #    | Question                                                                                                                                                    | Options                                                                           | Proposed default                                                                                                                                                                |
| ---- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| OQ-1 | Velocity of `retrack=False` objects. Legacy publishes `[0, 0, 0]` (R6); no test pins it                                                                     | (a) rotate and scale the child velocity; (b) reproduce the zero                   | (a), with a three-line legacy fix in `_promoteTrustedChildState` so H-04 asserts the same on both stacks. Without the fix, the velocity assertion is a strict `xfail` on legacy |
| OQ-2 | Timeout for trusted child sets                                                                                                                              | (a) reuse `non_measurement_time_dynamic_s`; (b) new `tracking.child_timeout_s`    | (a): no new option, and one documented minimum child rate for both modes                                                                                                        |
| OQ-3 | Host of the remote-child relay                                                                                                                              | (a) Analytics; (b) keep a legacy Controller as a bridge only; (c) new service     | (a). (b) keeps the Controller alive; (c) costs an image                                                                                                                         |
| OQ-4 | One Zephyr ID per behaviour (as NEX-T30954) or one per behaviour and stack (`SCENESCAPE_ENV_MATRIX`)                                                        | Either                                                                            | One per behaviour, following the precedent                                                                                                                                      |
| OQ-5 | Extra child fields on `retrack=False` objects in the parent (`sensors`, `first_seen`). Legacy starts from the whole child dict (`prepareObjDict`), unpinned | (a) allow-list only; (b) extend the allow-list by what H-04/H-11 find on legacy   | (a), extended only for fields a consumer is shown to need                                                                                                                       |
| OQ-6 | ADR 16 says roots must not publish on `external/`; the code does (D5)                                                                                       | (a) relax the ADR; (b) publish only for scenes with a parent                      | (a). Selective subscription makes the publish harmless and NEX-T28651 relies on it                                                                                              |
| OQ-7 | Legacy rejects child objects carrying both `translation` and `lat_long_alt` (D9)                                                                            | (a) Tracker uses `translation` and ignores the other; (b) reproduce the rejection | (a). Confirm the legacy behaviour with a child that has `output_lla` set in Phase 0                                                                                             |

### Risks

| #    | Risk                                                                                                                                                               | Mitigation                                                                                                                    |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------- |
| R-1  | Restart on `cmd/database` resets parent IDs and leaves a gap, on any database edit. In a hierarchy, a child restart also changes IDs seen by the parent            | Document. H-08 budgets for it. Narrowing which changes cause a restart is a separate improvement                              |
| R-2  | Restart storm: remote catalog writes send `cmd/database`                                                                                                           | Relay writes only on change; unit test; H-07 negative                                                                         |
| R-3  | Low child rates: below 1.25 Hz objects flicker in the parent with default settings                                                                                 | Document the minimum; H-10 asserts continuity at 5 Hz on both stacks                                                          |
| R-4  | `max_lag_s` (1.0 s) against accumulated latency over levels and remote links, and clock skew between hosts                                                         | NTP guidance exists in the user guide; multi-instance tests run with 10 s as legacy does; document tuning                     |
| R-5  | Rotation with non-uniform scale: legacy derives the rotation from the scaled matrix (`Rotation.from_matrix(pose_mat[:3, :3])`), the Tracker uses the pure rotation | H-02 covers uniform scale. Record legacy behaviour for non-uniform scale in Phase 0 and decide then; proposed: pure rotation  |
| R-6  | `uncertainty` is copied without rotating the covariance, as in legacy                                                                                              | Keep for parity; note as a shared limitation; follow-up for both stacks                                                       |
| R-7  | `retrack=False` with overlapping children yields duplicates                                                                                                        | Same as legacy; pinned by H-03 negative; documented                                                                           |
| R-8  | The flag set while a Controller shares the broker doubles `external/` and events                                                                                   | Flag default off; set only by Tracker deployment paths; startup log line states the mode                                      |
| R-9  | Kubernetes restart back-off after repeated exits with code 99 (not verified)                                                                                       | Check in PR 6.1; record the outcome in the chart notes                                                                        |
| R-10 | `GET scenes/child` returns broker credentials to the Tracker                                                                                                       | Read only the needed fields; never log the body; unit test on log output. A filtered endpoint is a possible Manager follow-up |
| R-11 | A child publisher ID equal to a camera ID in the same scene would share a buffer slot                                                                              | The registry rejects the binding with a warning; unit test                                                                    |
| R-12 | Analytics gains a second broker connection and REST writes (relay)                                                                                                 | Code is moved, not rewritten; behind the flag; confirm in PR 5.2 that Analytics' REST credentials allow `updateChildScene`    |
| R-13 | Up to one extra chunk period of latency per level compared with legacy                                                                                             | Stated in the design doc; within the event timeliness bound of NEX-T21481 (5 s)                                               |
| R-14 | Child messages add parse and validation work on the MQTT thread                                                                                                    | Same cost class as camera messages; covered by the hierarchy load scenario                                                    |

## References

- ADRs: [13](../../docs/adr/0013-controller-breakdown-microservices.md),
  [15](../../docs/adr/0015-hierarchy-reid-provenance.md),
  [16](../../docs/adr/0016-unified-external-source-ingestion.md)
- Design: [`docs/design/tracker-service.md`](../../docs/design/tracker-service.md),
  [`docs/design/reid-service.md`](../../docs/design/reid-service.md),
  [`tracker/docs/implementation.md`](../../tracker/docs/implementation.md)
- Service guides: [`tracker/Agents.md`](../../tracker/Agents.md),
  [`controller/Agents.md`](../../controller/Agents.md)
- Related plan:
  [`tracker-analytics-parity-visibility-and-transport.md`](tracker-analytics-parity-visibility-and-transport.md)
- Skills: [`.github/skills/testing/SKILL.md`](../skills/testing/SKILL.md),
  [`.github/skills/test-verification-gate/SKILL.md`](../skills/test-verification-gate/SKILL.md)
