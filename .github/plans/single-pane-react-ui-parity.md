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
| Pipelines page + REST | `PipelinesApp`, `/pipelines/`, camera sheet pipeline select |
| Scene import options | Reuse existing, restore IDs, remote credentials |
| Admin list SPA | Cameras / sensors / assets / models (+ single-pane search) |
| List-page calibrate fx/fy + pose lock | `CameraCalibratePanel` / `CameraSheet` |
| MQTT broker details | Telemetry panel |

## Clean cutovers (done)

Status: **done** on this branch (post-merge follow-up).

| # | Capability | Change |
| --- | --- | --- |
| C1 | Scene export | `bindSceneExport(scene.id)` from `SceneDetailPage` |
| C2 | Scene QR / pairing | `#scene-qr` + `SceneQrModal` on options bar |
| C3 | Pipelines nav in workspace | Open menu → Pipelines (superuser) |
| C4 | Snap / sscape ownership | Scene detail always `ssUseReactMap` / owns MQTT; never loads Snap |
| C5 | Post-create map setup | Restored `SceneMapSetupHelper` for no-map / `?setup=reconstruct` |
| C6 | Map API keys | `ui-bootstrap` → `ensureGeospatialApiKeyScripts`; `sceneDetail` URL fix |

## Opens (need decision)

Status: `open` until product/design chooses an option. Update this table when
decided; move work into a follow-up checklist below.

### 1. ROI / tripwire editing (2D → 3D)

react-ui: vertex insert/delete, edge insert, merge, region delete, Select Area,
side-panel editors, ROI groups + OSM badge.

Single-pane today: create tools + transform gizmo + Properties fields; **no
vertex reshape** (Properties still claims corner drag).

| Option | Meaning |
| --- | --- |
| **A** | Port 2D-style vertex editing onto the 3D floor (handles in ortho) |
| **B** | Keep create + transform only; drop reshape / Select Area for now |
| **C** | Hybrid: Properties get `roi_type`, OSM badge, occupancy range; reshape deferred |

**Decision:** _open_

### 2. Automatic / OSM ROI (“Suggest ROIs”)

Backend + `lib/osmRoi.ts` / `areaSelect.ts` exist but are orphaned (UI gone with
React map).

| Option | Meaning |
| --- | --- |
| **A** | “Suggest ROIs” in Outliner / Region toolbar; previews as unsaved regions via `geometryModel` |
| **B** | Defer until geospatial 3D story is designed |
| **C** | A without Select Area scoping |

**Decision:** _open_

### 3. Live marks: association windows + detection-source styling

Logic in orphaned `liveMarks` / `MarksLayer`. 3D marks lack gates and
lidar/camera source coloring.

| Option | Meaning |
| --- | --- |
| **Yes** | Port gate outlines + source styling into 3D mark overlays |
| **No** | Drop for single-pane |
| **Later** | Defer |

**Decision:** _open_

### 4. PTZ in the in-viewport Calibrate wizard

PTZ pose follow, away-from-home save guard, registration retry remain legacy
(`sscape.js` / list calibrate). Wizard has none.

| Option | Meaning |
| --- | --- |
| **A** | Port PTZ into `CalibrateWizard` |
| **B** | PTZ cameras keep list-page `CameraCalibratePanel` only |
| **C** | Wizard shows a clear handoff to list calibrate for PTZ |

**Decision:** _open_

### 5. Calibrate wizard parity (non-PTZ)

List panel has independent fx/fy locks + pose lock/provenance. Wizard hardcodes
fx/fy unlocked and never sends `pose_locked`.

| Option | Meaning |
| --- | --- |
| **Yes** | Bring wizard up to list-panel parity |
| **No** | Leave as-is |
| **Later** | Defer |

**Decision:** _open_

### 6. Point-cloud / all-sensors opacity

react-ui 3D panel had all-sensors opacity and point-cloud size/opacity.
Single-pane has camera project opacity only; no viewport point-cloud layer.

| Option | Meaning |
| --- | --- |
| **A** | All-sensors opacity only (Outliner) |
| **B** | Full point-cloud layer + controls |
| **C** | Defer |

**Decision:** _open_

### 7. ROI occupancy live coloring

`roiOccupancy.ts` still runs but targets dead SVG nodes.

| Option | Meaning |
| --- | --- |
| **Yes** | Tint 3D region meshes from MQTT occupancy |
| **No** | Remove / no-op the dead path |
| **Later** | Defer |

**Decision:** _open_

## Suggested reply format

Record decisions in this file, e.g.:

`1C, 2A, 3 Later, 4B, 5 Yes, 6A, 7 Later`

## Orphan / cleanup backlog (non-blocking)

After decisions land, delete or rewire unused react-ui leftovers:

- `scene/map/{ChildOverlaysLayer,MarksLayer,SensorLayer,ReactSceneMap}.tsx`
- `scene/map/{roiEdit,areaSelect,polygonGeometry}.ts` (keep if option 1A)
- `scene/editors/RoiGroupBox.tsx` (keep if option 1C / 2A)
- `scene/mapChrome.ts`, dead SVG paths in `roiOccupancy.ts`

## Progress log

| Date | Note |
| --- | --- |
| 2026-12-07 | Inventory after merge; clean cutovers C1–C6; opens 1–7 documented |
