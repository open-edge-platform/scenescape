---
name: manager-ui
description: >-
  Manager React UI conventions — layout shells, tokens, hard DOM/window
  contracts, and build path. Use when editing manager/frontend, scene detail,
  admin lists, sheets, static/ui islands, or Manager chrome.
---

<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->
# Manager UI

## Package layout

- Django: `manager/backend/` (`manage.py` beside `manager/`)
- React/Vite islands: `manager/frontend/`
- Built assets: `manager/backend/manager/static/ui/` via
  `{% static 'ui/…' %}`
- Build: `make -C manager ui-build` (or `SKIP_UI=1`). Details:
  `manager/frontend/README.md`
- Architecture decision (host-independent islands):
  `docs/adr/0019-host-independent-manager-ui.md`
- UI↔backend contract (bootstrap / REST / auth / MQTT):
  `docs/design/manager-ui-backend-contract.md`

Do **not** reopen Snap / calibrate iframe work. Do **not** stretch the scene
map (`slice` / cover); keep `meet` aspect.

## Layout shells

Two intentional shells — do not force one width on both. Navbar stays
edge-to-edge; continuity is tokens / chrome, not matching content max-width.

| Shell | Pages | Layout |
| --- | --- | --- |
| **Browse column** | Cameras, Sensors, Object Library, Models | Centered `--ss-form-card-max-wide` (64rem); `.ss-admin-list` / `.ss-models-dir` |
| **Workspace** | Scene detail (2D); future React 3D | Full-bleed (`max-width: 100%`) |

**Do not:** clamp scene detail (or 3D) to 64rem; stretch browse tables
full-bleed; half-measure (capped header + full-bleed map). Scenes Home is a
thumbnail gallery (neither shell’s width rule).

## Tokens

Canonical `--ss-*` light/dark vars live in
`manager/frontend/src/tokens/ss-tokens.css`. `make -C manager ui-build`
copies that file to `manager/backend/manager/static/css/tokens.css` (Django
pages load it via the `style.css` barrel and must not depend on Node).
React islands import the same file through `tokens/tokens.css`. Edit
`ss-tokens.css` only; do not hand-edit the static copy. Do not add a
ViPPET/OEP design-system npm dependency until license/versioning are
confirmed.

## Global CSS (`static/css/`)

Django/Bootstrap chrome is split under `manager/backend/manager/static/css/`.
[`base.html`](../../manager/backend/manager/templates/sscape/base.html) still
loads a single `{% static 'css/style.css' %}` barrel:

| File | Role |
| --- | --- |
| `style.css` | `@import` barrel only |
| `tokens.css` | Synced `--ss-*` tokens |
| `bootstrap-theme.css` | Bootstrap + theme toggle / nav |
| `chrome.css` | Forms, page headers, modals, toasts |
| `map-scene.css` | Map SVG, scene panels, list camera cards, marks |
| `auth.css` | Sign-in shell (two-column; `account_locked.html` shares it) |
| `not-found.css` | Standalone 404 page (`sscape/404.html`) |
| `legacy.css` | Embed / calibrate host + base `body` |
| `scenescape.css` | 3D viewport only (`base_3d.html`) |

React island CSS stays in `manager/frontend` → bundled `static/ui/manager-ui.css`.
Do not re-merge workspace strip rules into Django CSS without an audit.

## Entity chrome (scene detail)

- Cameras: strip cards in `#ss-cameras-mount` (`.camera-card.count-item`);
  Edit / card image → calibrate (`?ss=calibrate-*`), not a metadata drawer.
- Sensors: compact `.ss-tab-row.singleton.count-item` in `#ss-sensors-mount`.
- Children: same card chrome as cameras
  (`.camera-card.child-card.count-item` in `#ss-children-mount`). Edit →
  `?ss=child-edit&id={restUid}` (`ChildSheet`). `restUid` is local Scene
  UUID, `remote_child_id`, or ChildScene pk — ManageThing `_parse_uid` /
  `_resolve_thing` accept pk **or** UUID.
- Children tab badge: `.count-item` on cards; `publishSceneTabCounts`
  (and `ss-tab-counts`) updates badges from React mount lengths under
  `#ss-children-mount`.
- Scene settings: `#scene-edit` → `?ss=scene-manage`.
- Calibrate / manage Save is dirty-gated (`Save` / `Saved` / `Saving…`).
- Control tab panels are React-owned in `SceneSidePanel` (no Django panel
  parking). Pane ids (`#cameras`, `#trips`, …) and mounts stay hard contracts.

## Hard contracts (freeze)

Stable DOM ids, `window` APIs, and events that UI tests and hybrid bridges
depend on. Change only with matching test updates in the same PR. Do not
rename `#ss-admin-list-root`, table action hrefs, or map ids below.

**Long-term boundary:** HTTP + bootstrap JSON + MQTT — see
[`docs/design/manager-ui-backend-contract.md`](../../docs/design/manager-ui-backend-contract.md).
Tables below are **transitional debt**; do not add new required template
sibling ids or `window.ss*` APIs. Prefer `lib/rest.ts`, `lib/session.ts`, and
`lib/bootstrap.ts`.

### Map host

Built from scene-detail bootstrap by `ensureSceneDetailDom` (not Django
HTML). Ids remain hard contracts for `sscape.js` / UI tests.

| Id / selector | Role |
| --- | --- |
| `#ss-map-host` | Map parking / adopt root |
| `#map` | Map image container |
| `#svgout` | Visible map SVG (React when `ssUseReactMap`; Snap keeps `#svgout-snap`) |
| 2D map bitmap | Prefer `thumbnailUrl` over `mapUrl` (`sceneMapBitmapUrl`) — `.glb` maps are not displayable as images |
| `#scale` | Scene scale |
| `#scene` | Scene id / metadata |
| `#fullscreen`, `#show-trails`, `#show-telemetry`, `#coloring-switch` | Map chrome (`#map-controls` centered on map column via `#ss-map-toggles-slot`) |
| `#ss-scene-chrome` / `.ss-scene-header-actions` | Scene chrome: back + title + export/3d/edit/delete + rate |
| `#id_rois`, `#tripwires` | Hidden geometry JSON (from bootstrap) |
| `#id_child_rois`, `#child_tripwires`, `#child_sensors` | Child overlay JSON (from bootstrap) |

### Toolbar / tabs

`#new-roi`, `#save-rois`, `#empty-new-roi`, `#new-tripwire`, `#save-trips`,
`#empty-new-tripwire`, `#live-view`,
`#ss-tab-regions`, `#ss-tab-tripwires`, `#ss-tab-cameras`, `#ss-tab-sensors`,
`#ss-tab-children`, `#ss-tab-mqtt`, `#regions`, `#trips`, `#roi-fields`,
`#tripwire-fields`, `#no-regions`, `#no-tripwires`, `#mqtt_status`, `#broker`,
`#scene-edit`, `#3d-view`.

### ROI / tripwire cards

`#form-roi_{uuid}`, `#form-tripwire_{uuid}`; `.roi-title`, `.tripwire-title`,
`.roi-remove`, `.tripwire-remove`, `.roi-volumetric`, `.roi-height`,
`.roi-buffer`, `.green_min`, `.yellow_min`, `.red_min`, `.range_max`;
SVG `g.roi` / `g.tripwire`, `adding-roi` / `adding-tripwire`.

### Cameras / sensors / children

| Pattern | Role |
| --- | --- |
| `#ss-cameras-mount`, `.snapshot-image[topic]`, `#rate-{sensorId}`, `.camera-card` | Camera strip |
| `#ss-sensors-mount`, `.singleton`, `.area-json`, `.sensor-id` | Sensors |
| `#ss-children-mount`, `.child-card`, `#mqtt_status_remote_{id}` | Children |
| `?ss=child-edit&id={restUid}` | ChildSheet |
| `a[id^='sensor_calibrate_']` | Scene-tab Manage → calibrate |
| `?ss=calibrate-sensor&id={pk}` / admin `a.ss-table-action[title='Manage']` | List → calibrate |
| `#ss-sensor-calibrate-form`, `#ss-sensor-cal-area` (`scene`/`circle`/`poly`) | Calibrate area |
| `#ss-sensor-cal-cx`, `#ss-sensor-cal-cy`, `#ss-sensor-cal-r`, `#ss-sensor-cal-pts` | Circle / poly fields |
| `svg.ss-sensor-area-map`, `.ss-sensor-area-coverage`, `.ss-sensor-area-handle` | Area preview map |
| `button[form='ss-sensor-calibrate-form']` (`.ss-btn--dirty` when unsaved) | Calibrate Save |

### 3D chrome (legacy viewport)

`#scene-detail-link`, `#scene-detail-button` → `sceneDetail`;
`#2d-button`, `#3d-button` orthographic / perspective.

### Navbar

Owned by the React **chrome** island (`ui/chrome.js`, `#ss-chrome-root` +
`ss-chrome-bootstrap`). Ids remain hard contracts:

`#nav-help` (Help menu), `#nav-docs` (OEP published docs), `#nav-support`
(GitHub Issues), `#nav-about` / `#ss-about-modal` (About), `#nav-admin`
(staff; under account menu), `#navbar-username` (account menu),
`#ss-theme-toggle`, `#home`, `#navbar-version`, `#nav-scenes`,
`#nav-cameras`, `#nav-sensors`, `#nav-models` (K8s), `#nav-object-library`,
`#nav-sign-out`, `#login-submit` (sign-in form).

### `window` APIs

React scene-detail owns MQTT connect (`src/mqtt/useSceneMqtt`), camera strip
frames (`useCameraStripMqtt`), local sensors (`SensorLayer`), and live marks
(`MarksLayer`). Call sites use `lib/legacyBridge.ts` — under `ssUseReactMap`
fit/number go only through `window.ssMap` (no Snap `window.fitSceneMapDisplay`
/ `numberRois` fallbacks).

**React freeze (hybrid still required):**

`ssMap` / `ssRoiEditors` / `ssPersistGeometry` (React install; sscape
`saveRois` still calls persist), `ssAttachSceneMqttClient` / `ssMqttClient`
(shared transport; Snap child overlays + calibrate still attach),
`ssToast` / `ssConfirm` (legacy JS only; React uses providers/dialogs),
`ssSceneTelemetry`, `ssSyncRoiColorSectors` / `ssReapplyRoiColors`.

**Not React freeze** (sscape-only; calibrate / Snap-map pages — do not call
from React or list as island contracts): `fitSceneMapDisplay`, `numberRois` /
`numberTripwires`, `stringifyRois` / `stringifyTripwires`, `ssEnsureMqttScene`,
`ssRefreshCameraSnapshots`, `ssDrawSingletonSensors`,
`ssRemoveSingletonSensor`, `getRoiValues`, `saveRois`.

Events: `ss-roi-form-add`, `ss-tripwire-form-add`, `ss-scene-rate`,
`ss-camera-rate`, `ss-telemetry-clear`, `ss-map-host-ready`,
`ss-tab-counts`, `ss-scene-tab`, `ss-roi-dirty`, `ss-trip-dirty`,
`ss-mqtt-status`, `ss-mqtt-connected`, `ss-singleton`, `ss-scene-objects`,
`ss-show-trails`.

### REST (Manager persist)

Regions / tripwires CRUD; sensor PUT/DELETE; camera PUT; child
`GET/POST /api/v1/child/{uid}` (pk, `child_id`, or `remote_child_id`);
models `GET/POST/DELETE /api/v1/model-directory/`; assets include
`mark_color`.
