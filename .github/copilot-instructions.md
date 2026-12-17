# Scenescape AI Agent Instructions

Scenescape is a microservice-based spatial awareness framework for multimodal sensor fusion. This guide enables AI agents to work effectively in this distributed system.

**Current Version**: Read from `version.txt` at repository root

## Product Name and Casing (Always-On)

The product name is **Scenescape** (not `SceneScape`). Use this exact casing in newly generated
code, identifiers, comments, documentation, examples, and user-facing text. Preserve existing
compatibility-sensitive external names only when required; do not use `SceneScape` as the default.

## Licensing Requirements (Critical - All Files)

**CRITICAL - All files must include:**

- SPDX license header: `SPDX-License-Identifier: Apache-2.0`
- Copyright line: `(C) <YEAR> Intel Corporation` (use current year for new files)
- Example:
  ```python
  # SPDX-FileCopyrightText: (C) 2026 Intel Corporation
  # SPDX-License-Identifier: Apache-2.0
  ```
- **Enforcement**: REUSE compliance checking in CI
- Add to new files: `make add-licensing FILE=<filename>`

## Language-Specific Skills (Load On-Demand)

Consult these based on the code you're working with:

- **Python** (`.github/skills/python/SKILL.md`): Coding standards, imports, patterns
  - **CRITICAL**: 2 spaces for indentation (checked by `make indent-check`)
- **JavaScript** (`.github/skills/javascript/SKILL.md`): Frontend conventions
- **Shell** (`.github/skills/shell/SKILL.md`): Bash scripting guidelines
- **C++** (`.github/skills/cpp/SKILL.md`): C++ coding standards (style, naming, API design, error handling, performance, unit tests)
- **Makefile** (`.github/skills/makefile/SKILL.md`): Build system conventions
- **Testing** (`.github/skills/testing/SKILL.md`): Test creation frameworks
- **External-source adapters** (`.github/skills/external-source-adapter/SKILL.md`): Converter scripts for the Scene Controller `external_source` MQTT contract (read the skill before writing publishers)
- **SceneScape upgrades** (`.github/skills/scenescape-upgrade/SKILL.md`): Release upgrades, backup/restore, database migrations, certificate renewal, rollback, and Kubernetes readiness guardrails

### Skills Caching Strategy

Skills are loaded on-demand based on task context to optimize token usage:

**Pre-Cached (Always Available)**:

- `copilot-instructions.md` (this file, always loaded)
- `.github/skills/python/SKILL.md` (high frequency, pre-cached)
- `.github/skills/documentation-how/SKILL.md` (high frequency, pre-cached)

**Loaded Automatically on Demand**:

- `.github/skills/testing/SKILL.md` - Loaded when creating or modifying tests
- `.github/skills/test-verification-gate/SKILL.md` - Loaded when running tests or diagnosing a failing test
- `.github/skills/javascript/SKILL.md` - Loaded when `.js` files are being edited
- `.github/skills/shell/SKILL.md` - Loaded when `.sh` files are being edited
- `.github/skills/cpp/SKILL.md` - Loaded when `.cpp`/`.hpp` files are being edited
- `.github/skills/makefile/SKILL.md` - Load for Makefile or build system changes, and when implementing or reviewing a new service or container image (including GitHub PR reviews), even if no Makefile or workflow is changed. Apply its "New Service Build And Publish Gate".

Skills are detected and loaded based on file type, task keywords, and context signals. Explicitly request a skill if the auto-detection doesn't load it.

When adding a service, ask the user before adding build-and-publish workflow integration; follow the Makefile skill for the publishing decision and implementation steps.

For GitHub PR reviews adding a service, always signal missing `.github/workflows/build-and-publish.yml` integration with an inline comment, including experimental services and intentional exclusions. Ask for the publishing decision when undocumented; treat documented exclusions as informational, not a requirement to publish. Use the Makefile skill for the detailed checklist and comment example.

### Instruction Placement Policy (Critical)

- Prefer skill files under `.github/skills/` for detailed procedural rules.
- Keep this file focused on high-level routing and references to canonical skill documents.
- Avoid duplicating policy/checklist text across this file and skills.
- If overlap is found, retain one canonical source and replace duplicates with a short pointer.
- Service/component agent guides must be named exactly `AGENTS.md` (all caps). Never create `Agents.md` or `agents.md`; coding-agent harnesses discover only `AGENTS.md`.

### Component Guides (Critical)

Before changing code in a component, read the `Agents.md` in that component's directory (search
upward from the edited paths), for example `tracker/Agents.md`. It holds the component's build,
configuration, test, and performance rules; skills do not repeat them. Not every folder has one.

## Change Scope (Always-On)

- **Extend, don't duplicate.** Find the code that already owns the behavior and extend it
  rather than building a parallel implementation.
- **Keep the diff focused.** Make the smallest coherent change that fully solves the problem;
  leave unrelated code untouched.
- **Apply Occam's razor.** Don't add a class, interface, configuration option, or dependency
  unless the current requirement needs it.

## Security Defaults (Always-On)

Apply secure-by-default behavior across all code generation, changes, and reviews, regardless of language or component.

- Prefer least privilege across code, services, identities, file permissions, APIs, containers, and workflows; avoid insecure defaults.
- Treat all external input as untrusted and validate format, type, range, and length at trust boundaries.
- Never hard-code or introduce secrets, credentials, keys, tokens, or passwords in source, tests, configs, or templates; use environment variables or approved secret-management mechanisms.
- Avoid exposing sensitive data in logs, traces, errors, metrics, or test artifacts.
- Prevent injection vulnerabilities by avoiding unsafe string construction and using safe, context-appropriate APIs.
- Prefer trusted, actively maintained dependencies and images; verify sources and pin versions where feasible.
- Avoid deprecated, unmaintained, or ambiguous packages.
- Do not suggest bypassing or weakening existing security checks or validations.
- Keep authorization checks server-side and close to protected resources.
- Avoid unsafe dynamic execution patterns (`eval`, `exec`, untrusted command construction).
- Do not assume trusted inputs, networks, or environments.
- Be explicit about assumptions and limitations.
- Fail safely and visibly.

## AI Output Trust Model

Treat AI-generated output as **untrusted draft code** until reviewed and tested.
Reject suggestions that bypass security controls for convenience or introduce unsafe defaults.

For detailed security review guidance, follow:
`.github/skills/security/SKILL.md`.

## Architecture Overview

**Core Components:**

- **Scene Controller** (`controller/`): Central state management for scenes, objects, cameras via gRPC/REST
- **Manager** (`manager/`): Django-based web UI, REST API, PostgreSQL schema management
- **Auto Camera Calibration** (`autocalibration/`): Computes camera intrinsics/extrinsics from sensor feeds (docker-compose still references as `camcalibration`)
- **DL Streamer Pipeline Server**: Video analytics pipeline integration (external service config in `dlstreamer-pipeline-server/`)
- **Mapping & Cluster Analytics** (`mapping/`, `cluster_analytics/`): Built by `make build-all` (folder targets under `IMAGE_FOLDERS`, e.g. mapping and cluster_analytics); enable in Compose with `--profile mapping` and/or `--profile cluster-analytics`
- **Model Download** (`model_download/`): Manages OpenVINO Zoo model installation

**Message Flow:**

```
Sensors → MQTT (broker) → Scene Controller → Manager/Web UI
           ↓                              ↓
       JSON validation           PostgreSQL (metadata only)
```

**Key Insight**: Scene Controller maintains runtime state (object tracking, camera positions); Manager provides UI/persistence layer. No video/object location data persists in DB—only static configuration.

## Build System Patterns

**Multi-component Docker builds** organized in `common.mk`:

- Each service folder has `Makefile` + `Dockerfile` + `src/` + `requirements-*.txt`
- Parallel build: `JOBS=$(nproc)` (configurable via `make JOBS=4`)
- Shared base image: `scene_common` (required dependency for all services)
- Output: `build/` folder with logs and dependency lists

**Key Targets** (from root `Makefile`):

```bash
make build-core                    # Default: core services (autocalibration, controller, manager, analytics)
make build-all                     # All services (adds mapping, cluster_analytics, tracker)
make rebuild-core-images           # Clean + rebuild core images only (safe after code changes)
make rebuild-core                  # Also removes volumes, secrets, models, .env, and test data — avoid unless intentional
make deploy                        # Start Compose stack; DEPLOY_PROFILES selects profiles (default: controller)
```

**Configuration** via environment/Makefile variables:

- `SUPASS`: Super user password (required for `make deploy` and the demo targets)
- `COMPOSE_PROJECT_NAME`: Container name prefix (default: `scenescape`)
- `BUILD_DIR`: Output folder for logs, dependency lists
- `CERTDOMAIN`: Certificate domain (default: `scenescape.intel.com`)

## Testing Framework

Testing guidance is intentionally centralized in skills to avoid duplication.

- Canonical test authoring and categorization guidance: `.github/skills/testing/SKILL.md` (category details in `testing/references/`)
- Canonical runtime verification and completion rules: `.github/skills/test-verification-gate/SKILL.md`

At this level, only rely on high-level routing:

- Test infrastructure is pytest-based with Docker Compose lifecycle managed in `tests/conftest.py`.
- Prefer root `Makefile` test targets for execution unless a narrower, explicit pytest invocation is required.

### Completion Gate For Test Tasks (Critical)

For runtime test verification requirements, use
`.github/skills/test-verification-gate/SKILL.md`.

### Containerized Test Image Freshness Gate (Critical)

Use `.github/skills/test-verification-gate/SKILL.md` as the single source of truth
for image freshness checks, rebuild-before-test requirements, and retry policy
for containerized test targets.

Service-specific examples belong in each service guide (for controller, see
`controller/AGENTS.md`).

### Required Python Complexity Check

After adding or changing first-party Python application code, run `make complexity-check SERVICE=<name>`
for each touched service, or `make complexity-check` when more than one service is touched.
A non-zero exit must be fixed before the change is finished or pushed.
See the [Python skill](skills/python/SKILL.md#required-complexity-check) for baseline rules.

## Code Patterns & Conventions

**Python Packaging**:

- Each service: `setup.py` at root, source in `src/`, tests alongside
- Shared library: `scene_common/` installed as package dependency (geometry, MQTT, REST client, schema validation)
- Fast geometry: `scene_common/src/fast_geometry/` C++ extension for spatial calculations

**MQTT/PubSub Pattern** (`scene_common.mqtt.PubSub`):

```python
pubsub = PubSub(mqtt_auth, client_cert, root_cert, mqtt_broker, keepalive=60)
pubsub.onMessage = handle_message  # Subscribe with callback
pubsub.publish(topic, json_payload)
```

**Data Validation**:

- Schema validation via `scene_common.schema.SchemaValidation` (JSON schema files in `controller/src/schema/metadata.schema.json`)
- Topics validate against schemas: `"singleton"` (see `analytics/src/analytics/service.py`), `"detector"` (see `controller/src/controller/scene_controller.py`)
- Detector messages: Camera ID in topic → validation against detector schema

**REST/gRPC Communication**:

- REST client: `scene_common.rest_client.RESTClient` (handles auth, certs, timeouts)
- Controller initialization: `SceneController.__init__` requires MQTT broker, REST URL, schema file, tracker config
- Configuration injection: Tracker behavior loaded from JSON config file (max unreliable time, frame rates)

**Observability** (Optional):

- Metrics/tracing: `controller.observability.metrics` module for OTEL instrumentation
- Environment variables: `CONTROLLER_ENABLE_METRICS`, `CONTROLLER_ENABLE_TRACING`, etc.
- Context manager: `metrics.time_mqtt_handler(attributes)` for latency tracking

## Common Developer Workflows

**Modifying a Microservice** (e.g., controller):

1. Edit source in `controller/src/`
2. Rebuild: `make controller` (or `make rebuild-core-images` to clean and rebuild core images only; do not use `make rebuild-core` unless you intend to delete volumes, secrets, models, `.env`, and test data)
3. Restart containers: `docker compose up -d scene` (or full `docker compose up`)
4. Check logs: `docker compose logs scene -f`

**Adding Dependencies**:

- Python: Update `requirements-runtime.txt`, rebuild image
- System: Add to `Dockerfile` RUN section (apt packages)
- Shared lib changes: Rebuild `scene_common`, then dependent services

**Debugging Tests**:

- Run specific test: `pytest tests/sscape_tests/geometry/test_point.py::test_point_init`
- Per-test logs: `tests/.test_logs/<group>/<test_id>/<test_id>-<timestamp>.log`
  (container logs for failures are written to a `...-containers/` sibling directory)
- Container log collection: `--collect-container-logs {failed,all,none}` (default: `failed`)
- Multi-backend: `--backend=docker` (default), `--backend=kubernetes`, `--backend=all`

## Integration Points & Dependencies

**External Services** (docker-compose):

- NTP server: Time sync (required for tracking)
- PostgreSQL: Web UI metadata, scene/camera schemas
- Mosquitto MQTT: Message broker (TLS with certs from `manager/secrets/`)
- MediaMTX: RTSP media server for streaming (demo only)

**Model Installation**:

- `make install-models` → `model_download/` service (OpenVINO Zoo models)
- Models volume: `scenescape_vol-models` (persistent across rebuilds)

**Secrets Management**:

- Generated by `make init-secrets` → `manager/secrets/certs/`, `manager/secrets/django`, `manager/secrets/*.auth`
- Required for TLS and service authentication (passed via docker-compose secrets)
- Can be regenerated with `make clean-secrets && make init-secrets`

**Kubernetes Deployment**:

- Helm chart: `kubernetes/scenescape-chart/`
- Reference: `kubernetes/README.md` for K8s-specific patterns
- Test via `make demo-k8s DEPLOY_PROFILES="controller|tracker|mapping|cluster-analytics|reid"` (space-separated, same variable as the Compose `deploy` target, default: `controller`)
- ReID backend selected by `reid.backend` (`vdms`|`qdrant`), or `REID_BACKEND` for the make targets
- `tracker.enabled=true` deploys Tracker + Analytics and omits the Scene Controller

## File Organization Essentials

- **`Makefile`**: Root orchestrator; includes image build rules, test targets, clean targets
- **`docker-compose.yml`**: Generated deployment compose file for service composition, networking, and volume/secret management (created by `make docker-compose.yml` and parameterized via `.env` and Makefile-passed env vars)
- **`.env`**: Runtime environment (database password, metrics config, COMPOSE_PROJECT_NAME)
- **`scene_common/src/scene_common/`**: Reusable modules (MQTT, REST, geometry, schema, logging)
- **`manager/secrets/`**: TLS certificates, auth tokens (never committed; generated per build)
- **`tests/conftest.py`**: Session-scoped pytest fixtures for Docker Compose lifecycle, test ordering, and environment injection
- **`tests/utils/`**: Test infrastructure (`spec.py`, `profiles.py`, `containers.py`, `log.py`)

## Documentation Requirements (Always-On)

### WHEN to Update Documentation

**Update documentation IMMEDIATELY when making ANY of these changes:**

- Adding new features, services, models, or options
- Modifying APIs, endpoints, or request/response formats
- Changing build targets, Makefile commands, or deployment procedures
- Adding or removing configuration options or environment variables
- Updating dependencies or system requirements
- Changing default behaviors or conventions

### HOW to Update Documentation

**For detailed procedures, see `.github/skills/documentation-how/SKILL.md`.**

This skill contains:

- Service-specific documentation locations (overview, build guides, API specs)
- Detailed update checklist per component
- Examples and patterns for each service type
- Cross-service documentation guidelines

**Quick reference - Key locations:**

- `docs/user-guide/microservices/<service>/<service>.md` - Features and API endpoints
- `docs/user-guide/microservices/<service>/get-started/build-from-source.md` - Build instructions
- `docs/user-guide/how-to-guides/deployment/` - Image preparation and deployment guides (Docker, Kubernetes, demo)
- `<service>/README.md` - Quick start
- `docs/user-guide/` - Cross-service documentation

## Quick Reference: New Service Checklist

When adding a new microservice:

1. Create folder with `Dockerfile`, `Makefile`, `src/`, `requirements-runtime.txt`
2. Source should import from `scene_common` for shared logic
3. Add `setup.py` if needed for local testing
4. Add docker-compose service (network: `scenescape`, depends_on appropriate services)
5. Follow the [Makefile skill's build and publish gate](skills/makefile/SKILL.md#new-service-build-and-publish-gate) for root build registration and release workflow integration
6. Create tests in `tests/sscape_tests/<service>/` with conftest.py fixtures
7. Add test-build target in service Makefile
8. **Update ALL relevant documentation** (overview, build guide, API docs, examples)
