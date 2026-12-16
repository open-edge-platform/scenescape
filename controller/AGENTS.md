<!--
SPDX-License-Identifier: Apache-2.0
(C) 2026 Intel Corporation
-->

# Scene Controller Service - AI Agent Guide

## Service Overview

The **Scene Controller** is the central runtime state management service for Scenescape. It maintains real-time tracking of objects, cameras, and scenes through MQTT-based sensor fusion, coordinate transformations, and multi-object tracking algorithms. This is the core orchestrator that integrates all other services.

**Primary Purpose**: Maintain real-time scene state by fusing multimodal sensor data, tracking objects across cameras, managing coordinate transformations, and providing unified scene understanding to other services.

**Critical Insight**: Scene Controller stores **runtime state only**—no video data or persistent metadata. Manager handles persistence; Controller handles real-time processing.

## Architecture & Components

### Core Modules

1. **`scene_controller.py`**: Main service controller
   - MQTT message processing and validation
   - Scene lifecycle management
   - Object tracking coordination
   - REST API server
   - gRPC service endpoints
   - Schema validation for incoming messages

2. **`scene.py`**: Scene state management
   - Scene object representation
   - Camera registry and transformations
   - Floor plan and coordinate system management
   - Object collection management
   - Scene configuration (tracking params, coordinate frames)

3. **`tracking.py`**: Multi-object tracking engine
   - Object association across frames
   - Track lifecycle management (new, tracked, lost)
   - Re-identification (ReID) support
   - Kalman filtering for state estimation
   - Maximum unreliable time tracking

4. **`moving_object.py`**: Object representation
   - Position, velocity, acceleration tracking
   - Bounding box management
   - Category and confidence tracking
   - Object metadata (attributes, ReID features)
   - Coordinate transformations

5. **`cache_manager.py`** (shared, in `scene_common/src/scene_common/`): Scene cache
   - Builds `Scene` objects from REST (or JSON files) and indexes them by scene, camera, sensor and remote-child ID
   - `invalidate()` on `CMD_DATABASE`; the next lookup refreshes the cache
   - Also used by Analytics (`scene_cls` selects the scene implementation)

6. **`child_scene_controller.py`**: Hierarchical scene support
   - Parent-child scene relationships
   - Coordinate frame transformations between scenes
   - Object handoff between scenes

7. **`reid.py`**: Re-identification module
   - `ReIDDatabase` ABC (vector DB adapter contract)
   - Shared embedding preparation helpers

8. **`vdms_adapter.py` / `qdrant_adapter.py`**: ReID vector database backends
   - Implement `ReIDDatabase` for VDMS and Qdrant
   - Schema setup, insert, similarity search, persist-attribute lookup
   - Selected at runtime via `REID_DATABASE` (`reid_registry.create_reid_database`)

9. **`reid_constraints.py` / `reid_env.py` / `reid_registry.py`**: Shared TIER 1 constraint builder, `REID_*` environment resolution, and lazy backend lookup

10. **`data_source.py`**: Data source abstraction

- Camera feed management
- RTSP stream handling
- Frame synchronization

11. **`detections_builder.py`**: Detection message processing
    - Parse incoming detector messages
    - Coordinate transformations (image → world)
    - Detection validation and filtering

12. **`observability/`**: Metrics and tracing
    - OpenTelemetry instrumentation
    - Performance monitoring
    - Latency tracking for MQTT handlers

### Dependencies

- **Scene Common**: MQTT/REST clients, geometry (Point, BoundingBox, CoordinateFrame), schema validation
- **Fast Geometry**: C++ extension for high-performance spatial calculations
- **gRPC**: Remote procedure calls for service-to-service communication
- **NumPy**: Numerical operations for tracking
- **OpenCV**: Computer vision utilities (optional, for visualization)

## Communication Patterns

### MQTT Topics

**Subscribes**:

- `detector/<camera_id>`: Object detection messages (JSON schema validation)
- `singleton`: Single-object detections (special case for non-standard detectors)
- `calibration/result/<camera_id>`: Camera calibration updates from Auto Calibration
- `scenescape/positioning/pose/<camera_id>` and `scenescape/positioning/status/<resolver_id>`: PTZ PoseContext and Resolver status, only when a PTZ mode is on and only for PTZ cameras of the loaded scenes that the assignment manifest names
- `cluster/result/<scene_id>`: Cluster analysis results from Cluster Analytics

**Publishes**:

- `tracking/result/<scene_id>`: Tracked object updates with world coordinates
- `scene/status/<scene_id>`: Scene state changes
- `object/<object_id>/update`: Individual object state updates

### REST API

**Base URL**: `https://scene:50001/api/v1/`

**Key Endpoints**:

- `GET /scenes/`: List all scenes
- `POST /scenes/`: Create new scene
- `GET /scenes/{scene_id}`: Get scene details
- `PUT /scenes/{scene_id}`: Update scene configuration
- `DELETE /scenes/{scene_id}`: Delete scene
- `GET /scenes/{scene_id}/objects`: Query tracked objects
- `POST /scenes/{scene_id}/cameras`: Add camera to scene
- `PUT /scenes/{scene_id}/cameras/{camera_id}`: Update camera calibration
- `GET /health`: Health check

**Authentication**: TLS mutual auth (client certificates)

### gRPC Service

- Complementary to REST for service-to-service calls
- Defined in `proto/` files (if exists)
- Higher performance for frequent operations

## Development Workflows

### Building the Service

```bash
# From root directory
make controller                         # Build image (alias: scene)
make -C controller rebuild              # No-cache rebuild of this image only
make rebuild-core-images                # Clean + rebuild core images only (no volume/secret wipe)
make build-core                         # Build all core services
```

### Running Locally

```bash
# Start with docker-compose
docker compose up -d scene

# View logs
docker compose logs scene -f

# Debug with verbose logging
docker compose up scene -e LOG_LEVEL=DEBUG

# Interactive shell
docker compose exec scene bash
```

## Key Configuration

### Environment Variables

- `MQTT_BROKER`: MQTT broker address (default: `mosquitto:8883`)
- `REST_PORT`: REST API port (default: `50001`)
- `GRPC_PORT`: gRPC service port (default: `50051`)
- `LOG_LEVEL`: `DEBUG`, `INFO`, `WARNING`, `ERROR`
- `SCHEMA_FILE`: Path to JSON schema definitions
- `TRACKER_CONFIG`: Path to tracker configuration JSON
- `CONTROLLER_ENABLE_METRICS`: Enable OpenTelemetry metrics (true/false)
- `CONTROLLER_ENABLE_TRACING`: Enable OpenTelemetry tracing (true/false)
- `CONTROLLER_EXPERIMENTAL_OBSERVATION_PROCESSOR` (or `--experimental-observation-processor`) with `CONTROLLER_OBSERVATION_PROCESSOR_HOST` / `_PORT`: experimental observation processor (`controller.observation_processor`); optional `_MODE` (`auto`), `_TIMEOUT_MS` (`50`), `_INSECURE` (`false`), `_CA_CERT`. gRPC stubs (`scenescape_api`) are generated at image build time and in `tests/sscape_tests/observation_processor/conftest.py`
- `CONTROLLER_PTZ_ENABLED` / `CONTROLLER_PTZ_SHADOW_MODE`: PTZ pose consumption, both off by default and mutually exclusive. Settings and bounds live in `ptz-consumer-config.json` and `positioning-assignments.json` (`--ptz_config_file`, `--positioning_assignments_file`), read only when a mode is on. Startup fails on an invalid combination, including with `--rewriteAllTime` / `--rewriteBadTime`. Code is in `controller/src/controller/ptz/`; see `docs/user-guide/microservices/controller/ptz-pose-consumption.md`.
- `REID_DATABASE`: ReID vector backend (`VDMS` default, or `QDRANT`) — the only backend selector
- Shared connection/tuning (same for every backend): `REID_HOSTNAME` (`reid.scenescape.intel.com`), `REID_PORT` (`55555`), `REID_USE_TLS` (`true`), `REID_API_KEY`, `REID_CONFIDENCE_THRESHOLD`, `REID_CA_CERT`, `REID_CLIENT_CERT`, `REID_CLIENT_KEY`, `REID_DESCRIPTOR_TTL_SECS` (`86400`), `REID_PURGE_INTERVAL_SECS` (`300`) (see `controller.reid_env`)
- `reid_env` parses strictly: out-of-range ports/thresholds/TTL/purge intervals and unrecognized booleans raise `ValueError` naming the variable and value. Read new typed settings through `_env_int` / `_env_float` / `_env_bool` rather than calling `int()` / `os.getenv` at the call site, so bad config fails at startup instead of degrading behaviour later.
- Certificates: `make init-secrets` / `tools/certificates` generates shared `scenescape-reid` (client) and `scenescape-reid-s` (server) material — not per-backend cert names

User-facing switch steps: `docs/user-guide/other-topics/how-to-enable-reidentification.md` (VDMS → Qdrant).

### Configuration Files

1. **`src/schema/`**: Shared JSON schemas used by the controller (currently `metadata.schema.json`)

2. **Tracker Configuration** (`config/tracker-config.json`, read by `SceneController.extractTrackerConfigData`; documented in `docs/user-guide/microservices/controller/how-to-configure-tracker.md`):

```json
{
  "max_unreliable_time_s": 1.0,
  "non_measurement_time_dynamic_s": 0.8,
  "non_measurement_time_static_s": 1.6,
  "time_chunking_enabled": true,
  "time_chunking_rate_fps": 10,
  "suspended_track_timeout_secs": 60.0
}
```

Optional keys: `effective_object_update_rate` (Immediate mode, `config/tracker-config-immediate.json`) and `persist_attributes`. The optional top-level `filter` block (`process_noise`, `base_measurement_noise`, `init_state_covariance`) sets the Kalman filter noise settings at startup; without it both the Controller and the Tracker service use `rv.tracking.PRODUCTION_*` (see "Kalman filter settings" in `src/robot_vision/README.md`), and `association.birth_cluster_radius_m` sets the birth-clustering radius.

## Extending ReID Vector Database Backends

Use this when adding a third (or replacement) vector store besides VDMS and Qdrant.

### Contract

1. **Subclass `controller.reid.ReIDDatabase`** and implement the abstract methods:
   - `connect`, `addEntry`, `getPersistedAttributes`, `findMatches`
   - Schema hooks: `_schemaResourceLabel`, `_tryCreateSchema`, `_readSchemaMarker`,
     `_persistSchemaMarker`, `findSchemaMetadata`
2. **Call `super().__init__(set_name=..., similarity_metric=..., dimensions=..., confidence_threshold=...)`** first — it sets shared state (including schema locks) that inherited helpers read. Prefer `dimensions=None` and let `UUIDManager`/`ensureSchema` infer at runtime.
3. **Reuse the base schema lifecycle** — do not reimplement `ensureSchema` / `ensureSchemaInner` / `findSchema` / `findSchemaDetails` / `_writeSchemaMarker` / `_initializeSchemaOnConnect`. Override `_afterSchemaVerified` only when the backend needs post-verify work (Qdrant uses it for payload indexes). There is no separate `addSchema` API; create/verify goes through `ensureSchema`.
4. **Reuse shared helpers** from the base class — do not reimplement them:
   - `prepareReidDict` / `prepareReidVector` / `_prepareReidVectors` for embedding preparation
   - `_buildEntryProperties` / `_decodeLatestPersist` for entry metadata and persist payloads
   - `_buildQueryConstraints` for TIER 1 metadata filters (wraps `controller.reid_constraints.build_query_constraints`)
   - `_normalizeSimilarityScore` / `_entitiesFromNormalizedScores` / `_usesInnerProductMetric` for metric-aware score handling
   - `_resolveSetName` so omitted `set_name` always means `self.set_name`
   - Constants/helpers from `controller.reid_constants` (`SCHEMA_NAME`, metrics, reserved keys)
   - Connection/tuning from `controller.reid_env` (`REID_*` getters) — do **not** invent backend-prefixed env vars (`MYDB_HOSTNAME`, etc.)
5. **Register the backend** in `controller.reid_registry._BACKENDS`. Entries are `(module path, class name)` strings so the adapter module — and its client library — is imported only when that backend is selected. Do not import the adapter into the registry at module scope, and do not add the class anywhere else; `create_reid_database` is the only production construction path.

```python
_BACKENDS = {
  "VDMS": ("controller.vdms_adapter", "VDMSDatabase"),
  "QDRANT": ("controller.qdrant_adapter", "QdrantDatabase"),
  "MYDB": ("controller.mydb_adapter", "MyDatabase"),  # REID_DATABASE=MYDB
}
```

6. **Reuse shared connection defaults** from `controller.reid_env` (`reid.scenescape.intel.com:55555`, TLS on, `scenescape-reid*` cert paths). Do not add per-backend hostname/port/TLS defaults — only `REID_DATABASE` differs by backend.

7. **Honor shared descriptor retention** from `REID_DESCRIPTOR_TTL_SECS` / `descriptor_ttl_secs`:
   - Retention is a coarse memory bound: descriptors stay matchable until physically purged
   - Override `_applyRetentionProperties()` to attach store-native expiry metadata (Qdrant `expires_at`, VDMS `_expiration`)
   - Override `purgeExpired()` for client-driven reclaim. Do not invent a backend-only TTL env var
   - Do not filter expired rows out of `findMatches` / `getPersistedAttributes`; reclaim happens on the shared purge interval

### Behavioral expectations

- **`findMatches`**: Return a list (one entry per valid query vector) of entity dicts with at least `uuid`, `rvid`, and `_distance` (canonical float scores for the active metric). Preserve empty inner lists for failed/empty searches so majority voting keeps a stable denominator. Convert store-native scores in the adapter before `_entitiesFromNormalizedScores` — Qdrant's `_toSimilarityScore` is the reference example. Expired-but-not-yet-purged descriptors remain eligible for matching.
- **`getPersistedAttributes`**: Return the latest persist payload for a UUID (by `persist_timestamp`), or `{}` if none. Prefer `_decodeLatestPersist` on normalized dict records. Expired-but-not-yet-purged entries remain visible.
- **`addEntry` / persist**: Use `_buildEntryProperties`. Persist dicts must include `timestamp`. Reserved keys (`uuid`, `rvid`, `type`, `persist`, `persist_timestamp`, `expires_at`, `_expiration`) cannot be overwritten by metadata.
- **`purgeExpired`**: Safe to call periodically from the process-wide purge owner in `UUIDManager` (started on `connectDatabase`). Return a deleted count when known, else `0`/`None`. No-op when TTL is disabled (`descriptor_ttl_secs == 0`).
- **Metrics**: Controller config uses `L2` / `COSINE`; adapters map to store-native distance (e.g. Qdrant DOT for IP/COSINE path). Keep score validation consistent with `uuid_manager` thresholds via `reid_constants.normalize_similarity_score`.
- **Schema markers / versioning**: Implement the create/marker hooks so the shared `ensureSchemaInner` create-first + marker/metadata verification pattern keeps multi-instance controllers from silently diverging on dimensions/metric. Marker write failures must raise.

### Tests and deployment

- Unit tests under `tests/sscape_tests/<adapter>/` (interface, schema, insert, match, persist).
- Functional: extend `tests/functional/reid_backend.py` and a Compose profile (see `tests/utils/profiles.py` `REID_QDRANT` / `compose.qdrant.yml` / `compose.scene-reid-qdrant.yml`).
- Sample deploy override pattern: one backend per override, exposed as the
  logical `reid` service (see `sample_data/compose/compose.vdms-override.yml`
  and `sample_data/compose/compose.qdrant-override.yml`).
- Document user switch steps in `docs/user-guide/other-topics/how-to-enable-reidentification.md` and env vars in `docs/user-guide/microservices/controller/Extended-ReID.md`.

Reference implementations: `vdms_adapter.py`, `qdrant_adapter.py`.

## Code Patterns

### Initializing Scene Controller

```python
from controller.scene_controller import SceneController

controller = SceneController(
    mqtt_broker="mosquitto:8883",
    rest_url="https://scene:50001",
    schema_file="config/schema/detector.json",
    tracker_config="config/tracker.json"
)

# Start MQTT listening and REST API
controller.start()
```

### Processing Detector Messages

```python
from controller.detections_builder import DetectionsBuilder

# Parse detector message
detections = DetectionsBuilder.from_mqtt_message(
    message_payload,
    camera_id,
    scene
)

# Transform to world coordinates
world_detections = []
for det in detections:
    world_pos = camera.transform_to_world(det.position_image)
    det.position_world = world_pos
    world_detections.append(det)
```

### Object Tracking

```python
from controller.tracking import Tracker

tracker = Tracker(
    max_unreliable_time=2.0,
    association_threshold=0.5
)

# Update tracker with new detections
tracked_objects = tracker.update(detections, timestamp)

# Get active tracks
active = [obj for obj in tracked_objects if obj.is_active()]

# Handle lost tracks
for obj in tracked_objects:
    if obj.state == "lost":
        print(f"Object {obj.id} lost at {obj.last_seen}")
```

### Coordinate Transformations

```python
from scene_common.geometry import Point, CoordinateFrame

# Define camera coordinate frame
camera_frame = CoordinateFrame(
    origin=Point(0, 0, 3),          # Camera position in world
    rotation=rotation_matrix,        # Camera orientation
    parent=scene.world_frame
)

# Transform image point to world
image_point = Point(320, 240, 0)    # Pixel coordinates
world_point = camera_frame.transform_to(image_point, scene.world_frame)
```

### Schema Validation

```python
from scene_common.schema import SchemaValidation

# Load schema
validator = SchemaValidation("config/schema/detector.json")

# Validate incoming message
is_valid, errors = validator.validate(message_data)
if not is_valid:
    print(f"Validation errors: {errors}")
    return

# Process valid message
process_detection(message_data)
```

## Common Tasks

### Adding New Object Type

1. Update detector schema: `config/schema/detector.json` (add category)
2. Update `moving_object.py` if special handling needed
3. Configure tracking parameters for new category in tracker config
4. Add tests: `tests/sscape_tests/controller/test_new_category.py`
5. Update documentation

### Implementing Custom Tracker

```python
# Create new tracker module
from controller.tracking import Tracker

class CustomTracker(Tracker):
    def associate_detections(self, detections, tracks):
        # Custom association logic (e.g., Hungarian algorithm)
        associations = {}
        for det in detections:
            best_match = self.find_best_match(det, tracks)
            if best_match:
                associations[det.id] = best_match.id
        return associations

    def update_track(self, track, detection):
        # Custom state update (e.g., different motion model)
        track.position = detection.position
        track.velocity = self.compute_velocity(track, detection)
        track.last_seen = detection.timestamp
```

### Debugging Tracking Issues

1. Enable observability: `CONTROLLER_ENABLE_METRICS=true`, `CONTROLLER_ENABLE_TRACING=true`
2. Log tracking events: `LOG_LEVEL=DEBUG`
3. Visualize tracks: Use visualization tools in `controller/tools/`
4. Check association thresholds: May be too strict/loose
5. Verify camera calibration: Inaccurate calibration → bad world coordinates

### Modifying REST API

```python
# In scene_controller.py, add new endpoint
from flask import Flask, jsonify, request

@app.route('/api/v1/scenes/<scene_id>/export', methods=['GET'])
def export_scene(scene_id):
    scene = controller.get_scene(scene_id)
    if not scene:
        return jsonify({"error": "Scene not found"}), 404

    export_data = {
        "scene_id": scene.id,
        "cameras": [cam.to_dict() for cam in scene.cameras],
        "objects": [obj.to_dict() for obj in scene.objects]
    }
    return jsonify(export_data), 200
```

## Integration Points

### Auto Calibration

- Receives camera calibration via MQTT: `calibration/result/<camera_id>`
- Updates camera intrinsics/extrinsics in scene
- Triggers coordinate frame recalculation
- May pause tracking during recalibration

### Manager Web UI

- Manager calls Scene Controller REST API for real-time data
- Scene Controller does NOT persist to database—Manager does
- Flow: User creates scene in Manager → Manager calls Scene Controller API → Scene Controller initializes runtime state

### Cluster Analytics

- Receives cluster results via MQTT: `cluster/result/<scene_id>`
- Integrates cluster information with object tracking
- May adjust tracking based on cluster membership

### DL Streamer Pipeline

- DL Streamer publishes detections to MQTT
- Scene Controller subscribes and processes
- No direct communication—MQTT as intermediary

### Mapping Service

- Potential: Scene Controller provides object positions for mapping
- Mapping service provides camera poses for calibration
- Future integration point

## File Structure

```
controller/
├── Dockerfile                          # Container build
├── Makefile                            # Build rules
├── requirements-runtime.txt            # Python dependencies
├── requirements-buildtime.txt          # Build-time dependencies
├── src/
│   ├── controller/
│   │   ├── scene_controller.py        # Main controller
│   │   ├── scene.py                   # Scene state
│   │   ├── tracking.py                # Tracking engine
│   │   ├── moving_object.py           # Object representation
│   │   ├── child_scene_controller.py  # Hierarchical scenes
│   │   ├── reid.py                    # ReIDDatabase ABC + embedding helpers
│   │   ├── reid_constants.py          # Shared ReID constants
│   │   ├── reid_constraints.py        # Shared TIER 1 constraint builder
│   │   ├── reid_env.py                # Shared REID_* environment resolution
│   │   ├── reid_registry.py           # Backend registry (lazy adapter lookup)
│   │   ├── vdms_adapter.py            # VDMS ReID backend
│   │   ├── qdrant_adapter.py          # Qdrant ReID backend
│   │   ├── data_source.py             # Camera feeds
│   │   ├── detections_builder.py      # Detection parsing
│   │   ├── time_chunking.py           # Temporal processing
│   │   ├── ptz/                       # PTZ PoseContext consumption (config, registry, ingress, shadow)
│   │   ├── uuid_manager.py            # ID generation + ReID tracking state
│   │   └── observability/             # Metrics/tracing
│   ├── robot_vision/                  # Robot-specific extensions
│   ├── schema/                        # JSON schemas
│   └── setup.py                       # Package setup
├── config/
│   ├── schema/                        # Message schemas
│   └── tracker.json                   # Tracker configuration
├── docs/
│   └── user-guide/
│       ├── overview.md                # Architecture docs
│       ├── get-started.md             # Quick start
│       ├── How-to-build-source.md     # Build instructions
│       └── api-docs/
│           └── scene-controller-api.yaml  # OpenAPI spec
└── tools/                             # Utilities (visualization, etc.)
```

## Troubleshooting

### Common Issues

1. **Objects not tracking across frames**
   - Check `max_unreliable_time` (may be too short)
   - Verify `association_threshold` (may be too strict)
   - Ensure camera calibration accurate
   - Check detection consistency (IDs, timestamps)

2. **MQTT message validation failures**
   - Compare message format to schema: `config/schema/detector.json`
   - Check for missing required fields
   - Verify data types (numbers vs. strings)
   - Enable debug logging to see validation errors

3. **Coordinate transformation errors**
   - Verify camera calibration loaded correctly
   - Check coordinate frame definitions
   - Ensure parent-child frame relationships correct
   - Test transformations with known points

4. **Performance degradation with many objects**
   - Enable caching: Use `cache_manager.py`
   - Reduce tracking frequency (skip frames)
   - Prune lost tracks more aggressively
   - Consider spatial indexing for large scenes

### Logs & Diagnostics

```bash
# Service logs
docker compose logs scene --tail 100

# MQTT message inspection
docker compose exec mosquitto mosquitto_sub -t 'detector/#' -v

# Check REST API
curl -k https://localhost:50001/api/v1/scenes/

# Performance metrics (if enabled)
curl -k https://localhost:50001/metrics

# Container resource usage
docker stats scene
```

## Performance Considerations

### Optimization Strategies

1. **Fast Geometry**: Use C++ `fast_geometry` extension for spatial operations
2. **Caching**: Enable `cache_manager` for frequently accessed data
3. **Batch Processing**: Process multiple detections together
4. **Frame Skipping**: Track every N frames for less critical objects
5. **Spatial Indexing**: Use KD-tree for nearest neighbor searches
6. **Asynchronous I/O**: Non-blocking MQTT handlers

### Scalability Limits

- **Objects**: ~1000 concurrent objects per scene (hardware-dependent)
- **Cameras**: ~50 cameras per scene (MQTT bandwidth limited)
- **Scenes**: ~10 active scenes per controller instance
- **Message Rate**: ~1000 detection messages/second (depends on validation complexity)

### Hardware Recommendations

- **CPU**: 4+ cores (8+ for heavy tracking)
- **RAM**: 8GB minimum, 16GB recommended
- **Network**: Low latency to MQTT broker (<10ms)
- **Storage**: Minimal (no persistence)—mostly for logs

## Testing Checklist

When modifying the service, verify:

- [ ] Unit tests pass: `make run_unit_tests`
- [ ] Cognitive complexity passes: `make complexity-check SERVICE=controller`
- [ ] Functional tests pass: `make run_functional_tests`
- [ ] MQTT messages validated correctly against schemas
- [ ] Object tracking maintains IDs across frames
- [ ] Coordinate transformations accurate (test with known points)
- [ ] REST API endpoints return correct status codes
- [ ] Performance metrics show acceptable latency (<100ms per message)
- [ ] Memory usage stable over time (no leaks)
- [ ] Service recovers from MQTT broker restart

## Observability

### Metrics (OpenTelemetry)

Enable with: `CONTROLLER_ENABLE_METRICS=true`

**Key Metrics**:

- `mqtt_message_processing_time`: Latency per message type
- `object_count`: Number of tracked objects per scene
- `tracking_associations`: Successful/failed associations
- `detection_rate`: Detections per second per camera

**Time-chunking counters** (emitted only when `time_chunking_enabled: true`):

- `scenescape_controller_time_chunking_duplicated_cameras`: buffered camera frames overwritten before dispatch
- `scenescape_controller_time_chunking_unique_cameras`: distinct cameras dispatched per non-empty chunk
- `scenescape_controller_time_chunking_non_empty_chunks`: dispatch intervals that had buffered data
- `scenescape_controller_time_chunking_empty_chunks`: dispatch intervals with no buffered data

**Observation processor counter** (experimental observation processor only):

- `scenescape_controller_observation_processor_failed_calls`: camera frames whose observation processor call failed or returned an invalid response (`scene`, `category`, `camera`, `reason`)

### Tracing (OpenTelemetry)

Enable with: `CONTROLLER_ENABLE_TRACING=true`

**Traced Operations**:

- MQTT message handling (end-to-end)
- Object tracking updates
- Coordinate transformations
- REST API requests

### Logging Best Practices

```python
import logging

logger = logging.getLogger(__name__)

# Use appropriate log levels
logger.debug(f"Processing detection: {det_id}")      # Verbose details
logger.info(f"Scene {scene_id} initialized")         # Important events
logger.warning(f"Low confidence detection: {conf}")  # Potential issues
logger.error(f"Tracking failed for object {obj_id}") # Errors
```

## Hierarchy and remote children

- `child_scene_controller.py` + `scene.py`: local vs remote children, retrack,
  transform application, forwarded ReID provenance handling.
- Remote REST payloads may omit `parent`. When creating remote
  `ChildSceneController` instances, inject the enclosing scene uid
  (`_withRemoteChildParent`); at message time `_parentUidForRemoteChild`
  recovers parent if still missing (`scene_controller.py`). Unit coverage:
  `TestSceneControllerRemoteChildParent` in
  `tests/sscape_tests/scenescape/test_scene_controller.py` (NEX-T21933).
- Hierarchy ReID publish policy (`scene_controller._hierarchyReidPublishPolicy`
  / `uuid_manager` write-health / write-confirmed): withhold local reid until
  schema ready and first successful write; per-track `will_enroll` / `enrolled`;
  empty-batch / unhealthy / reid-disable handoffs stop child enrollment;
  confirmed mode survives later write failures. Product details:
  [write authority](../docs/user-guide/how-to-guides/build-a-scene/deploy-multi-controller-on-one-host.md#write-authority-on-the-hierarchy-wire-will_enroll--enrolled);
  design: [ADR 0015](../docs/adr/0015-hierarchy-reid-provenance.md).
- Deployment / single-host multi-controller setup (ports, shared secrets, shared
  or split ReID): [Deploy Multiple Controllers on One Host](../docs/user-guide/how-to-guides/build-a-scene/deploy-multi-controller-on-one-host.md).
- Functional fixtures for that topology: testing skill
  [Multi-controller hierarchy fixtures](../.github/skills/testing/references/functional-tests.md#multi-controller-hierarchy-fixtures).

## Related Documentation

- [User Guide](../docs/user-guide/microservices/controller/controller.md): High-level architecture overview
- [API Reference](../docs/user-guide/microservices/controller/_assets/scene-controller-api.yaml): OpenAPI specification
- [Deploy Multiple Controllers on One Host](../docs/user-guide/how-to-guides/build-a-scene/deploy-multi-controller-on-one-host.md): Single-host remote hierarchy + shared ReID
- [Configure Hierarchy of Scenes](../docs/user-guide/how-to-guides/build-a-scene/configure-hierarchy-of-scenes.md): Local/remote child linking
- [Extended ReID](../docs/user-guide/microservices/controller/Extended-ReID.md): Provenance and enrollment scope
- [Scene Common](../scene_common/): Shared library documentation (geometry, MQTT, etc.)
- [Fast Geometry](../scene_common/src/fast_geometry/): C++ extension documentation
- [Testing Guide](../.github/skills/testing/SKILL.md): Test creation patterns
- [Python Conventions](../.github/skills/python/SKILL.md): Python coding standards
