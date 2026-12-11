<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Functional and Integration Tests

**Location**: `tests/functional/` (integration-style flows also use this tree or `tests/system/`)

**Infrastructure**: `scenescape_env` in `tests/conftest.py` reads module-level `SCENESCAPE_SPEC`, starts the `ServiceProfile` stack, injects `params`. Use the `scene_factory` fixture to create scenes/cameras that are deleted on teardown.

**Profiles**: `tests/utils/profiles.py`

**Real examples**: `tests/functional/test_roi_mqtt.py`, other modules under `tests/functional/`

## Required module header

```python
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import pytest

from tests.utils.spec import FuncTestSpec, AUTH_CONTROLLER
from tests.utils.profiles import FULL_STACK

SCENESCAPE_SPEC = FuncTestSpec(
  profile=FULL_STACK,
  auth=AUTH_CONTROLLER,
)

@pytest.mark.basic_acceptance
@pytest.mark.test_name("NEX-T10404")
def test_roi_create(scenescape_env, demo_scene, request, result_recorder):
  # ... exercise MQTT/REST against live stack ...
  result_recorder.success()
```

## FuncTestSpec fields

Defined in `tests/utils/spec.py`:

| Field              | Purpose                                             |
| ------------------ | --------------------------------------------------- |
| `profile`          | `ServiceProfile` from `tests/utils/profiles.py`     |
| `auth`             | `AUTH_CONTROLLER` or `AUTH_BROWSER`                 |
| `require_password` | Default `True`                                      |
| `extra_args`       | Extra `--key value` pairs for params                |

Baseline scenes are selected per-profile via `_PROFILE_SCENE_ARCHIVES` in
`tests/conftest.py` (keys into `tests/utils/scene_baseline.SCENE_ARCHIVES`),
not via a `FuncTestSpec` field.

## Running one test on both tracking stacks

A black-box test (REST and MQTT only) can run on the Scene Controller and on the C++ Tracker:

- `tracker_variant(profile)` in `tests/utils/profiles.py` swaps `compose.scene.yml` for `compose.tracker.yml`
  and the `scene` readiness entry for a `tracker` one. `FULL_STACK_TRACKER` is the variant of `FULL_STACK`.
- `both_stacks(profile, tracker=...)` in `tests/utils/stacks.py` parametrizes `_env_matrix_setup` with both stacks
  (ids `scene-controller` and `cpp-tracker`). `tracker` is the parity state of the Tracker case:
  `"required"`, `"xfail:<phase>"` (strict, so an unexpected pass fails and the feature change must flip it) or
  `"skip:<reason>"`.
- Publish `bounding_box_px`, not the normalized `bounding_box`; the Tracker accepts pixel boxes only.
  `tests/utils/camera_boxes.py` converts exactly (`to_pixel_boxes`, `set_box_y`), and `apply_demo_sweep_box` accepts either form.
- Wait for an observable condition, not a fixed sleep: `wait_for_tracker_ready(..., observe_scene_uid=parent)`
  returns once a probe object reaches the parent of a freshly linked child.

## Integration-style tests

Same `SCENESCAPE_SPEC` + live services pattern. Use when asserting cross-service flows (MQTT → controller → REST/DB). Prefer existing helpers (`SceneObjectMqtt`, `RESTClient`) over duplicating boilerplate.

## Hierarchy black-box tests (`test_hierarchy_*.py`)

These tests use only REST and MQTT, so the same scenario runs against either tracking stack. The helpers are in
`tests/functional/common_hierarchy.py`; the `hierarchy` fixture (`tests/functional/conftest.py`) hands one test its scenes, links,
recorders and feeds and removes them afterwards. A scene can be created with `hierarchy.scene(role)`; camera IDs must come from
`hierarchy.camera_id()` because the Manager limits them to 20 characters.

- **Drive a child at wire level** with `hierarchy.child(child_uid)`: it publishes `external/{child_uid}/{type}` for a child scene
  that has no camera, so the exact input is known. Use `hierarchy.camera(...)` when the child stack is part of what is tested
  (events, sensors, publish rate).
- **Wait for conditions, not time.** `Recorder.wait_for(predicate, timeout)` polls what the parent published. `wait_for_link`
  proves a link is live with empty child frames, which leave no object behind. `Links` and `Hierarchy.region/sensor/set_scene`
  wait for the Manager's `CMD_DATABASE` announcement.
- **Compute expected values independently.** `apply_pose`, `compose_rotation` and friends are plain numpy and must not call
  `scene_common.transform`, otherwise a wrong transform in the product would also be wrong in the test.
- **Never assert on log lines or ID formats.** Compare sets and equality of IDs only.
- **Multi-instance** tests use `HIER_CONTROLLER` (parent, two children, each with its own Manager, broker, Scene Controller and
  Analytics) and `Hierarchy.for_instance(hierarchy_env["parent"], prefix)` for each instance. A profile with
  `multi_instance=True` gets its own host ports.
- A new hierarchy test passes three runs in a row on a fresh stack before it is merged.

Legacy facts these tests rely on: a parent without camera publishes only when a child frame arrives; `retrack=False` keeps the
child's ID, rotation, confidence, `metadata`, `angular_velocity` and `uncertainty` but not its velocity; the size is the category default.

## Multi-controller hierarchy fixtures

Use when a functional test needs **literal** remote children (separate Scene
Controller processes) on one host.

**Customer / deployment procedure** (unrelated: share or separate DBs; hierarchy:
shared with children, parent-only passthrough, or none):
[ReID Across Controllers](../../../../docs/user-guide/how-to-guides/build-a-scene/deploy-multi-controller-on-one-host.md#reid-across-controllers-what-is-supported)

**Test harness pieces:**

| Piece | Role |
| ----- | ---- |
| `tests/compose/hierarchy/` | Prefixed parent/child1/child2 + VDMS fragments; unique host ports via env |
| `REID_HIER_*` in `tests/utils/profiles.py` | `REID_HIER_SHARED` / `REID_HIER_PARENT_ONLY` = supported happy paths (shared enroll+rematch; parent enrolls on no-match); `CHILDREN_ONLY` / `PARTIAL` / `SPLIT` = **unsupported-config guards** (assert no false merge / no double enroll) |
| `hierarchy_ports.py` + `scenescape_env.hierarchy_ports` | Allocate free host ports; sync `.env` **and** `os.environ` (process env wins over `--env-file`); clear on teardown |
| `hierarchy_env` in `tests/functional/conftest.py` | `params_parent` / `params_child1` / `params_child2` |
| `common_remote_child.RemoteHierarchySetup` | Create unique child scenes, remote links, wait for child status, parent regulated snapshots |
| `reid_backend.py` hostname/port overrides | Per-VDMS helpers for split-DB **negative** tests |
| `test_hierarchy_reid_db_scope.py` | Matrix NEX-T21928–21932 |
| `test_hierarchy_reid_enrollment.py` | Single-controller hierarchy enroll + no double-enroll; NEX-T21925 asserts `will_enroll` on child `DATA_EXTERNAL` after a confirmed write |

**Agent pitfalls:**

- Share one `SECRETSDIR`; broker/web/reid-s certs need SANs for hierarchy aliases
  (`BROKER_EXTRA_HOSTS` / `WEB_EXTRA_HOSTS` / `REID_S_EXTRA_HOSTS` via root
  `make certificates`).
- Children should NTP to the parent NTP service (`--rewriteBadTime` / maxlag help absorb residual skew in tests).
- Demo fixture UUID collides across child stacks—create a dedicated scene (+ camera) per child before linking, via `scene_factory`.
- Hierarchy host ports are written to `os.environ` for Compose interpolation and
  cleared on stack teardown (`clear_hierarchy_port_env`).
- Controller product notes (remote `parent` recovery): `controller/Agents.md` hierarchy section.
