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
| Child-links REST API (`53e91714c`) | Partly ported | Batch attach and placed child only, on base's ADR 17 model. See Port status |
| `ChildScene.placement` field and `0015_childscene_placement` migration | Dropped | `transform_source` on base is the provenance model |
| `hierarchy.py`, `placement.py`, `child_link_views.py` | Partly ported | Re-added as `child_link_batch.py` and `child_link_views.py`. Rest dropped |
| `serializers.py` (ChildLink serializers, `ensure_no_cycle` use) | Base version | Duplicate code path |
| `models.py` (`send_update_command` kwarg, `placement`) | Base version | Not needed without the placement field |
| `urls.py` (child-links routes) | Base version | Routes served by removed views |
| Old UI files (`sscape.js`, `sceneDetail.html`, `style.css`, `child-links.js`, `views.py` changes) | Dropped | Old UI; base is single-pane React |
| Bulk staging indicator (`cda10189c`) | Deferred | Old UI only; no React equivalent yet |
| Visual config commit (`749873bb0`) | Dropped | Old UI; base covers visual placement via ADR 18 |
| `test_hierarchy.py`, `test_placement.py`, `test_child_link_views.py` | Dropped | Test removed code. Replaced by `test_child_link_batch.py` |
| `test_pipelines.py` | Base version | Leaf stays `0021_tripwire_type` |
| `api.yaml`, `configure-hierarchy-of-scenes.md` | Base version, then updated | New endpoints and batch attach step added |

Recovery: all branch-only code is in `0dcb46c1b`. Use `git show 0dcb46c1b:<path>`
to restore a file for porting.

## Priority tree

1. **Base merge** (this merge commit). Tree equals base; branch-only feature code
   is recoverable from `0dcb46c1b`.
2. **Port the branch's scene-hierarchy features onto the React UI, using the base
   ADR 17/18 model.** Status in the Port status table below.
3. **Old UI items**: dropped, not ported as-is. Bulk staging indicator is deferred.

## Verification status

- Merge result: `git diff origin/ITEP-97460_support_alternative_spatial_analytics_types -- .`
  is empty, so the tree equals base.
- No unmerged paths remain.
- Merge tree equals base before the port. Base's own checks applied at merge time.

## Port status

| Item | Status | Notes |
| --- | --- | --- |
| Batch attach of georeferenced children (backend) | Done | `POST /api/v1/scene/<uid>/child-links/`. All-or-nothing. Per-item `{child, error}` |
| List children of a scene (backend) | Done | `GET /api/v1/scene/<uid>/child-links/` |
| Batch attach (React UI) | Done | Outliner "Attach georeferenced scenes" opens `ChildAttachSheet`. Page reloads on save |
| Placed child from rectangle (backend) | Done | `POST /api/v1/scene/<uid>/child-links/placed/`. Rectangle in parent image pixels, origin top-left |
| Placed child from rectangle (React UI) | Deferred | Needs rectangle draw on the map |
| `residual_m` | Partial | Returned in the 201 response. Not persisted |
| `ChildScene.placement` provenance field | Dropped | `transform_source` covers provenance |
| Stale-link detection | Deferred | |
| Bulk staging indicator | Deferred | Old UI only |
| Hierarchy cycle message parity | Deferred | Not compared against base's `check_circular_dependency` |
| Child-footprint overlay parity | Deferred | Not compared against base's `ChildOverlaysLayer` |
| Docs: `api.yaml`, how-to | Done | |

## Known gaps

- Orphan PNG: the placed-child crop is saved before the atomic block. A failed
  pose can leave an orphan file. Deferred.
- Pre-existing complexity failure: `CamSerializer::create_update` in
  `serializers.py` (complexity 14 > 12). Not touched. Baseline may only shrink.

## Port verification

- Backend: `tests/sscape_tests/manager/test_child_link_batch.py`, 10 passed.
- `checkIndent` PASS. flake8 exit 0 and pylint 10.00/10 on the new Python files.
- Frontend: `npm run typecheck` clean. eslint clean on touched files.
  `npx vitest run`: 62 files, 557 tests passed.
- Not run: functional tests (need `make rebuild-manager`).

## Status log

- Merge of base done and pushed (`4779fee8a`).
- Backend batch attach and placed-child endpoints added.
- React batch attach sheet added.
- `api.yaml` and how-to docs updated.
- Commits: see git log on this branch.
