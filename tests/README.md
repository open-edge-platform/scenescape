# Running tests for Scenescape

Tests support two deployment backends controlled by the `--backend` flag:

| Backend      | Description                         |
| ------------ | ----------------------------------- |
| `docker`     | Docker Compose (default)            |
| `kubernetes` | KinD cluster + Helm chart           |
| `all`        | Run each test against both backends |

## Prerequisites

### Host system packages

Install all required packages.

Ubuntu 24.04:

```bash
sudo apt-get update && sudo apt-get install -y \
  build-essential \
  python3.12-dev \
  python3.12-venv \
  xvfb \
  libopencv-dev \
  libeigen3-dev
```

Ubuntu 26.04 ships Python 3.14, which the pinned test dependencies (`numpy`,
`open3d`) have no wheels for. Install the system packages and a user-local
Python 3.12:

```bash
sudo apt-get update && sudo apt-get install -y \
  build-essential \
  xvfb \
  libopencv-dev \
  libeigen3-dev
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv python install 3.12
```

`make setup-pytest` creates `tests/.venv` with `python3.12` (falling back to
`python3`) found on `PATH`; override it with
`make setup-pytest TESTS_PYTHON=/path/to/python3.x`. The target reuses an
existing venv only if it runs Python 3.11 or 3.12 and pip works; otherwise
it recreates the venv with a supported interpreter.

**Note:** Firefox must be set up separately (see [Firefox Setup](#firefox-setup) below).

### Firefox Setup

The UI tests need a real Firefox binary: Snap Firefox does not work with Selenium.
Install `firefox-esr` from the Mozilla team PPA. The test harness prefers it over the
Snap `firefox`, so both can stay installed (an upgrade from 24.04 to 26.04 reinstalls
the Snap).

**Manual setup**

For Ubuntu 24.04+ (including 26.04):

```bash
sudo add-apt-repository -y ppa:mozillateam/ppa
sudo apt-get update && sudo apt-get install -y firefox-esr
```

Verify Firefox is installed correctly:

```bash
firefox-esr --version  # Should show Mozilla Firefox ESR
```

To use a different Firefox build, set `FIREFOX_BIN=/path/to/firefox`.

### Docker backend

```bash
# Build images, generate secrets, and install the pytest virtualenv
SUPASS=change_me make && make setup-tests
```

### Kubernetes backend

In addition to the Docker prerequisites, the following tools must be installed
and available on `PATH`:

| Tool      | Purpose                        |
| --------- | ------------------------------ |
| `kind`    | Creates the local KinD cluster |
| `kubectl` | Manages Kubernetes resources   |
| `helm`    | Deploys the Scenescape chart   |

The Python dependencies are installed automatically by `make setup-pytest`.
These include the Kubernetes Python client used by Manager startup unit tests.

The Kubernetes backend creates a fully self-contained KinD cluster, deploys
Scenescape via the Helm chart, and tears the cluster down at the end of the
test session.

### Non functional tests

For `non_functional/test_build_time_and_size.py` test to work correctly, user needs to have [containerd snapshotter feature](https://docs.docker.com/engine/storage/containerd/#enable-containerd-image-store-on-docker-engine) enabled in their docker config.

## Running tests

Tests are orchestrated by pytest. The `scenescape_env` fixture in
`tests/conftest.py` manages Docker Compose lifecycle (start, readiness polling,
container log collection, teardown). By default, container logs are collected
only for failed tests. Use `--collect-container-logs {failed,all,none}` to
change this behavior. Test specs are defined in the individual test
modules as Python dataclasses.

### Cognitive complexity

Install only the pinned analyzer from the repository root, using an activated
Python 3.11+ virtual environment:

```bash
python3 -m pip install "$(grep '^complexipy == ' .github/resources/requirements.txt)"
make complexity-check
make complexity-check SERVICE=analytics
```

The root Makefile lists the first-party application trees, grouped by service
(including both controller trees and model_download). Tests, migrations,
generated/protobuf code, vendored relocation code and non-application trees are
excluded via the root `pyproject.toml`. Each service reports independently; the
full command prints all violations before returning non-zero if any service fails.
Each violation identifies the service, file, line, function and cognitive
complexity score. A bare `complexipy` uses the same exclusions and limit, but
does not apply the repository's legacy baseline.

To see the scores themselves (not only violations), generate a report, similar
to a coverage report:

```bash
make complexity-check-report                # all services
make complexity-check-report SERVICE=controller COMPLEXITY_TOP=50
```

It prints a per-service table (function count, total, mean and maximum score,
functions above 12, split into tolerated `Legacy` baseline entries and `Fail`)
followed by the highest-scoring functions. The full output is written to
`build/complexity/` (override with `COMPLEXITY_REPORT_DIR`): `summary.txt`
and `functions.tsv`, which lists every measured function with its service,
location, score, allowed limit and status. The report is informational and does
not fail on violations; `make complexity-check` remains the enforcing gate.

The limit is **12 per function or method** (13 fails). The committed
`.github/resources/cognitive-complexity-baseline.txt` contains tab-separated
repository-relative paths, complexipy qualified names (`Class::method`) and
maximum scores for existing offenders only. Scores must match their recorded
maxima exactly (duplicate qualified names have a `[1]`, `[2]`, etc. suffix):
new or worsened offenders fail, and deleted or simplified offenders require
deleting or lowering their baseline entry. If a function drops
to 12 or below, remove its entry. Never regenerate the baseline to accept new
violations, add an allowance, raise a maximum, or use inline suppressions.
Nested functions are also measured independently with complexipy's Python API
and use qualified names such as `Class::method::inner`; their enclosing functions
retain complexipy's original scores.

Baseline edits are also compared against committed `HEAD` locally and the pull
request base commit in CI. To check against a different existing base commit
locally, use `COMPLEXITY_BASE_REF=<commit> make complexity-check`.
The reusable Cognitive Complexity workflow runs unconditionally from pre-merge
and fails on any violation; it is separate from optional lint checks.

### Residual resource cleanup

Before any setup work, each session removes the containers, networks and volumes of any
`test-<id>-<profile>` compose project left over from a previous run.

### Running tests via make

Use make targets from the repository root.

```bash
# Run all basic acceptance tests
make run_basic_acceptance_tests

# Run standard tests (functional + UI)
make run_standard_tests

# Run all functional tests
make run_functional_tests

# Run all UI/Selenium tests
make run_ui_tests

# Run all unit tests
make run_unit_tests
```

Observation Processor cache and projection tests are part of the unit suite.
They mock the frustum projection kernel so its behavior is covered by the
library's own tests. `make run_unit_tests` generates the Observation Processor
protobuf bindings with the test virtualenv for the duration of the pytest run.
Existing generated bindings are restored, and newly generated files are removed
afterward.

### OpenAPI schema drift checks

```bash
# Manager: Schemathesis contract tests against the in-proces Django app
make check-manager-contract

# Autocalibration: Schemathesis contract tests against the in-process Flask app
make check-autocalibration-contract

# Mapping: Schemathesis contract tests against the in-process Flask app
make check-mapping-contract
```

In pre-merge CI, the **Check OpenAPI Contracts** job runs only the checks for
services whose implementation, contract tests, or committed OpenAPI specifications
changed. Changes to shared contract dependencies or the BAT workflow run all three
checks. Spec-only changes do not start the BAT job.

### Running tests via pytest directly

Run from the **repository root**:

```bash
# Activate the venv
source tests/.venv/bin/activate

# ── Docker backend (default) ───────────────────────────────────────────────

# Run a single test by its pytest ID (use underscores)
pytest -k mqtt_roi

# Run all functional tests
pytest tests/functional

# Run all unit tests
pytest tests/sscape_tests

# Run all UI tests
pytest tests/ui

# ── Kubernetes backend ─────────────────────────────────────────────────────

# Run a specific test against Kubernetes
pytest tests/ui/test_out_of_box.py --backend=kubernetes

# Run all Kubernetes-capable tests
pytest --backend=kubernetes

# Run only tests that require Kubernetes
pytest -m kubernetes_only

# Run all tests against both backends (parametrized)
pytest --backend=all

# ── Container log collection ───────────────────────────────────────────────
pytest tests/functional --collect-container-logs failed
pytest tests/functional --collect-container-logs all
pytest tests/functional --collect-container-logs none

```

### Environment variables

| Variable          | Default                   | Backend  | Description                                 |
| ----------------- | ------------------------- | -------- | ------------------------------------------- |
| `SUPASS`          | random                    | both     | Superuser password for the test deployment  |
| `SECRETSDIR`      | `manager/secrets/`        | docker   | Path to the secrets directory               |
| `IMAGE_VERSION`   | `latest`                  | docker   | Docker image tag to use for test containers |
| `FIREFOX_BIN`     | `firefox` (from PATH)     | UI tests | Path to Firefox binary for Selenium tests   |
| `GECKODRIVER_BIN` | `geckodriver` (from PATH) | UI tests | Path to geckodriver binary for Selenium     |

`SECRETSDIR` can be overridden for CI or other constrained filesystems when the
default repo-local `manager/secrets/` path is not writable.

### Log files

Per-test log files are saved automatically:

```
tests/.test_logs/<group>/<test_id>/<test_id>-<timestamp>.log
```

Log content depends on the test outcome:

- **Passing test** — only the raw `print()` output from the test body plus any log records are kept.
- **Failing test** — the full orchestration log is preserved for
  debugging, along with per-container Docker logs in a sibling
  directory (unless `--collect-container-logs=none` is set):

  ```
  tests/.test_logs/<group>/<test_id>/<test_id>-<timestamp>-containers/<service>.log
  ```

Container log collection modes (`--collect-container-logs`):

- `failed` (default): collect container logs only for failed tests.
- `all`: collect container logs for every test.
- `none`: skip container log collection entirely.

Console output is suppressed during teardown. Container-log and cleanup
messages are written to the per-test log file.

## Available test groups

| Make target                  | Description                            |
| ---------------------------- | -------------------------------------- |
| `run_basic_acceptance_tests` | Core smoke tests (functional + unit)   |
| `run_standard_tests`         | Full functional and UI test suite      |
| `run_functional_tests`       | All functional API/MQTT tests          |
| `run_unit_tests`             | All unit tests (standalone containers) |
| `run_unit_tests_coverage`    | Unit tests + per-service coverage gate |
| `run_ui_tests`               | All UI/Selenium tests                  |
| `run_metric_tests`           | Metric tests (Docker-based)            |

For a complete and up-to-date list of all test targets, see the root `Makefile`.

## Unit tests

Unit tests are run with:

```bash
make run_unit_tests
```

or directly with pytest:

```bash
pytest tests/sscape_tests
```

## Test markers

| Marker            | Description                                                    |
| ----------------- | -------------------------------------------------------------- |
| `kubernetes_only` | Test always runs against Kubernetes, regardless of `--backend` |

## Test isolation

Tests that need their own data create it through the `scene_factory` fixture, which removes every
scene and camera it created when the test ends, and deletes any sensor still attached to a scene
it created:

```python
def test_something(scene_factory):
  scene = scene_factory("my-scene", cameras=["my-cam"],
                        map_image="sample_data/HazardZoneScene.png", scale=100.0)
```

Pass `replace=True` when a pre-existing scene or camera with the same name may already exist
(e.g. the seeded Demo scene), since `Scene.name`, `Sensor.name` and `Sensor.sensor_id` are unique.
This renames the existing scene aside (restoring its name on teardown) and borrows its cameras
rather than deleting them, so pre-existing data isn't lost.

The `demo_scene` fixture is built on `scene_factory` and provides a freshly
created `Demo` scene with `camera1`, `camera2` and `camera3`, so it is identical
on every deployment backend. It returns the new scene UID, and confirms the
scene controller's tracker for that scene is warmed up (see
`tests/utils/scene_ready.py`) before returning it.

Tests that mutate seeded data are responsible for cleaning up after themselves.

## Multi-controller hierarchy (functional)

Literal parent + child Scene Controllers on one host use Compose fragments under
`tests/compose/hierarchy/` and `REID_HIER_*` profiles. Agent-oriented fixture
notes: [multi-controller hierarchy fixtures](../.github/skills/testing/references/functional-tests.md#multi-controller-hierarchy-fixtures).
Deployment guide: [Deploy Multiple Controllers on One Host](../docs/user-guide/how-to-guides/build-a-scene/deploy-multi-controller-on-one-host.md).

## Controller PTZ pose consumption (functional)

`PTZ_ENFORCE` and `PTZ_SHADOW` run the stack with the Scene Controller in
enforcing or shadow PTZ mode (`tests/compose/compose.scene-ptz*.yml`, bounds in
`tests/compose/ptz/`). The tests publish PoseContexts through the broker with the
Positioning credentials for `test-source`, the camera in
`tests/compose/positioning-assignments.json`, using
`tests/functional/ptz_pose_publisher.py`:

```bash
pytest tests/functional/test_controller_ptz_dwell.py tests/functional/test_controller_ptz_shadow.py
```

They create PTZ cameras through Manager, which requires
`PTZ_CALIBRATION_RESIDUAL_THRESHOLD_PX` (the test stack defaults it to `10`).

## Using the VS Code Test Extension

The workspace is pre-configured for the **Python Testing** extension
(`ms-python.python`). Tests are discovered automatically from the `tests/`
directory.

### Docker backend (default)

Use the tests virtual environment so Test Explorer resolves project imports
(`scene_common`, `tests.utils`, etc.) correctly.

1. Ensure dependencies are installed:

```bash
make setup-tests
```

2. In `.vscode/settings.json` (repository root), set Python and pytest paths:

```json
{
  "python.defaultInterpreterPath": "${workspaceFolder}/tests/.venv/bin/python3",
  "python.testing.pytestPath": "${workspaceFolder}/tests/.venv/bin/pytest",
  "python.testing.pytestArgs": ["tests"],
  "python.testing.pytestEnabled": true,
  "python.testing.unittestEnabled": false
}
```

3. Click **Refresh Tests** in the Testing sidebar, then run as normal.

### Kubernetes backend

To run tests against the Kubernetes backend from the Test Explorer, add
`--backend=kubernetes` to the pytest args in your VS Code workspace settings:

1. Open `.vscode/settings.json` (repository root).
2. Add `--backend=kubernetes` to `python.testing.pytestArgs`:

   ```json
   {
     "python.defaultInterpreterPath": "${workspaceFolder}/tests/.venv/bin/python3",
     "python.testing.pytestPath": "${workspaceFolder}/tests/.venv/bin/pytest",
     "python.testing.pytestArgs": ["tests", "--backend=kubernetes"],
     "python.testing.pytestEnabled": true,
     "python.testing.unittestEnabled": false
   }
   ```

3. Click **Refresh Tests** in the Testing sidebar, then run as normal.

### Running both backends

Set `--backend=all` to parametrize every test across Docker and Kubernetes in
a single session. Each test appears in the Test Explorer as
`test_name[docker]` and `test_name[kubernetes]`.
