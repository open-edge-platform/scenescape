# Merge `main` into `feature/react-ui` — working plan

Tracked under `.github/plans/`. Historical merge plan; keep the matrix and
progress log accurate as follow-up ports land.

## Goal

Bring `main` (tip at merge time `d33d5795f`) into `feature/react-ui` so that:

1. Every UI and DB change that landed on `main` after the fork point `e74d919b7`
   is **functionally present** in the React-UI regime (paths, migrations, React
   sheets/admin lists, REST contract).
2. Nothing the React UI branch introduced is degraded (hard DOM/`window`
   contracts in `.github/skills/manager-ui/SKILL.md`, swappable host,
   `manager/backend` layout).
3. Nothing the new `main` features provide is lost.

## Ground facts

- Fork point: `e74d919b7` (`2026.2.0-rc2` + 55 commits).
- react-ui moved `manager/src/` → `manager/backend/` (directory renames).
- Mechanical merge: `91c4285a4` on `merge/main-into-react-ui` (parents
  `1d7b00e2f`, `d33d5795f`); later adopted onto `feature/react-ui`.
- Migrations: shared `0001–0004` → main `0005–0013` → react-ui renumbered
  `0014–0016`.
- Host model (ADR 19): React islands + `GET /api/v1/ui-bootstrap/?page=…`;
  Django `spa_shell.html` (and static `shell.html` + `spa.js`) for scenes
  home, scene detail, and browse lists. Not a Django-UI ↔ React-UI feature
  flag.

## Strategy (completed)

1. Merge with `merge.directoryRenames=true`; resolve backend before React ports.
2. Legacy surfaces that stay Django/JS: calibrate iframe, 3D viewport, Snap
   child overlays where React map does not own them.
3. React-owned surfaces: port into `manager/frontend/src/` + REST.

## Feature translation matrix

Status: `todo` / `wip` / `done` / `n/a` / `partial`.

| # | Main feature | Status | Notes |
| --- | --- | --- | --- |
| 1 | DLSPS/ViPPET pipelines | **done** | React `/pipelines/` + REST CRUD/sync; HTML pipeline CRUD and form field templates removed; browse page uses shared `spa_shell.html` |
| 2 | PTZ | **done** / n/a UI | Backend + calibrate iframe; React passthrough |
| 3 | Pose lock / provenance | **done** | Calibrate panel + CameraSheet create |
| 4 | Per-method scene maps | **done** | API + SceneManagePanel / bootstrap |
| 5 | Map origin + GLB thumbnails | **done** | coords / map layers |
| 6 | Scene name validator | **done** | |
| 7 | OSM ROI + Select Area | **done** | Single-pane: Generate > Suggest ROIs from OSM; Select area (lon/lat on geospatial scenes, meters otherwise) selects regions/tripwires for bulk delete or OSM suggest; point drag / add / remove / merge in the 3D viewport |
| 8 | ROI grouping | **done** | Outliner groups regions by `roi_type`; group color matches the region outlines in 3D |
| 9 | Scene archive / QR / import | **done** | Export auth fixed; nested export context; import error flattening |
| 10 | Point cloud (3D) | **n/a** | Stays legacy 3D |
| 11 | Platform frustums / marks | **partial** | 2D association/source marks; frustums stay 3D |
| 12 | Live-view MQTT / uncertainty | **done** | backend + React live marks stroke/labels |
| 13 | Positioning/ReID topics | **done** | |
| 14 | Default Asset3D | **done** | |
| 15 | Messages / toasts | **done** | |
| 16 | Calibrate / remote child / MQTT | **partial** | Legacy calibrate iframe still embedded; remote MQTT password omit-on-update fixed; PointCorrespondencePane dead React stub removed |
| 17 | Test isolation | **done** | |
| 18 | Docs / api.yaml | **done** | geometry + pipelines authz documented |

## Phases

| Phase | Status |
| --- | --- |
| P0 plan / branch | **done** |
| P1 mechanical merge | **done** (`91c4285a4`) |
| P2 migrations 0014–0016 | **done** |
| P3 legacy JS/templates merge | **done** |
| P4 React ports | **done** (calibrate iframe debt only) |
| P5 tests | **mostly done** — host unit suites green for touched areas; Selenium / source_maps host GLib / full container migrate not re-verified in every session |
| P6 docs / stale `manager/src` | **done** for tracked build paths; Agents.md updated |
| P7 adopt onto `feature/react-ui` | **done** |

## Remaining debt (post-merge cleanup)

Not blockers for the main→react-ui functional port; track separately:

1. **Calibrate iframe** — `CameraCalibratePanel` still embeds
   `/cam/calibrate/<pk>?embed=1` for live preview / 3D / correspondence.

Closed in follow-up:

3. **ROI edit UX** — double-click toggles vertex handles for one ROI
   (Snap `editPolygon` parity).
4. **Legacy camera IDs when MLOps off** — `cameraIdError` / hints follow
   `pipelineState.enabled` (same gate as CamSerializer).
5. **Scenes home / scene detail Django mounts** — `/` and `/<uuid>/` use
   shared `spa_shell.html` + `spa.js` (thin `index.html` /
   `sceneDetail.html` removed).
6. **Snap dual-canvas bridge** — child overlays on React `#svgout`;
   Snap/`sscape` assets only loaded for non-React (Snap-map) scene detail.
7. **Scene-detail MQTT adapter** — React map uses TypeScript
   `attachSceneMqttHandlers` + map chrome/export; `sscape.js` skipped when
   `ssUseReactMap`.

## Recent cleanup on `feature/react-ui` (append)

- Review fixes: export auth, delete `sensor_id`, calibrate pipeline fields,
  secret redaction, logout token revoke, runtime False sync, pipeline REST
  superuser reads, Agents.md paths.
- Incomplete-port fixes: serializer request context, mesh zeros, remote
  password, geospatial keys/body class, atomic `SceneGeometryBatch`, import
  errors, first-child MQTT, detection marks, K8s/DLSPS UI, etc. (`ebdddf367`).
- Dead code removal: unused pipeline field templates/templatetag, unused
  frontend FormCard/StatusChip/PointCorrespondencePane (`19bb2b7a2`).
- Dropped form `saveROI` and HTML pipeline CRUD; tests on REST (`08498bbb7`).
- Browse lists → `sscape/spa_shell.html` + `spa.js` pipelines mount
  (`37ca94f16`).
- ROI dblclick edit mode; MLOps-gated camera ID validation; scenes home +
  scene detail on `spa_shell.html`.
- Snap bridge cutover: React `ChildOverlaysLayer`, no `#svgout-snap` under
  React map; scene-only Snap/sscape script load.
- React-map MQTT/chrome/export in TypeScript; skip `sscape.js` when
  `ssUseReactMap`.

## Decision log (historical)

- models.py: kept react-ui `services/scene_map.py`; ported main map_origin /
  mesh_scale / `_explicit_mesh_transform`.
- SceneSerializer map upload: main’s `_save_map_upload` flow.
- Pipelines gated by `ENABLE_MLOPS_FLOW`; React bootstrap carries flag/hint.
- Swappable host ≠ zero Django HTML; calibrate iframe / 3D remain
  intentional legacy. Manager page mounts are the shared SPA shell.
  React map owns MQTT + child overlays without Snap/sscape; sscape.js
  remains for Snap-map / calibrate hosts.

## Progress log (newest last)

- P0–P7: merge adopted; matrix rows closed or marked n/a/partial as above.
- Gap closure table (Pipelines admin, OSM Select Area, QR, focal locks, ROI
  grouping) completed on `feature/react-ui`.
- Post-review hardening and dual-path cleanup through `37ca94f16`.
- Plan moved from repo-root `plan.md` (local-exclude only) to
  `.github/plans/plan-react-ui-main-merge.md` for tracking.
- Closed ROI dblclick edit UX, MLOps-gated camera ID client validation, and
  scenes home / scene detail SPA shell cutover (thin templates removed).
- Closed Snap dual-canvas / child-overlay bridge; Snap stack loads only on
  scene-detail SPA routes without a React map bitmap.
- Closed React-map MQTT adapter debt (TS handlers; no sscape on React map).
- Confirmed auto-ROI tools and region group/occupancy coloring done (matrix rows 7-8).
