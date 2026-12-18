<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# OSM tripwire suggestions in the single-pane React UI

Tracked under `.github/plans/`. Execution roadmap for an implementing agent.
Branch: `ITEP-97460_support_alternative_spatial_analytics_types`, after the
merge of `origin/geospatial-glb-alignment` (`c252a6853`).

## How to use this plan

- Work the steps in order. Each step ends in a verifiable state; run its
  **Verify** commands before starting the next, then tick the box and add a row
  to the [progress log](#progress-log).
- Do not commit. Leave changes in the working tree for review.
- Follow the repo skills: `python` (2-space indent, SPDX header on new files),
  `manager-ui`, `typescript-best-practices`, `testing`,
  `test-verification-gate`. Product name is "Scenescape".
- If a step contradicts what the code actually does, stop, record it in
  [Open questions](#open-questions-and-risks), and do not guess.
- Out of scope until the Phase 1 steps pass: Phase 2 and 3 items.

## Problem

The old Django UI let a user propose tripwires from OpenStreetMap (OSM) on a
geospatial scene: pick two or more categories (Road, Pedestrian, Bike), get
tripwires along the shared edges, review them as unsaved proposals, group and
color them by type, edit or delete them, and save. The Django templates and
`scene-update-osm-tripwire.js` were removed when the single-pane React UI
replaced them. The backend endpoints survived, but nothing in
`manager/frontend` calls them, and the tripwire `type` is lost on every React
save.

Phase A found these constraints the design must honor:

- **ROI suggestions are the template.** The React path for ROIs is
  `GenerateMenu` / `AreaSelectBar` -> `lib/osmRoi.ts` -> geometry model
  (`upsertRoiMeta`, `osm_derived`) -> `ss-roi-dirty` -> `useViewportEntities`
  re-seeds entities -> Outliner groups by `roiType`, Properties shows Type and
  an OSM badge -> `persistSceneGeometry` -> `POST /scene/{uid}/geometry` ->
  `clearOsmDerivedFlags`. Tripwires must walk the same path.
- **The batch save drops the tripwire type.** `_trip_from_dict` and
  `_save_one_tripwire` in `manager/backend/manager/views.py` ignore `type`, so a
  suggested tripwire saves with an empty type. The load path is fine:
  `Scene.tripwireJSON()` already emits `type`, but `TripwireLoadJson` and the
  geometry model discard it.
- **Batch tripwire points lose order on edit.** `_save_one_tripwire` writes
  points with `update_or_create(x, y)` and no `sequence`. Reads order by
  `(sequence, id)`, so a moved endpoint becomes a new row and the direction
  flips. `_write_points` (used for regions and by `OsmTripwires`) already fixes
  this. OSM tripwires encode direction in point order, so this matters here.
- **Preview endpoint already supports the React area box.**
  `POST /scene/{uid}/osm-tripwire-previews` accepts `{types|pairs, bbox?,
  bounds?}` through the shared `_parse_preview_area`. React Select-area sends a
  lon/lat `bbox`, the same as ROIs.
- **Two `TripwireEntity` types exist.** `scene/roiTypes.ts` (legacy load shape)
  and `viewport/types.ts` (live viewport entity). The plan changes the latter.
- **Dead scaffolding to not copy.** `ss-roi-form-add` has no listener.
  `RoiGroupBox` and the group-selection state in `scene/editors/roiGroups.ts`
  are not reachable from the live Outliner.

## Usage (caller's view)

Written first; the types below are derived from it.

User flow on a geospatial scene (API key set, map georeferenced):

1. Hover the **Generate** flyout, click **Suggest tripwires from OSM**. A dialog
   lists the categories (Road, Pedestrian, Bike). Pick at least two, click
   **Suggest**.
2. Or drag **Select area**, then click **Suggest tripwires in area** in the
   bar. The same dialog opens, scoped to the box.
3. Tripwires appear in the 3D view as unsaved. The Outliner lists them under
   type groups such as `Road -> Pedestrian`, each with a color swatch, an eye
   toggle and a count. Properties shows **Type** and an **OSM** badge.
4. **Save all** (or a tripwire's own **Save**) writes them. Reload keeps the
   type and the group.

Call sites in code:

```ts
// GenerateMenu.tsx: item opens the dialog, no toast of its own
{ id: "osm-tripwires", label: "Suggest tripwires from OSM", icon: "bi-signpost-split",
  disabledReason: reason, run: async () => { setTripwireDialogOpen(true); return null; } }

// AreaSelectBar.tsx
<OsmTripwireDialog open={open} onClose={() => setOpen(false)}
  sceneId={sceneId} authToken={authToken} bbox={bounds}
  onDone={() => clearAreaSelection()} />

// Anywhere (tests, future callers)
const result = await suggestOsmTripwires(authToken, sceneId, ["road", "pedestrian"], bbox);
// -> { ok: true, message: "Added 14 OSM tripwires (unsaved)." }
```

## Shape

Data structures first, mirroring the ROI fields so the two kinds stay
symmetrical (`roi_type` / `osm_derived` -> `tripwire_type` / `osm_derived`).

```ts
// scene/map/geometryModel.ts
export type TripwireGeometry = {
  uuid: string; title: string; points: GeometryPoint[];
  tripwire_type: string;          // "" = untyped; matches backend tripwire_type
  osm_derived?: boolean;          // unsaved OSM suggestion
};
// upsertTripMeta patch accepts tripwire_type and osm_derived.
// clearOsmDerivedFlags(uuids) now clears both maps (uuids are globally unique).

// scene/roiTypes.ts
export type TripwireLoadJson = { title?; uuid?; points?; type?: string };

// viewport/types.ts
export interface TripwireEntity extends ViewportEntityBase {
  /* existing fields */ tripwireType: string; osmDerived: boolean;
}

// lib/osmSuggest.ts   (extracted from osmRoi.ts, behavior-preserving)
export interface OsmSuggestResult { ok: boolean; message: string }
export function postOsmPreview<T>(authToken: string, path: string, body: unknown): Promise<T>; // CSRF + restJson
export function osmErrorMessage(err: unknown, fallback: string): string;                     // RestError -> string

// lib/osmTripwire.ts
export type OsmTripwireCategory = { key: string; label: string; way_types: string[] };
export type OsmTripwireCategories = {
  categories: OsmTripwireCategory[]; way_types: string[];
  limits: { min_types: number; max_types: number; max_pairs: number; max_tripwires: number };
};
type OsmTripwirePreview = { uuid: string; name: string; type: string; group: string; points: number[][] };
export function fetchOsmTripwireCategories(authToken: string): Promise<OsmTripwireCategories>;
export function suggestOsmTripwires(
  authToken: string, sceneId: string, types: string[], bbox?: GeoBounds | null, minTypes = 2,
): Promise<OsmSuggestResult>;            // validate count, fetch, add to model, map errors
export function addOsmTripwirePreviews(response: { tripwires: OsmTripwirePreview[] }): number;

// viewport/typeGroupColor.ts  (moved out of regionTypeGroups.ts; one color policy)
export const UNGROUPED_COLOR: string;
export function typeGroupColor(key: string): string;

// viewport/tripwireTypeGroups.ts
export const TRIPWIRE_TYPE_MAX_LENGTH = 150;
export function tripwireTypeOf(raw: string | null | undefined): string;          // trim only; "" = ungrouped
export function tripwireGroupColor(raw: string | null | undefined): string;
export function groupTripwiresByType(entities: Iterable<ViewportEntity>): TripwireTypeGroup[];
export function ungroupedTripwires(entities: Iterable<ViewportEntity>): TripwireEntity[];

// viewport/OsmTripwireDialog.tsx
export function OsmTripwireDialog(props: {
  open: boolean; onClose: () => void; sceneId: string; authToken: string;
  bbox?: GeoBounds | null; onDone?: () => void;
}): JSX.Element | null;                   // owns category fetch, selection, busy, toast
```

Backend (small, additive):

```python
# views.py
def _trip_from_dict(trip_dict):   # adds fields['type'] only when 'type' or 'tripwire_type' is present
def _save_one_tripwire(scene, trip, seen_names):
  # defaults['tripwire_type'] = trip.type  only if hasattr(trip, 'type')
  # points via _write_points(TripwirePoint, 'tripwire', tripwire, trip.points)
# osm_tripwire.describe_categories(): limits gains "min_types": MIN_TRIPWIRE_CATEGORIES
```

Load-bearing decisions:

- **Same path as ROIs, no new persistence route.** Suggestions land in the
  geometry model as unsaved entities and save through the existing batch
  endpoint, so edit, delete, and Save all work with no new code
  (per outcome-oriented-execution: converge on one path).
- **One omitted `type` never blanks a stored type.** The backend writes
  `tripwire_type` only when the key is present, so REST and older clients are
  unaffected. The React client always sends it.
- **Blank type stays blank.** Regions save a blank type as the literal `other`.
  Tripwires do not: `""` is "untyped" and is listed as flat rows, matching the
  old UI's `Uncategorized` and the backend default.
- **One color policy.** `typeGroupColor` is the only place a type name becomes
  a color; regions and tripwires both call it (per information-leakage rule in
  `design-red-flags`).
- **Interface depth.** `suggestOsmTripwires` hides CSRF, the request shape, the
  count check, model insertion, and error mapping behind one call.
  `OsmTripwireDialog` hides the category fetch and selection rules. Callers pass
  ids, a token, and an optional box.

## Synthesis decision

Candidates were compared inline by the planner; no multi-model arena run.

- **Chosen (A): parallel tripwire path beside ROIs**, with only the transport
  helpers (`osmSuggest.ts`) and the type-color policy extracted. It mirrors the
  working ROI code, keeps ROI tests untouched, and gives the implementer a
  concrete reference at every step.
- **Rejected (B): one generic `osmSuggest(kind, ...)` module with a spec object
  per kind.** Requests, preview shapes, model targets, and UI inputs differ
  (categories vs none). The spec would expose those differences as public
  options (shallow module), and it rewrites working ROI code first.
- **Rejected (C): call `POST /osm-tripwires` (immediate persist) and refetch.**
  Skips the review-then-save flow the old UI and the ROI path have, and needs a
  model refresh path that does not exist.

## Tradeoffs accepted

- We accept two near-duplicate Outliner subgroup renderings collapsed into one
  parameterized component, in exchange for not forking 80 lines of JSX. This
  touches working region code; its tests must stay green.
- We accept that unsaved OSM tripwires behave like unsaved OSM ROIs with
  respect to the per-entity Save button (see Open question 2) in exchange for
  parity now.
- We accept a fixed pair order (checkbox order) in Phase 1, as the old UI did.
  The REST `pairs` form stays unused until Phase 2.
- We accept ignoring the old "hidden group is deleted on save" rule. It was
  deliberate in the old UI but is a data-loss footgun next to an eye toggle.

## Alternatives considered

See [Synthesis decision](#synthesis-decision). One more shape was dropped
before sketching: **client-side derivation of tripwires from the ROI previews.**
The edge, orientation and tolerance logic is about 400 lines of shapely in
`osm_tripwire.py`; porting it would duplicate and drift.

## Open questions and risks

1. Which categories should the dialog preselect: none (old UI) or Road and
   Pedestrian? Plan default: none.
2. Does an unsaved OSM suggestion show as dirty? `useViewportEntities` captures
   a baseline for every non-`draft-` entity at seed time, so a fresh suggestion
   looks clean and its Properties **Save** stays disabled; only toolbar
   **Save all** works, through the `ss-*-dirty` flag. This is how ROIs behave
   today. Read from code, not run. Verify at runtime in step F7; if wrong for
   both kinds, one shared fix (skip baseline capture when `osmDerived`) belongs
   in Phase 2.
3. Is adding `limits.min_types` to `/osm-tripwire-categories` acceptable to the
   API owner? Plan default: yes, since hardcoding `2` in React duplicates a
   backend constant. If refused, hardcode `2` with a comment pointing at
   `MIN_TRIPWIRE_CATEGORIES`.
4. React Select-area sends a lon/lat `bbox` (OSM query scope), not the local
   `bounds` rule the old UI used ("line intersects the box"). Suggestions may
   extend beyond the dragged box. Same as ROIs. Revisit in Phase 2.
5. `osmRoiDisabledReason` is reused for tripwires. The name is now too narrow;
   renaming touches the bootstrap contract and docs. Not in this plan.
6. `makemigrations --check` could not run locally (no generated
   `manager.secrets`). The pipeline leaf test covers `0021_tripwire_type`.
   Phase 1 makes no model change.
8. (Group redesign) Presets are now four disjoint groups covering every
   non-node-only OSM highway value plus footway sub-values: `road`, `pedestrian`,
   `bike`, `other`. This replaces the earlier three-group preset list, so the
   existing tests that pinned the old membership changed: `LONGEST_CATEGORIES`
   now uses 12 raw types (presets overlap their members), `bridleway` moved from
   "no group" to `other`, and the categories-endpoint keys gained `other`. The
   user asked for this coverage, so the test edits follow from the behaviour
   change. Group membership is a judgement call for the user to confirm:
   `bridleway`, `busway`, `bus_guideway`, `raceway`, `escape`, `via_ferrata`,
   `ladder`, `elevator`, `emergency_bay`, `rest_area` and `services` are in
   `other`; `corridor`, `platform` and the footway sub-values are in `pedestrian`;
   `road`, `construction` and `proposed` are in `road`.
7. (F2, read from code) After a batch save, `clearOsmDerivedFlags` clears the
   model flag, but the viewport entity still holds `osmDerived: true`. The next
   `writeTripwireToModel` or region write can set the flag back from that stale
   entity. The region path already behaves this way. Verify in F7; if confirmed,
   the fix is to refresh the entity flag after save, not to guess here.
9. (Phase 3 merge) The first design joined the two farthest ends and dropped the
   middle points. Replaced on user request: the merge keeps all points, joins at
   the picks, and refuses self-crossing. The user was unavailable, so the agent
   chose "keep all points, join at the picks" over "wall only" and "keep both,
   add wall". "Overlap" is read as coincident picks (under 1e-6 world units),
   which merge into one point. Tripwires that cross elsewhere, away from the
   picks, are not handled. Confirm with the user.

## Phase 1: working suggestion flow, close to auto ROI

### Backend

- [x] **B1. Persist tripwire type and point order in the batch save.**
  Files: `manager/backend/manager/views.py`.
  Do:
  - `_trip_from_dict`: when `trip_dict` has `type` or `tripwire_type`, add
    `fields['type'] = str(...or '')`.
  - `_save_one_tripwire`: add `defaults['tripwire_type'] = trip.type` only when
    `hasattr(trip, 'type')`; replace the `update_or_create(x, y)` loop with
    `_write_points(TripwirePoint, 'tripwire', tripwire, trip.points)` and drop
    the now-unused id set.
  - Reject names/types over the column limits with a 400 the same way the ROI
    batch does; if the ROI batch has no such check, call
    `_check_name_and_type('tripwire', ...)` for tripwires so an over-long type
    is a 400, not a 500. Report which you found.
  Tests (`tests/sscape_tests/views/test_osm_tripwire_views.py`, new class
  `TestSceneGeometryTripwires`, superuser client, route `scene_geometry_batch`):
  - saved tripwire keeps `type`; response `trip_ids` maps the client uuid.
  - payload without `type` leaves a stored type unchanged.
  - moving the first endpoint of a saved 2-point tripwire keeps the order
    (`tripwireJSON()` returns `[moved, second]`). This fails before the change.
  - over-long type returns 400.
  Verify:
  `tests/.venv/bin/python -m pytest tests/sscape_tests/views/test_osm_tripwire_views.py tests/sscape_tests/views/test_osm_roi_views.py -q -p no:warnings --tb=short`
  then `PATH=$PWD/tests/.venv/bin:$PATH make complexity-check SERVICE=manager`.
  The only allowed complexity failure is the existing
  `CamSerializer::create_update` (14 > 12).

- [x] **B2. Add `min_types` to the category description.**
  Files: `manager/backend/manager/osm_tripwire.py` (`describe_categories`),
  `tests/sscape_tests/manager/test_osm_tripwire.py`,
  `docs/user-guide/api-docs/api.yaml` (`/osm-tripwire-categories` response).
  Do: `"limits": {"min_types": MIN_TRIPWIRE_CATEGORIES, ...}`; extend the
  existing describe test; add the field to the schema.
  Verify: `tests/.venv/bin/python -m pytest tests/sscape_tests/manager/test_osm_tripwire.py -q -p no:warnings --tb=short`
  and parse `api.yaml` with `python -c "import yaml;yaml.safe_load(open('docs/user-guide/api-docs/api.yaml'))"`.

- [x] **B3. Document `type` on the geometry batch.**
  Files: `docs/user-guide/api-docs/api.yaml` (`/scene/{uid}/geometry` tripwire
  item: optional `type`, max 150, omitted = unchanged).
  Verify: the YAML parses; run
  `tests/.venv/bin/python -m pytest tests/sscape_tests/api -q -p no:warnings -k "geometry"`
  and report if the OpenAPI contract test needs the new property.

### Frontend: data model and persistence

- [x] **F1. Extract shared OSM transport.** (Behavior-preserving refactor.)
  Files: new `manager/frontend/src/lib/osmSuggest.ts`; edit `lib/osmRoi.ts`.
  Do: move the CSRF header + `restJson` POST, the `RestError` message
  extraction, and `OsmSuggestResult` into `osmSuggest.ts`; `osmRoi.ts` imports
  them and re-exports `OsmSuggestResult` only if something else imports it from
  there (check with a usage search).
  Verify: `cd manager/frontend && npx tsc -p tsconfig.json --noEmit && npx vitest run src/lib/osmRoi.test.ts src/lib/osmRoi.save.test.ts`. No test edits allowed.

- [x] **F2. Carry tripwire type and the OSM flag through the model.**
  Files: `scene/roiTypes.ts`, `scene/GeometryBootstrap.tsx`,
  `scene/map/geometryModel.ts`, `viewport/types.ts`, `viewport/geometrySync.ts`,
  `viewport/useViewportTools.ts` (tripwire creation), `lib/roiPersist.ts`,
  `lib/entityPersist.ts`, plus any file `tsc` flags (dev preview, tests).
  Do, per the Shape section:
  - model: `tripwire_type` default `""`, `osm_derived` default `false`;
    `clearOsmDerivedFlags` also clears tripwires; check `flushGeometryToHidden`
    and include `type` in the `#tripwires` hidden JSON only if tests rely on it.
  - load: seed `tripwire_type` from `raw.type`.
  - entity: `tripwireType`, `osmDerived`; `seedEntitiesFromGeometry` maps them;
    `writeTripwireToModel` writes `title`, `tripwire_type`, `osm_derived`;
    `snapshotGeometry` / `restoreGeometry` carry both (undo/redo).
  - persist: `tripBatchPayload` sends `type`; the model-to-draft mapping passes
    `tripwire_type`; after a batch save call
    `clearOsmDerivedFlags([...roi uuids, ...trip uuids])`.
  - `entityPersistKey` tripwire case includes `tripwireType`.
  Tests: extend `geometrySync.test.ts` (seed, write, restore carry type),
  `GeometryBootstrap.seed.test.ts` (type seeded and sent in the batch payload),
  `entityPersist.test.ts` (key changes with type), and `roiPersist` tests
  (payload has `type`, flags cleared after save).
  Verify: `cd manager/frontend && npx tsc -p tsconfig.json --noEmit && npx vitest run`.

### Frontend: suggestion flow

- [x] **F3. `lib/osmTripwire.ts`.**
  Do: `fetchOsmTripwireCategories` (GET `/osm-tripwire-categories`),
  `suggestOsmTripwires` (reject fewer than `minTypes` types, reject an oversize
  `bbox` with the same message as ROIs, POST
  `/scene/{id}/osm-tripwire-previews` with `{types, bbox?}` through
  `postOsmPreview`, then `addOsmTripwirePreviews`),
  `addOsmTripwirePreviews` (for each preview:
  `upsertTripMeta(uuid, { title: name, points, tripwire_type: type, osm_derived: true })`;
  if any, dispatch `ss-trip-dirty` with `true`). Do not dispatch an
  `ss-*-form-add` event.
  The dialog passes `minTypes` from the fetched `limits.min_types`; the
  default `2` mirrors `MIN_TRIPWIRE_CATEGORIES`. Messages: `Added N OSM tripwire(s) (unsaved).`,
  `No OSM tripwires found.`, `Select at least two categories.`.
  Tests `lib/osmTripwire.test.ts` (mirror `osmRoi.test.ts`: request path/body,
  bbox forwarding, oversize bbox rejected locally with no request, error
  mapping) and `lib/osmTripwire.save.test.ts` (mirror `osmRoi.save.test.ts`:
  add previews, `persistSceneGeometry`, assert the batch payload carries
  `type` and the points in order, and that flags clear).
  Verify: `npx vitest run src/lib/osmTripwire.test.ts src/lib/osmTripwire.save.test.ts`.

- [x] **F4. Dialog, Generate item, Select-area button.**
  Files: new `viewport/OsmTripwireDialog.tsx` (+ css only if needed, reuse
  `components/Modal`), `viewport/GenerateMenu.tsx`, `viewport/AreaSelectBar.tsx`.
  Do:
  - Dialog: on open, fetch categories; show a checkbox per category; **Suggest**
    is disabled until `limits.min_types` are checked or while busy; on result
    show a toast, and on `ok` call `onDone` then `onClose`. A failed category
    fetch shows an inline error and keeps the button disabled.
  - `GenerateMenu`: change `GenerateItem.run` to return
    `Promise<GenerateResult | null>`; `null` means "a dialog took over", so
    `runItem` skips the toast. Add the tripwire item with the same
    `disabledReason` as the ROI item and render `OsmTripwireDialog` once.
  - `AreaSelectBar`: add **Suggest tripwires in area** beside the ROI button,
    disabled by the same `reason` and `tooLarge`; it opens the dialog with
    `bbox={bounds}`; `onDone` calls `clearAreaSelection()`.
  Tests: component tests in the style of `AreaSelectBar` / `GenerateMenu`
  tests if present (search first); otherwise cover through `osmTripwire` tests
  and the manual check in F7.
  Verify: `npx tsc -p tsconfig.json --noEmit && npx vitest run`.

### Frontend: grouping and editing

- [x] **F5. Group tripwires by type in the Outliner and color them.**
  Files: new `viewport/typeGroupColor.ts`, new `viewport/tripwireTypeGroups.ts`,
  edit `viewport/regionTypeGroups.ts`, `viewport/geometrySync.ts`,
  `panels/Outliner.tsx`.
  Do:
  - Move `hashString`, `hslToHex`, `GROUP_HUE_STEPS`, the ungrouped color, and
    the hue derivation into `typeGroupColor.ts`; `regionTypeGroups.ts` imports
    them and keeps its exported API and `regionTypeGroups.test.ts` untouched.
  - `tripwireTypeGroups.ts` per the Shape section; blank type is ungrouped, no
    `other` default.
  - `seedEntitiesFromGeometry`: tripwire `color` is
    `tripwireGroupColor(type)` when typed, else the existing orange. Check how
    a region color/type change triggers a rebuild in `viewport/entities.ts`
    and make a tripwire type change do the same.
  - Outliner: generalize `RegionTypeSubgroup` into one component taking the
    entity noun; tripwire rows are `ungroupedTripwires(items)` plus typed
    subgroups. Keep collapsed state for tripwire groups separate from regions
    (a region type `road` and a tripwire type `road` must not collapse
    together). Row icon color for tripwires uses `tripwireGroupColor`.
  Tests: `tripwireTypeGroups.test.ts` (key, color stable and case-insensitive,
  grouping, ungrouped), an `entities.test.ts` case that a typed tripwire curtain
  uses the group color, and existing `regionTypeGroups.test.ts` unchanged and
  green.
  Verify: `npx tsc -p tsconfig.json --noEmit && npx vitest run`.

- [x] **F6. Type row and OSM badge in Properties.**
  Files: `panels/Properties.tsx`.
  Do: generalize `RegionTypeRow` into one parameterized row (value,
  placeholder, max length, option list from existing types of that kind, unique
  `datalist` id). Region behavior must not change (blank still commits as
  `other`). Tripwire: blank commits as `""`, max 150, suggestions from existing
  tripwire types. `TripwireProps` gets a `patch` helper like `RegionProps`
  (`updateEntity` then `writeTripwireToModel`), updates `color` together with
  `tripwireType`, and shows the **OSM** badge when `osmDerived`.
  Verify: `npx tsc -p tsconfig.json --noEmit && npx vitest run`.

### Verify end to end and document

- [ ] **F7. Round-trip and manual check.**
  Automated: a vitest that seeds a tripwire with a type, edits it through
  `writeTripwireToModel`, runs `persistSceneGeometry`, and asserts the payload.
  Backend: the B1 tests.
  Manual (needs a geospatial scene and an OSM API key; see
  `docs/user-guide/how-to-guides/build-a-scene/configure-geospatial-map-service-api-keys.md`):
  rebuild the manager (`make rebuild-manager`, UI via `make -C manager ui-build`)
  and run the stack. Then:
  1. Generate -> Suggest tripwires -> Road + Pedestrian: tripwires appear, group
     `Road -> Pedestrian`, OSM badge.
  2. Select area -> Suggest tripwires in area: only that area is queried.
  3. Save all, reload: type and group persist; direction arrow unchanged.
  4. Drag one endpoint of a saved tripwire, save, reload: direction unchanged.
  5. Non-geospatial scene and missing-key scene: both entries disabled with the
     reason as tooltip.
  Record the answer to Open question 2 (is a fresh suggestion dirty?) in the log.
  Run the full gate: `cd manager/frontend && npx tsc -p tsconfig.json --noEmit && npx vitest run`;
  the touched Python test files; `make complexity-check SERVICE=manager`.

- [ ] **F8. Docs.**
  Files: `docs/user-guide/how-to-guides/build-a-scene/configure-spatial-analytics.md`
  (tripwire section: describe the React flow, remove steps that no longer
  exist, keep the categories table and the Direction, Limits notes, keep the REST
  paragraph); `docs/user-guide/api-docs/api.yaml` if B2/B3 not yet done. Follow
  `.github/skills/documentation-how/SKILL.md`. Do not claim merge, drag-to-move
  groups, or dashed lines until Phase 2/3 ship them.

## Phase 2: parity with the old UI (separate approval)

Each item needs its own short design note before code. Order by value.

- [ ] **P2.1 Dashed 3D line for unsaved OSM tripwires** (old UI drew proposals
  dashed). Prefer one rule for ROIs and tripwires.
- [ ] **P2.2 Group header actions:** rename a type for every member, color
  picker. Add for regions in the same change, or the two kinds drift.
- [ ] **P2.3 Hidden-group semantics.** Decide one rule for both kinds. The old
  tripwire rule (hidden group deleted on save, saved rows included) is not
  recommended. A safe rule: unsaved OSM suggestions in a hidden group are
  skipped on save. `isDroppedOnSave` exists for ROIs but reads state that no
  component sets; confirm and either wire it to `visible` or delete it.
- [ ] **P2.4 Unsaved suggestions are dirty** (Open question 2), for both kinds.
- [ ] **P2.5 Select-area rule for tripwires:** the old rule keeps a tripwire
  whose segment intersects the box. `viewport/areaEntities.ts` uses "a vertex
  is inside". Port the segment test from
  `manager/backend/manager/static/js/regions/polygon-geometry.js` (Liang-Barsky)
  and keep a parity test against `osm_tripwire.tripwire_overlaps_bounds`; see
  `tests/sscape_tests/manager/test_tripwire_selection_js.py`.
- [ ] **P2.6 Direction choice** through the `pairs` form (any ordering).
- [ ] **P2.7 Bearing note.** The old "rotated canvas frame" limitation should not
  apply to the lon/lat box. Confirm on a scene with `map_bearing != 0`, then
  update the doc.

## Phase 3: merge tripwires (needs its own design)

Old behavior (from the removed docs): Ctrl/Cmd+click an endpoint of tripwire A,
then an endpoint of B; both picked endpoints are removed, the remaining two are
joined by one chord; A keeps its name and type; B is deleted; the new line
starts at A's remaining endpoint, so direction must be checked. Clicking the
background cancels. This is a viewport tool; run the `architect` skill before
building it.

Implemented design (not run in a browser): Ctrl/Cmd+click one end point on each
of two tripwires. A keeps all its points, oriented so the pick is last; B keeps
all its points, oriented so the pick is first. Apart picks are joined by a
straight wall. Coincident picks become one point. A keeps its name and type, B
is removed, and a merge that would make the line cross itself is refused. Non-end
picks are refused at pick time. Helpers: `mergeTripwirePicks` and
`isSimplePolyline` in `viewport/regionVertexEdit.ts`.

## Reference map

| Concern | Backend | Frontend |
| --- | --- | --- |
| Preview | `OsmTripwirePreviews`, `osm_tripwire.build_pair_tripwires` | `lib/osmTripwire.ts` (new) |
| Categories | `OsmTripwireCategories`, `describe_categories` | `OsmTripwireDialog` (new) |
| Save | `SceneGeometryBatch`, `_save_one_tripwire` | `lib/roiPersist.ts` |
| Load | `Scene.tripwireJSON`, `services/ui_bootstrap.py` | `scene/GeometryBootstrap.tsx` |
| Template to copy | `OsmRoiPreviews` | `lib/osmRoi.ts`, `GenerateMenu`, `AreaSelectBar` |
| Old behavior | `git show c252a6853^1:manager/src/manager/static/js/geospatial/scene-update-osm-tripwire.js` and `.../regions/tripwire-groups.js` | n/a |

## Verification commands

- Frontend: `cd manager/frontend && npx tsc -p tsconfig.json --noEmit && npx vitest run`
- Backend unit: `tests/.venv/bin/python -m pytest <files> -q -p no:warnings --tb=short`
  (host, no containers). Terminal wraps at 80 columns: write output to a file.
- Complexity: `PATH=$PWD/tests/.venv/bin:$PATH make complexity-check SERVICE=manager`
  (baseline failure: `CamSerializer::create_update` = 14).
- Known pre-existing failures to ignore, not to fix here: three
  `TestSceneDetailOsmRoiState` tests (missing `osm_roi_disabled_reason`).
- Do not reformat untouched code; run `npx prettier --check` only on files you
  touched and do not make them worse than they were.

## Progress log

| Step | Date | Result | Notes |
| --- | --- | --- | --- |
| Plan written | 2026-12-18 | n/a | After merge `c252a6853`; fixed stale `test_tripwire_selection_js.py` path |
| B1 | 2026-12-18 | Pass | `_trip_from_dict`/`_save_one_tripwire` persist `type`, length check (400), `_write_points` keeps order. New `TestSceneGeometryTripwires` tests; 2 of 4 failed before the fix. Complexity: only `CamSerializer` (pre-existing) |
| B2 | 2026-12-18 | Pass | `min_types` in `describe_categories` limits; describe test and api.yaml updated |
| B3 | 2026-12-18 | Pass | api.yaml documents tripwire `type`, `points`, etc.; YAML parses; tripwire, OSM and geometry tests: 135 passed |
| F1 | 2026-12-18 | Pass | tsc exit 0; `osmRoi.test.ts` 7/7. Deviation: the error helper is `osmErrorMessage` in `osmSuggest.ts`, not `errorMessage` from `./rest`, because `osmRoi.test.ts` mocks `./rest` without it |
| F2 | 2026-12-18 | Pass | tsc exit 0; full vitest 495/495 (58 files). Adds tests in `geometrySync.test.ts`, `entityPersist.test.ts`, `GeometryBootstrap.seed.test.ts`, new `lib/roiPersist.tripwire.test.ts`. Not every new test was run against unmodified code to confirm it fails first |
| F3 | 2026-12-18 | Pass | tsc exit 0; full vitest 506/506 (60 files); new `osmTripwire.test.ts` and `osmTripwire.save.test.ts` 11/11; Prettier clean on the three new files. Deviations: the fewer-than-minimum message uses the numeral (`Select at least 2 categories.`) so it follows `minTypes`; `suggestOsmTripwires` takes `minTypes` as a parameter with default 2. Preview `type` is the group label (for example `Road -> Pedestrian`), which is stored as `tripwire_type` |
| F4 | 2026-12-18 | Pass | tsc exit 0; full vitest 506/506 (60 files, no new tests). New `viewport/OsmTripwireDialog.tsx`; Generate item `Suggest tripwires from OSM` and AreaSelectBar button `Suggest tripwires in area`. Deviations: `ConfirmDialog` gained an optional `confirmDisabled` prop (default false) because it could only disable confirm while busy; `GenerateItem.run` returns `null` for the dialog path. Gap: no component tests, because the repo has no React component-test setup (no testing-library, no `react-dom` test usage). Dialog gating and the area-bar button are covered only by the F7 manual check |
| F5 | 2026-12-18 | Pass | tsc exit 0; Prettier clean on new files; full vitest 512/512 (61 files; 6 new tests). New `viewport/typeGroupColor.ts` (shared hash and color, used by regions and tripwires), `viewport/tripwireTypeGroups.ts`, and `tripwireTypeGroups.test.ts`. Outliner `TypeSubgroup` takes the noun; separate collapsed sets for region and tripwire groups. Ungrouped tripwire icons are now orange (previously uncolored). Deviations: the seed-color test is in `geometrySync.test.ts`, not `entities.test.ts`. Prettier rewrapped unrelated lines in touched files; these were reverted to keep the diff to F5 changes, so those lines are not Prettier-clean. Rebuild: `updateEntity` bumps `structVersion`, so `reconcile()` rebuilds the tripwire mesh with no extra trigger |
| F6 | 2026-12-18 | Pass | tsc exit 0; full vitest 512/512 (61 files). `RegionTypeRow` generalized to `TypeRow` (kind, placeholder, max length, normalize, unique datalist id). Region blank still commits `other`. Tripwire blank commits `""`; `color` is updated with the type via `tripwireGroupColor`. `TripwireProps.patch` mirrors `RegionProps`. OSM badge via `OsmSourceRow`. Prettier: new lines are clean; `Properties.tsx` still has unrelated pre-existing diffs (19 now, 24 at HEAD), left in place. Gap: no component tests; behavior is covered by the F7 round-trip test and the manual check |
| F7 | 2026-12-18 | Partial | Automated: tsc exit 0; full vitest 515/515 (62 files). New `viewport/tripwireTypeRoundTrip.test.ts` (3 tests: edited type saved and reseeded; blank type saved as `""` and reseeded as ungrouped; edited OSM suggestion has `osm_derived` cleared in the model after save). Prettier clean on the new file; `entities.ts` has the same 17 Prettier diffs as HEAD, so no new churn. Risk 7 fix: `geometrySignature` in `viewport/entities.ts` now includes `osmDerived` for regions and tripwires, so the flag change from `clearOsmDerivedFlags` reseeds the store. Confirmed from code, not at runtime. Backend: `test_osm_tripwire_views.py` passes; `test_osm_roi_views.py` has 3 failures (`KeyError: 'osm_roi_disabled_reason'`), pre-existing and not fixed. Complexity: only `CamSerializer::create_update` (14 > 12), pre-existing and not fixed. Manual check steps 1-5: NOT RUN (needs a running stack, a geospatial scene and an OSM key). F7 stays unticked until they run. Open question 2 answered from code, not run: `addOsmTripwirePreviews` dispatches `ss-trip-dirty`, so toolbar Save all picks up a fresh suggestion; `useViewportEntities` baselines non-draft entities at seed time, so the per-entity Properties Save may stay disabled. Needs a runtime check |
| F4 follow-up | 2026-12-18 | Pass | UI-only change to `OsmTripwireDialog.tsx`: each category is a clickable card (`label` wrapping the checkbox) with the OSM `way_types` in gray subtext. New `viewport/OsmTripwireDialog.css`. Gate: tsc 0; vitest 515/515 (62 files); Prettier clean on both files. Visual check in a browser not run |
| Group redesign | 2026-12-18 | Pass (backend, docs); keys assertion not reached | `osm_tripwire.py`: four disjoint presets (`road`, `pedestrian`, `bike`, `other`) cover every non-node-only highway value and footway sub-value; `KNOWN_WAY_TYPES` is the union of the groups; unused `ROAD_WIDTH_BY_TYPE_M` import removed. Tests: `LONGEST_CATEGORIES` now 12 raw types; `bridleway` -> `other`; new disjoint-and-coverage test; views keys include `other`. `test_osm_tripwire.py` and `test_osm_tripwire_views.py` pass. `test_osm_roi_views.py`: the 3 pre-existing `osm_roi_disabled_reason` failures stop the run before the updated keys assertion (line 566), so that assertion is unverified. Complexity: only `CamSerializer::create_update` (pre-existing). Docs: `configure-spatial-analytics.md` table, prose and types list; `api.yaml` summaries and preset text. No frontend change; no hard-coded preset keys in `manager/frontend/src`. Deviation: test edits and doc edits follow the behaviour change, see Open questions 8 |
| Phase 3 merge | 2026-12-18 | Pass (automated); browser check not run | Wall-merge design, coincident picks merge into one point, self-crossing refused. `regionVertexEdit.ts`, its test file (new merge describe, existing region assertions untouched), hook copy, `configure-spatial-analytics.md` Merge Tripwires section. tsc exit 0; vitest 62 files, 536/536; Prettier clean on touched files. Deviation: see Open questions 9. F7 and F8 not ticked |
