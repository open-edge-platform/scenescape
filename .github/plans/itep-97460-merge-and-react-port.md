<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# ITEP-97460 merge and scene-hierarchy port plan

Tracked under `.github/plans/`. Records what the branch carried before the
merge of `origin/ITEP-97460_support_alternative_spatial_analytics_types`
(base), what the base brings, and what remains to be ported to the single-pane
React UI.

## Ground facts

- Merge base: `7792e8417`.
- Pre-merge branch tip (HEAD): `0dcb46c1b` (`emwook/geospatial-scene-hierarchy`).
- Base tip: `8b9c136f7` (`origin/ITEP-97460_support_alternative_spatial_analytics_types`).
- Branch-only commits since merge base: `53e91714c` (child-links API), `cda10189c`
  (bulk staging indicator), `df2332f8a` (merge of glb alignment, already in base),
  `749873bb0` (visual config for parent/child scenes), `0dcb46c1b` (merge).
- Untracked partial copy of `manager/backend/` moved to
  `/home/elukasiuk/scenescape-manager-backend-untracked-backup-20261221-110016`
  before the merge.
- Layout: the branch used the pre-rename `manager/src/` tree (old Django UI with
  `sscape.js`, `sceneDetail.html`, `style.css`). Base uses `manager/backend/` and
  the React single-pane UI in `manager/frontend/`.

## Pre-merge state (branch, old UI stack)

Scene hierarchy was built on the old UI. The branch had:

| Area | Files | Commit |
| --- | --- | --- |
| Child-links REST API | `child_link_views.py`, `hierarchy.py`, `placement.py`, `serializers.py` (ChildLink serializers) | `53e91714c` |
| Placement provenance | `ChildScene.placement` JSONField, `0015_childscene_placement` migration | `53e91714c` |
| Old UI widget | `static/js/child-links.js`, `sceneDetail.html` children tab, `sscape.js`, `style.css` | `cda10189c`, `749873bb0` |
| Bulk staging indicator | `sceneDetail.html`, `views.py` context | `cda10189c` |
| Visual config | `hierarchy.py`, `placement.py`, `style.css` | `749873bb0` |
| Tests | `test_hierarchy.py`, `test_placement.py`, `test_child_link_views.py` (includes `sceneDetail` tests) | `53e91714c`, `cda10189c`, `749873bb0` |
| Docs | `api.yaml` (+191), `configure-hierarchy-of-scenes.md` | `53e91714c`, `cda10189c`, `749873bb0` |

## Base state (what the merge brings)

Base already implements the same scene-hierarchy feature on the React UI:

| Capability | Base location | Notes |
| --- | --- | --- |
| Geospatial child-scene linking (ADR 17) | `docs/adr/0017-geospatial-child-scene-linking.md`, `manager/backend/manager/geospatial_child_link.py` | Pose derived from map corners; `ChildScene.transform_source` = `geospatial` |
| 3D visual child placement (ADR 18) | `docs/adr/0018-3d-child-scene-placement.md`, `manager/frontend/src/placement/ChildPlacementWorkspace.tsx`, `placement/loadSceneObject.ts` | `transform_source` = `visual` |
| Child transform preview API | `api/v1/childscene/preview-geospatial-transform/` | Used by the React child sheet |
| Child UI | `manager/frontend/src/sheets/ChildSheet.tsx`, `panels/Outliner.tsx`, `panels/Properties.tsx` | Single-pane |
| Child overlays on map | `manager/frontend/src/scene/map/ChildOverlaysLayer.tsx`, `childOverlays.ts`, `viewport/childPose.ts` | Single-pane |
| Child status over MQTT | `manager/frontend/src/mqtt/childStatusStore.ts`, `useChildStatusMqtt.ts` | Single-pane |
| OSM tripwire / auto-ROI | commits `5ad19a299`, `563bb20d0`, `7637616b6`, `59ddd0c27`, `8b9c136f7` | Already on base |

## Merge decisions

Rule applied: where the two sides implement the same thing, keep base.

| Item (branch) | Decision | Reason |
| --- | --- | --- |
| Child-links REST API (`53e91714c`) | Dropped | Duplicates ADR 17 on base; two writers for the same pose fields |
| `ChildScene.placement` field and `0015_childscene_placement` migration | Dropped | `transform_source` on base is the provenance model |
| `hierarchy.py`, `placement.py`, `child_link_views.py` | Dropped | Duplicate of base's geospatial and placement logic |
| `serializers.py` (ChildLink serializers, `ensure_no_cycle` use) | Base version | Duplicate code path |
| `models.py` (`send_update_command` kwarg, `placement`) | Base version | Not needed without the placement field |
| `urls.py` (child-links routes) | Base version | Routes served by removed views |
| Old UI files (`sscape.js`, `sceneDetail.html`, `style.css`, `child-links.js`, `views.py` changes) | Dropped | Old UI; base is single-pane React |
| Bulk staging indicator (`cda10189c`) | Dropped, candidate port | Old UI only |
| Visual config commit (`749873bb0`) | Dropped | Old UI; base covers visual placement via ADR 18 |
| `test_hierarchy.py`, `test_placement.py`, `test_child_link_views.py` | Dropped | Test removed code |
| `test_pipelines.py` | Base version | Leaf stays `0021_tripwire_type` |
| `api.yaml`, `configure-hierarchy-of-scenes.md` | Base version | Docs describe removed API |

Recovery: all branch-only code is in `0dcb46c1b`. Use `git show 0dcb46c1b:<path>`
to restore a file for porting.

## Priority tree

1. **Base merge** (this merge commit). Tree equals base; branch-only feature code
   is recoverable from `0dcb46c1b`.
2. **Port the branch's scene-hierarchy features onto the React UI, using the base
   ADR 17/18 model.** Candidates, to verify against base before porting:
   - Batch attach of children with all-or-nothing errors and per-item results
     (from `hierarchy.attach_children`). Base has no batch endpoint.
   - Placed child creation from a rectangle in the parent frame, with
     `residual_m` provenance (from `hierarchy.create_placed_child`, `placement.fit_planar_placement`).
   - Bulk staging indicator (`cda10189c`), as a React Outliner/Scene-status element.
   - Hierarchy cycle message parity (`hierarchy.ensure_no_cycle`) against base's
     `check_circular_dependency`.
   - Child-footprint overlay parity against `ChildOverlaysLayer`.
3. **Old UI items still to port**: none outstanding from the branch beyond item 2.
   Old-UI code on the branch is dropped, not ported as-is.

## Verification status

- Merge result: `git diff origin/ITEP-97460_support_alternative_spatial_analytics_types -- .`
  is empty, so the tree equals base.
- No unmerged paths remain.
- Backend tests and the frontend typecheck were not run on this merge. The
  merged tree equals base, so base's own checks apply.
