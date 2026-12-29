<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Single-pane × react-ui UI parity

Tracked under `.github/plans/`. Working plan after merging
`origin/feature/single-pane-ui` onto upstream `feature/react-ui`
(`feature/single-pane-ui-on-react-ui`).

## Goal

Restore react-ui Manager UI capabilities that landed after the single-pane
fork without breaking the single-pane 3D design ethos (one viewport, Outliner
+ Properties, tools on the floor — not a 2D React-map side panel).

## Ground facts

- Fork / merge-base with pre-single-pane history: `23d58e20`.
- Upstream tip used for the merge base: `1fd4c600` (`feature/react-ui`).
- Merge commit: `a8bbad02` (parents: react-ui + `origin/feature/single-pane-ui`).
- Conflict policy at merge time: keep react-ui SPA/bootstrap platform; take
  single-pane scene/viewport surface; delete legacy 3D JS and 2D React map
  shell (`ReactSceneMap`, side panel, ROI editor cards).
- Many react-ui map helpers remain on disk under
  `manager/frontend/src/scene/map/` but are **orphaned** (no importer).

Related: [single-pane design](../../docs/design/single-pane-ui.md),
[react-ui ↔ main merge plan](./plan-react-ui-main-merge.md),
[perceptual sensors](./perceptual-sensor-unification.md).

## Already OK (no port)

| Capability | Notes |
| --- | --- |
| Pipelines REST + camera sheet select | Library CRUD via API; Open → Pipelines modal in workspace |
| Scene import options | Reuse existing, restore IDs, remote credentials |
| Cameras / Sensors / Library in workspace | Open modals / Library drawer (not destination pages) |
| List-page calibrate fx/fy + pose lock | Still on `CameraCalibratePanel` / sheets until **#8** / wizard owns all paths |
| MQTT broker details | Telemetry panel |

Standalone browse URLs (`/cam/list/`, `/cameras/`, `/sensors/`,
`/pipelines/`, `/asset/list/`, …) are **not** the product surface anymore;
keep only until UI tests / deep links move off them (**#9**).

## Clean cutovers (done)

Status: **done** on this branch (post-merge follow-up).

| # | Capability | Change |
| --- | --- | --- |
| C1 | Scene export | `bindSceneExport(scene.id)` from `SceneDetailPage` |
| C2 | Scene QR / pairing | `#scene-qr` + `SceneQrModal` on options bar |
| C3 | Pipelines in workspace | Open menu → Pipelines modal (superuser); same ethos as Cameras/Sensors |
| C4 | Snap / sscape ownership | Scene detail always `ssUseReactMap` / owns MQTT; never loads Snap |
| C5 | Post-create map setup | Restored `SceneMapSetupHelper` for no-map / `?setup=reconstruct` |
| C6 | Map API keys | `ui-bootstrap` → `ensureGeospatialApiKeyScripts`; `sceneDetail` URL fix |

## Decisions

Recorded: `1C, 2B, 3 Later, 4 Yes, 5 Yes, 6B, 7 Now, 8 Later, 9 Later`.

| # | Topic | Decision | Status |
| --- | --- | --- | --- |
| 1 | ROI / tripwire editing | **C** — Properties get `roi_type`, OSM badge, occupancy range; point editing in the viewport | done |
| 2 | Automatic / OSM ROI | **B** — Generate > Suggest ROIs from OSM and Select area in the viewport; wider geospatial 3D design still open | partial |
| 3 | Live marks association / source styling | **Later** | deferred |
| 4 | PTZ in Calibrate wizard | **Yes** — live pose follow, away guard, registration retry | done |
| 5 | Calibrate wizard fx/fy + pose lock parity | **Yes** | done |
| 6 | Point-cloud / all-sensors opacity | **B** — Full point-cloud layer + controls | done |
| 7 | ROI occupancy live coloring | **Now** — fills tint by live count; outlines use the group color | done |
| 8 | Properties modes (incl. scene manage) | **Later** — fold create/edit/`SceneManagePanel` into Properties | deferred |
| 9 | Dead legacy cleanup | **Later** — only after capabilities fully transition (see below) | deferred |

### 1. ROI / tripwire editing — **C**

Add to Properties (no 3D vertex reshape yet):

- `roi_type` field
- OSM badge when `osm_derived`
- Occupancy color-range editor (reuse patterns from `SensorCalibratePanel`)
- Keep create + transform gizmo
- Point editing on the selected region in the Live tool (`useRegionVertexEdit`):
  drag a point, double-click an edge to add one, Shift+click a point to remove
  it, Ctrl+click two points on each of two regions to merge them. Picks stay
  marked across region selection and drop when no region is selected

### 2. Automatic / OSM ROI — **B** (partial)

In single-pane: Generate > Suggest ROIs from OSM (whole map) and Select area (`Q`). Select area is a lon/lat box on geospatial scenes (sent to the API as `bbox`, max 0.05 degrees per side) and a scene-meters box otherwise; either selects the regions and tripwires inside for bulk delete, and the box clears after Suggest or Delete. OSM suggest still needs a geospatial scene. `osmRoi.ts` is in use; `areaSelect.ts` (old meters helper) stays orphaned. Open: the wider geospatial 3D design.

### 3. Live marks association / source — **Later**

Defer gate outlines and lidar/camera source coloring on 3D marks.

### 4. PTZ in Calibrate wizard — **done**

Landed in `manager/frontend/src/` (port of the legacy `ptzpose.js`; the live pose
is display-only and never persisted):

- Bootstrap `cameras[].ptzCalibrationVersion`; `usePTZPose` (in
  `viewport/ptzStore.ts`) subscribes `scenescape/positioning/pose/{sensorId}` for
  PTZ cameras; pure rules in `lib/ptzPose.ts`
- Viewport: the frustum follows the live pan and tilt; Project frame and Project
  all show a frame only when it matches the live pose; a gizmo drag of a camera at
  its live pose is reverted
- Properties: **PTZ** read-only field (At home, Away from home, Moving, Position
  unknown, No live pose); Save is blocked away from home; Save keeps the
  calibration points when the pose is unchanged
- Calibrate: the feed card maps the stored points into the live frame (read-only,
  hidden while moving); the projection preview applies the live offset; Auto
  Calibrate and Save are blocked away from home; a retryable registration error
  enables Auto Calibrate with "Click to retry registration"
- Save all reports a blocked PTZ camera and saves the rest

User guide: [Onboard PTZ Cameras](../../docs/user-guide/how-to-guides/calibrate-cameras/onboard-ptz-cameras.md#8-check-the-live-pose-in-the-ui).

### 5. Calibrate wizard parity — **Yes**

Bring in-viewport `CalibrateWizard` up to list-panel parity:

- Independent fx/fy lock toggles; pass into `refineIntrinsics` / solve
- Pose locked checkbox + provenance (origin) read-only display
- Send `pose_locked` on save via `entityPersist`

### 6. Point-cloud layer + controls — **B**

- Viewport point-cloud layer for point-cloud sensors
- Opacity and point-size controls (plus all-sensors opacity as needed)

Landed in `manager/frontend/src/viewport/pointCloud/`:

- Lidar-like cameras (`isPointCloudSensor`: name / sensor id match
  `lidar|radar|velodyne|livox|point.?cloud`) carry `CameraEntity.pointCloud`
- `usePointCloudLayer` requests `getpointcloud`, subscribes
  `scenescape/pointcloud/camera/{sensorId}`, and draws one `THREE.Points`
  per camera under `world.pointCloudRoot` (OpenCV → rig-local at ingest)
- Outliner: cloud toggle replaces Project for point-cloud cameras; Project
  all splits posed cameras into projectors vs. clouds and its Overlay
  opacity overrides cloud opacity
- Properties: Point cloud / Pause switches, opacity + point-size sliders
- Options bar: **Clouds** overlay checkbox (global show / hide)
- Legacy `static/js/pointcloud*.{js,mjs}` kept until the legacy 3D page is
  removed

### 7. ROI occupancy coloring — **done**

With the **ROI colors** overlay on (same `visualize_rois` key as the legacy
switch), region fills tint green / yellow / red from the live count in scene
MQTT region events (`ss-roi-occupancy` → `regionCounts`) using the region's
occupancy bands. Outlines and the Outliner swatch / row icon use the region's
type-group color (`regionGroupColor`), so a line on the map ties to its group.

### 8. Properties modes (incl. scene manage) — **Later**

Design target: scene content mutations live in **Properties**, not separate
full-page forms or long-lived `?ss=` sheets / panels. **Scene manage is in
this item**, not a separate track: options-bar pencil (`#scene-edit` →
`?ss=scene-manage` / `SceneManagePanel`) becomes Properties with nothing
selected (scene-level fields). Same pass folds:

- `CameraSheet` / `SensorSheet` / `ChildSheet` create/edit into selection modes
- `SceneManagePanel` into empty-selection / scene Properties mode

Calibrate from Open Cameras/Sensors already enters the in-viewport wizard
(OK); floating list should dismiss when those `?ss=` actions fire.

Do **not** treat K8s Models Open-menu page nav as parity debt in this plan.

### 9. Dead legacy cleanup — **Later**

Do **not** delete broad legacy surfaces while any capability still depends on
them. After Open-menu / Properties (**#8**, including scene manage) /
calibrate transitions are done (and deferred items **#2–#3** resolved or
explicitly retired), purge dead code in one pass. Seed inventory (expand then):

- **Standalone browse URLs** — `/cam/list/`, `/cameras/`, `/sensors/`,
  `/pipelines/`, `/asset/list/` (and spa-shell mounts for them). Workspace
  Open already uses modals/drawers; pages remain mainly for Selenium /
  bookmarks. Retire routes + `spa-main` list mounts once tests open the
  workspace dialogs instead. (K8s `/models/` can follow the same pass if
  still unused from Open.)
- Orphaned react-ui map leftovers under `scene/map/` (see backlog below)
- Legacy calibrate iframe / `cam_calibrate` Three path (the wizard now owns PTZ)
- Django browse shells / dual mounts no longer reached from the workspace
- `static/js` 3D/calibrate helpers superseded by the single-pane viewport
- Point-cloud legacy `static/js/pointcloud*.{js,mjs}` once legacy 3D is gone

## Follow-up checklist

- [x] **#4** PTZ live pose, away guard, and registration retry in the wizard
- [x] **#5** Wizard fx/fy locks + pose lock/provenance + persist
- [x] **#6** Point-cloud layer + opacity/size controls
- [x] **#1C** Properties: `roi_type`, OSM badge, occupancy range
- [x] **#7** Live occupancy fills + group-colored outlines
- [ ] **#8** Properties modes — create/edit sheets + scene manage → Properties
- [ ] **#9** Dead legacy cleanup — standalone browse URLs + leftover surfaces

## Orphan / cleanup backlog (feeds **#9**; non-blocking until then)

Known leftovers to include in the **#9** pass (not an exhaustive list):

- `scene/map/{ChildOverlaysLayer,MarksLayer,SensorLayer}.tsx` (and deleted
  `ReactSceneMap` already gone)
- `scene/map/areaSelect.ts` (meters helper, unused; `roiEdit` and
  `polygonGeometry` are now used by the viewport point editing)
- `scene/editors/RoiGroupBox.tsx` (**#1C** done — delete when unused)
- `lib/osmRoi.ts` (in use by Generate / Select area)
- `scene/mapChrome.ts`, dead SVG paths in `roiOccupancy.ts` (the
  `ss-roi-occupancy` event bridge there is in use)

## Progress log

| Date | Note |
| --- | --- |
| 2026-12-29 | **#4 done**: PTZ live pose in the single-pane UI (frustum, Project frame / Project all gate, Properties **PTZ** field and away-from-home save guard, calibrate feed card points, wizard away guard and registration retry, Save all blocked report); docs updated |
| 2026-12-08 | **Geospatial retarget prep**: `reloadSceneMap()` (store) refetches the scene map file (cache-busted) and `trs_matrix` without a page reload and drops the Select-area box. Not wired to any trigger yet; use it after in-page map or GLB layer changes. Still open for retargeting `geospatial-glb-alignment`: backend layout move and migration renumbering (`0019`+), React layer/alignment UI (home depends on **#8**), rotation-support plan, `GLB_MAX_LAYERS` env pass-through |
| 2026-12-08 | **#1 / #2 / #7**: viewport point editing (drag, add, remove, Ctrl+click merge across two regions); Select area works on non-geospatial scenes (meters box) and clears after Suggest or bulk delete; live occupancy fills (**ROI colors** overlay) and group-colored outlines tied to the Outliner |
| 2026-12-08 | **#2 exception**: Generate > Suggest ROIs from OSM kept in single-pane; `OSM_MAX_ROI_FEATURES=200` set explicitly in `.env` (git-ignored; takes effect after `docker compose up -d --no-deps web`) |
| 2026-12-08 | **#2 update**: Select Area (`Q`) re-added in single-pane; drag a lon/lat box, confirm with `Suggest ROIs in area`; posts `bbox` to `osm-roi-previews`; backend rejects spans over 0.05 degrees with 400. GenerateMenu disables OSM suggest while the scene map is loading or has no geo transform. Default `OSM_MAX_ROI_FEATURES` is 500; compose sample fallback aligned to 500 |
| 2026-12-08 | Standalone browse URLs no longer justified as product UX; retire under **#9** after tests leave `/cam/list/`, `/pipelines/`, etc. |
| 2026-12-08 | **#8** clarified: scene manage (options-bar pencil / `SceneManagePanel`) is part of Properties modes, not separate |
| 2026-12-08 | **#9** Dead legacy cleanup deferred until all capabilities transition; orphan backlog feeds that pass |
| 2026-12-08 | Ethos audit: Models Open-menu page **not** tracked; **#8** Properties modes deferred; Cameras-modal Calibrate already hits single-pane wizard — dismiss floating list on `?ss=` actions |
| 2026-12-08 | **C3 fix:** Pipelines Open-menu item opens `OpenPipelinesDialog` (no `/pipelines/` page nav); legacy top navbar stays off on workspace |
| 2026-12-07 | Inventory after merge; clean cutovers C1–C6; opens 1–7 documented |
| 2026-12-07 | Decisions: 1C, 2B, 3 Later, 4 Later, 5 Yes, 6B, 7 Later |
| 2026-12-07 | **#5 done**: wizard Lock fx/fy, Pose locked + origin; Properties pose lock; refine respects locks |
| 2026-12-07 | **#6 done**: viewport point-cloud layer (`getpointcloud` MQTT), Outliner cloud toggle + Project-all split, Properties pause / opacity / size, Clouds overlay |
| 2026-12-07 | **#1C done**: Properties `roi_type` (persisted), OSM badge (session only), occupancy range editor (sectors + range_max persisted); region color derived, not editable; tripwire color removed; Select area tool removed; vertex-hover cursor removed |
