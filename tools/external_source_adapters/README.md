<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# External Source Adapters

Example converters that map a source's native telemetry into the Scene Controller
`external_source` MQTT contract.

Canonical contract (do not duplicate field tables here):
[`docs/user-guide/microservices/controller/data_formats.md`](../../docs/user-guide/microservices/controller/data_formats.md)
(External Source Input Message Format).

How-to:
[`docs/user-guide/how-to-guides/publish-external-source-adapter.md`](../../docs/user-guide/how-to-guides/publish-external-source-adapter.md).

## MAVLink → external_source

[`mavlink_to_external_source.py`](./mavlink_to_external_source.py) reads
`GLOBAL_POSITION_INT` (fallback `GPS_RAW_INT`) and `ATTITUDE` from a MAVLink
connection and publishes `reference_frame: wgs84` poses. Optionally it also
publishes the vehicle as a tracked object at the source local origin
`[0, 0, 0]`, using the same persistent string for `source_id` and `objects[*].id`.

### Requirements

- Python 3.10+
- Scenescape `scene_common` importable (run from a Scenescape environment)
- Target scene geo-calibrated (required for `wgs84` poses)
- `pymavlink`

```bash
pip install -r tools/external_source_adapters/requirements.txt
```

Installs `pymavlink` and `paho-mqtt` (required by `scene_common.mqtt.PubSub`).
The PX4 demo script (`tools/px4_sih_demo/run_demo.sh adapter`) uses an isolated
venv and installs these automatically.

### Configuration (environment)

| Variable                     | Required | Description                                                                               |
| ---------------------------- | :------: | ----------------------------------------------------------------------------------------- |
| `SCENESCAPE_SOURCE_ID`       |   Yes    | Persistent publisher id (topic path + payload `source_id`)                                |
| `SCENESCAPE_MQTT_AUTH`       |   Yes    | `user:password` or path to PubSub JSON auth file (e.g. `manager/secrets/controller.auth`) |
| `SCENESCAPE_ROOT_CERT`       |   Yes    | Path to Scenescape CA certificate                                                         |
| `SCENESCAPE_SCENE_ID`        |    No    | Optional scene hint for ops / manual `CONTROLLER_EXTERNAL_SOURCE_BINDINGS`                |
| `SCENESCAPE_THING_TYPE`      |    No    | MQTT `{thing_type}` segment (default `vehicle`)                                           |
| `SCENESCAPE_OBJECT_CATEGORY` |    No    | Object `category` when publishing self (default = thing type)                             |
| `SCENESCAPE_BROKER`          |    No    | Broker host (default `localhost`)                                                         |
| `SCENESCAPE_BROKER_PORT`     |    No    | Broker port (default `1883`)                                                              |
| `MAVLINK_CONNECTION`         |    No    | pymavlink connection string (default `udp:0.0.0.0:14550`)                                 |
| `MAVLINK_BAUD`               |    No    | Serial baud when using a device path (default `57600`)                                    |
| `PUBLISH_HZ`                 |    No    | Publish rate (default `5`)                                                                |
| `PUBLISH_SELF`               |    No    | `true`/`false` — include vehicle object at origin (default `true`)                        |
| `POSE_EVERY_N`               |    No    | Include pose every N publishes for cache reuse (default `1`)                              |
| `LOG_LEVEL`                  |    No    | Logging level (default `INFO`)                                                            |

### Usage

```bash
export SCENESCAPE_SOURCE_ID="drone-1"   # prefer hardware/MAC-based id in production
export SCENESCAPE_MQTT_AUTH="user:password"
export SCENESCAPE_ROOT_CERT="/path/to/scenescape-ca.pem"
export MAVLINK_CONNECTION="udp:0.0.0.0:14550"
# Optional: export SCENESCAPE_SCENE_ID="<scene-uid>" for binding docs only

python tools/external_source_adapters/mavlink_to_external_source.py
```

Examples of `--connection` / `MAVLINK_CONNECTION` values:

- UDP listen (SITL / GCS forward): `udp:0.0.0.0:14550`
- UDP client: `udpout:127.0.0.1:14550`
- Serial: `/dev/ttyUSB0` (set `MAVLINK_BAUD`)
- TCP: `tcp:127.0.0.1:5760`

### Validate

1. Confirm the target scene has valid geospatial calibration.
2. Watch `scenescape/external/{publisher_id}/{thing_type}` for published JSON.
3. Watch `scenescape/data/scene/{scene_id}/{thing_type}` (or the 3D UI) for the
   object whose `id` matches `SCENESCAPE_SOURCE_ID`.
4. Check Scene Controller logs for pose rejection reasons if nothing appears
   (see Pose Caching in `data_formats.md`).

### PX4 SIH end-to-end demo

For a full walkthrough (Mapbox geospatial scene, ROI, PX4 SIH Docker, and this
adapter), see [`tools/px4_sih_demo/README.md`](../px4_sih_demo/README.md).

### Out of scope

- Scene discovery / multi-scene fan-out
- Detecting other objects from onboard vision (only the vehicle pose/self)
- NMEA (use a separate adapter; MAVLink already carries GNSS in a richer form)

## Marvelmind → external_source

[`marvelmind_to_external_source.py`](./marvelmind_to_external_source.py)
subscribes to the plain MQTT broker that the Marvelmind Dashboard publishes to
(**Settings → MQTT output**) and republishes every hedgehog (mobile beacon)
location as an untracked (`track=false`) object.

The whole Marvelmind installation is one external source. Its static
Marvelmind-to-scene calibration is sent as a `reference_frame: scene` pose and
each hedgehog keeps its raw Marvelmind coordinates, so the Scene Controller
performs the transform. Scene-frame poses are privileged, which is why the
`source_id` must be trusted for positioning. This adapter is unrelated to the
[Positioning service](../../docs/user-guide/microservices/positioning/positioning.md),
which resolves PTZ camera poses. Typical uses are indoor ground truth for
tracking accuracy measurements and emulating an agent (for example a drone
carrying a hedgehog) that reports its own position.

The Dashboard MQTT output has no TLS or authentication settings, so it cannot
publish to the Scenescape broker directly. Point it at a separate broker on a
trusted network (never the default public `test.mosquitto.org`), and let this
adapter bridge to the Scenescape broker.

### Requirements

- Python 3.10+
- Scenescape `scene_common` importable (run from a Scenescape environment)
- `paho-mqtt` (`pip install -r tools/external_source_adapters/requirements.txt`)
- A frozen Marvelmind map, so the Marvelmind coordinate system stays fixed
  between sessions
- Scene Controller configured with
  `CONTROLLER_TRUSTED_POSITIONING_SOURCES=<source_id>` and
  `CONTROLLER_EXTERNAL_SOURCE_BINDINGS=<source_id>:<scene_uid>` (see
  [Scene Controller](../../docs/user-guide/microservices/controller/controller.md))

### Configuration (environment)

The `SCENESCAPE_*` variables `SCENESCAPE_SOURCE_ID`, `SCENESCAPE_MQTT_AUTH`,
`SCENESCAPE_ROOT_CERT`, `SCENESCAPE_BROKER`, `SCENESCAPE_BROKER_PORT`,
`SCENESCAPE_THING_TYPE`, `SCENESCAPE_OBJECT_CATEGORY`, `SCENESCAPE_OBJECT_SIZE`
and `LOG_LEVEL` behave as for the MAVLink adapter, except that
`SCENESCAPE_THING_TYPE` defaults to `person`. Object ids are
`<source_id>-<hedgehog address>`.

| Variable                     | Required | Description                                                                                     |
| ---------------------------- | :------: | ----------------------------------------------------------------------------------------------- |
| `MARVELMIND_BROKER`          |    No    | Broker the Dashboard publishes to (default `localhost`)                                         |
| `MARVELMIND_BROKER_PORT`     |    No    | Port of that broker (default `1883`)                                                            |
| `MARVELMIND_MQTT_AUTH`       |    No    | `user:password` for that broker, if it requires authentication                                  |
| `MARVELMIND_TOPIC`           |    No    | Subscription matching the Dashboard "Topic folder" (default `marvelmind/#`)                     |
| `MARVELMIND_SCENE_TRANSFORM` |    No    | Marvelmind origin in the scene as `tx,ty,tz,yaw_deg` (default identity)                         |
| `MARVELMIND_FIXED_Z`         |    No    | Replace the Marvelmind z before the transform, e.g. `0` for floor-level tracks                  |
| `MARVELMIND_MIN_QUALITY`     |    No    | Drop samples whose reported quality (percent) is below this value (default `0`)                 |
| `MARVELMIND_ADDRESSES`       |    No    | Comma-separated hedgehog addresses to publish, e.g. to exclude stationary beacons (default all) |
| `MARVELMIND_POSITION_SCALE`  |    No    | Metres per unit for unsuffixed `x`/`y`/`z` fields; `0.001` if the Dashboard sends millimetres   |

Each command-line option (`--input-broker`, `--input-port`, `--input-topic`,
`--scene-transform`, `--fixed-z`, `--min-quality`, `--addresses`,
`--position-scale`) overrides its environment variable.

### Usage

```bash
# Local broker for the Dashboard, reachable only from the trusted lab network
docker run -d --name marvelmind-broker -p 1884:1883 \
  eclipse-mosquitto:2.1-alpine mosquitto -c /mosquitto-no-auth.conf

export SCENESCAPE_SOURCE_ID="marvelmind-<modem CPU ID>"
export SCENESCAPE_MQTT_AUTH="user:password"
export SCENESCAPE_ROOT_CERT="/path/to/scenescape-ca.pem"
export MARVELMIND_BROKER_PORT=1884
export MARVELMIND_SCENE_TRANSFORM="2.0,3.5,0,90"
export MARVELMIND_FIXED_Z=0

python tools/external_source_adapters/marvelmind_to_external_source.py
```

In the Dashboard MQTT settings, set the destination server to this host, port
`1884`, enable **Send location of mobile beacons** (and optionally location
quality), then apply.

### Calibrate the scene transform

Place the hedgehog on three or four points with known scene coordinates (for
example the camera calibration points), note the Marvelmind coordinates, and fit
a 2D rotation and translation between the two point sets. Use the result as
`MARVELMIND_SCENE_TRANSFORM`. If the fit needs a reflection, the Marvelmind axes
are mirrored relative to the scene: fix the axis orientation in the Dashboard,
because a quaternion pose cannot express a reflection.

### Validate

1. Run `mosquitto_sub -h <host> -p 1884 -v -t 'marvelmind/#'` and confirm
   location messages arrive from the Dashboard.
2. Start the adapter. On topics it cannot parse as locations, it logs one
   warning with the first raw payload. If location messages are reported
   there, the Dashboard uses field names the adapter does not recognise yet.
3. Watch `scenescape/external/{publisher_id}/{thing_type}` and then
   `scenescape/data/scene/{scene_id}/{thing_type}` (or the 3D UI).
4. If nothing appears in the scene, check Scene Controller logs for
   `untrusted_scene_pose` or other rejection reasons (see Pose Caching in
   `data_formats.md`).

### Out of scope

- Reading the modem or hedgehog directly over USB/UART (Dashboard MQTT only)
- Recording ground truth files for `tools/tracker/evaluation`
- Merging hedgehog objects with camera tracks of the same physical object
