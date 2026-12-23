# Create and Manage a Scene Hierarchy in Scenescape

A hierarchy of scenes can be created using a parent-child relationship, enabling scene analytics from multiple scenes — whether on the [same system](#steps-to-add-a-local-child-scene) or [different systems in same network](#steps-to-add-a-remote-child-scene) running Scenescape — to be visualized within a single parent scene. This hierarchy is not limited to a single level of relationship; it can be scaled upwards, allowing for multi-level parent-child configurations. By subscribing to the parent scene's events, you can observe the base analytics (such as regions of interest, tripwires, and sensors) of the parent scene, along with the transformed base analytics of all its child scenes, directly within the parent scene.

> [!NOTE]
> **Single parent per child:** Hierarchy is designed so each child scene has
> **one** parent scene. A parent may have many children, and trees may be
> multi-level (grandparent → parent → child), but the same child must not be
> linked under more than one parent — neither as a local child in one Manager
> database nor as a remote child from multiple parent Controllers. Multi-parent
> fan-out (for example the same intersection under both a city scene and a
> neighborhood scene) is unsupported: local links are one-to-one in the data
> model, and remote ingest / ReID write authority assume a single parent.
>
> ---
>
> **Same host, multiple Scene Controllers:** Local children share one controller.
> To run several controllers on one machine and link them as remote children
> (including sharing or splitting a ReID database), see
> [Deploy Multiple Controllers on One Host](./deploy-multi-controller-on-one-host.md).

This guide provides step-by-step instructions to add local and remote child scenes, configure connections, and manage object tracking and update fidelity in a scene hierarchy. By completing this guide, you will:

- Add and validate child scene links (local and remote).
- Configure secure communication between systems.
- Tune retrack and temporal fidelity options.

This task is essential for managing distributed scenes in Scenescape deployments.

## Prerequisites

- **Installed Dependencies**: Scenescape deployed on both systems.
- **Network Access**: Verify systems can resolve each other's IP/hostname.
- **Permissions**: Ensure access to modify `docker-compose.yml` and certificates.

## Steps to Add a Local Child Scene

1. **Launch the Scenescape UI and Log In**.
2. Navigate to the parent scene.
3. Click the **Children** tab under the scene map.
4. Click **+ Link Child Scene**.
5. Set **Child Type** to `Local`.
6. Select the scene to be added from the dropdown list.
7. Set the child pose relative to the parent:
   - If **both** scenes have geospatial coordinates
     ([Configure Geospatial Coordinates](./configure-geospatial-coordinates.md)),
     Scenescape computes the pose from the four map corners. Optional:
     **Override with manual values**. Linking is refused when the stored Euler
     pose would place a child track more than ``max(2 m, 0.5% of the larger
     map)`` from the composed geospatial transform. If it fails, re-run
     **Generate Geospatial Bounds & Snapshot** on both scenes so each map
     image and its corners cover the same square.
   - If the scenes are **not** both georeferenced and both have a map image
     or GLB, click **Place in 3D**. The parent map is the world; drag the
     child with translate / rotate / scale, then **Use this pose**. RGB axes
     mark each scene origin (X red, Y green, Z blue up) in scene-local
     meters. A GLB is drawn with that scene's mesh rotation and translation
     (same pose as the thumbnail) so lining up the models lines up the
     track frames. Open **Advanced** only if you need to type Euler values.
   - Otherwise enter translation (meters), Euler rotation (degrees), and
     scale under **Advanced**.
8. Click **Save**.

**Expected Result**: The child scene appears in the parent scene view.

![Local Child Form](../../_assets/ui/local_child_link_form.png "local child scene form")

_Figure 1: Creating new local child scene link._

![Local Child Saved](../../_assets/ui/local_child_saved.png "local child scene saved")

_Figure 2: Local Child scene on scene detail page._

## Attach Georeferenced Scenes in a Batch

Use this when several child scenes already have geospatial coordinates and
map corners ([Configure Geospatial Coordinates](./configure-geospatial-coordinates.md)).

1. Log in as a superuser and open the parent scene.
2. In the Outliner, on the **Child scenes** group, click the link icon
   **Attach georeferenced scenes**.
3. Select the scenes to attach. Scenes that are not georeferenced, the parent
   itself, and scenes already linked are not listed.
4. Click **Attach selected**.

The batch is all-or-nothing. If any scene fails, no link is saved and the
dialog lists the error for each failing scene. Fix the scene and retry.

**Expected Result**: The attached scenes appear under **Child scenes** in the
Outliner.

## Create a Child Scene from an Area of the Parent

Use this to split part of a parent map into its own child scene. Only a
superuser can create the child.

1. Log in as a superuser and open the parent scene.
2. Select a rectangular area on the parent map. The area bar appears.
3. Enter a name for the child scene. Leave **Move elements** selected to move
   the parent's elements in the area to the child, or clear it to create an
   empty child.
4. Click **Create child scene**.

Scenescape crops the parent map to the area and creates a geospatial child
scene that covers it. With **Move elements** selected, it then moves the
elements in the area to the child and rebases them to the child origin:

- Regions, tripwires, and singleton sensors whose points are all inside the
  area move to the child.
- Cameras whose position is inside the area move to the child with their
  calibrated pose. A camera without a usable pose stays with the parent.
- Elements that only partly overlap the area stay with the parent.
- Calibration markers stay with the parent.

The child is then an ordinary geospatial child. Its placement follows the same
rules as any other geospatial link, and you can edit the moved elements in the
child scene. Because the cameras moved, the parent no longer tracks that area
directly. It shows the child's results once the child is running.

The area bar works the same on a geospatial parent: the box is in the parent's
scene meters, and the child covers the cropped part of the parent map. The
parent needs an image map, an output LLA, and map corners.

## Steps to Add a Remote Child Scene

### Exporting and Restoring a Hierarchy

**Export Scene** includes all local descendants and their maps, plus remote
child references (scene UUID, broker hostname, transform, and **Retrack**
setting). Remote scenes themselves live on another deployment and are not
embedded in the ZIP. MQTT credentials and cached remote catalogs are not exported.

On **Import Scene**, optionally select **Restore original scene IDs** when
restoring or migrating a deployment. Leave it unchecked to generate new UUIDs.
By default, restoration rejects existing names and UUID collisions rather than
overwriting scenes. When restoring both deployments, restore the remote child with its
original UUID so its parent's reference continues to match its MQTT topics.
If you instead clone the child with a new UUID, update the parent's remote link.
Exporting a child alone cannot capture incoming links stored on another deployment.

For archives containing remote children, provide a separate **Remote MQTT
credentials (JSON)** file keyed by each remote scene UUID:

```json
{
  "<remote-scene-uuid>": {
    "mqtt_username": "<deployment-mqtt-username>",
    "mqtt_password": "<deployment-mqtt-password>"
  }
}
```

Populate this file securely from deployment credentials, restrict its permissions,
and do not commit it or put it in the scene ZIP. Missing or invalid credentials
are reported before any scenes are created. The destination must also trust the
remote broker's certificate and be able to reach its exported hostname.

The standalone uploader supports the same options:

```bash
tools/upload_scenes/.venv/bin/python3 tools/upload_scenes/upload-scenes \
  --restauth manager/secrets/controller.auth \
  --rootcert manager/secrets/certs/scenescape-ca.pem \
  --restore-ids --reuse-existing \
  --remote-credentials /secure/path/remote-credentials.json \
  https://<deployment-host>/api/v1 ./my-scenes
```

Select **Reuse existing scenes**, pass `--reuse-existing` to the uploader, or
set `reuse_existing=true` in the API to import overlapping parent/child ZIPs
in either order. The importer creates missing scenes and links but keeps existing
scene settings, maps, cameras, sensors, regions, tripwires, and calibration markers
untouched. Existing parents are traversed too, so retrying can restore links and
descendants missing after an interrupted import.

Reuse is explicit: without **Restore original scene IDs**, scenes are matched by
name, and an exported UUID belonging to a different scene is rejected. With both
options enabled, both the scene name and UUID must match. Existing links must
match the requested parent, transforms, retrack setting, and remote configuration;
conflicts are reported rather than silently updated or reparented. Remote
credentials must still be supplied for remote references, including on retries.
Do not run overlapping imports concurrently; reuse handles sequential imports
and retries, not concurrent provisioning.

The API accepts `restore_ids=true`, `reuse_existing=true`, and a `remote_credentials` file alongside
`zipFile` at `POST /api/v1/import-scene/`. Metadata for ZIP creation is available
at `GET /api/v1/scene/<uuid>/export`; the ordinary scene API is unchanged.

Older ZIPs with name-only remote children cannot be repaired automatically:
re-export them from the source deployment. Legacy local-only archives remain
supported. Import is not a full database restore or an update operation.
Without reuse enabled, hierarchy uploads to existing scenes fail explicitly.
Reuse repairs missing hierarchy links, but does not repair missing resources in
an already-created scene. If a camera or other resource failed during import,
resolve its reported error and repair that resource separately, or remove the
partial import before retrying without reuse.

### 1. Configure NTP for Synchronization

**On Parent System**:

- Edit `docker-compose.yml` to uncomment NTP server port.

![Parent NTP Config](../../_assets/parent_ntp_conf.png "parent ntp config")

**On Child System**:

- Edit `docker-compose.yml` to uncomment MQTT broker port.

![Child MQTT broker Config](../../_assets/child_broker_conf.png "child mqtt broker config")

- Disable NTP server service in `docker-compose.yml`.
- Replace `ntpserv` with parent IP in dependent services.

![Child Config 1](../../_assets/child_ntp_conf_1.png "child ntp config 1")

_Figure 3: ntpserver config for scene controller service in `docker-compose.yml`._

![Child Config 2](../../_assets/child_ntp_conf_2.png "child ntp config 2")

_Figure 4: comment ntpserver for DL Streamer Pipeline Server in `docker-compose.yml`._

![Child Config 3](../../_assets/child_ntp_conf_3.png "child ntp config 3")

_Figure 5: ntpserver config for DL Streamer Pipeline in `pipeline-config.json`._

> [!NOTE]
> Use [sample_data/compose/compose.dl-streamer-example.yml](https://github.com/open-edge-platform/scenescape/blob/main/sample_data/compose/compose.dl-streamer-example.yml) if `docker-compose.yml` does not exist.

### 2. Set Up Secure Communication

> [!NOTE]
> For details on available Docker Compose profiles, see [Docker Compose Profiles](../deployment/deploy-docker.md#docker-compose-profiles).

First, deploy Scenescape on both systems using the [Installation guide](../../get-started/installation.md).

**On Parent system**:

```bash
docker compose --profile controller down --remove-orphans
rm manager/secrets/ca/* manager/secrets/certs/*
make -C tools/certificates/ deploy-certificates CERTPASS=<random-string>
```

**On Child system**:

> [!IMPORTANT]
> Ensure that there are no scenes with the same UUID present on both the parent and child systems.

```bash
docker compose --profile controller down --remove-orphans
rm manager/secrets/ca/* manager/secrets/certs/*
# Copy parent secrets:
scp parent:/path-to-scenescape-repo/manager/secrets/ca/scenescape-ca.key ./manager/secrets/ca/
scp parent:/path-to-scenescape-repo/manager/secrets/certs/scenescape-ca.pem ./manager/secrets/certs/
# Use the same CERTPASS from parent
 make -C tools/certificates/ deploy-certificates IP_SAN=<child_ip> CERTPASS=<random-string-used-in-parent>
```

Then restart Scenescape:

```bash
docker compose --profile controller up -d
```

### 3. Link Remote Child

1. Open the child system's Scenescape UI and copy the MQTT credentials.
2. Open the parent system's Scenescape UI.
3. Go to the **Children** tab in parent scene.
4. Click **+ Link Child Scene**.
5. Select `Remote` as child type and enter:
   - Child Name
   - Hostname or IP
   - MQTT Username/Password
   - Transform type/values (remote children are not auto-linked from
     geospatial corners; enter the pose or configure geospatial linking
     after the child scene exists locally)
6. Click **Add Child Scene**.

![Remote Child Form](../../_assets/ui/remote_child_link_form.png "remote child scene form")

_Figure 5: Creating new remote child scene link._

![Remote Child Saved](../../_assets/ui/remote_child_saved.png "remote child scene saved")

_Figure 6: Remote child scene on scene detail page._

**Expected Result**: Remote child is listed with green/red status icon.

> [!IMPORTANT]
> Scene names must be unique across parent and child systems.

## Retrack Objects in Parent Scene

- Open the child link config in the UI.
- Toggle the **Retrack** option:
  - **Disabled**: Treat detections as already tracked.
  - **Enabled**: Feed detections into the parent tracker.

![Retrack Toggle](../../_assets/ui/child-link-retrack.png "retrack toggle")

_Figure 7: Toggle to re-track moving objects from child scene._

## Set Temporal Fidelity of Scene Updates

- Navigate to the scene configuration.
- Configure the following:
  - `Regulate Rate (Hz)`: Limit updates to internal UI.
  - `Max External Update Rate (Hz)`: Limit updates to parent/consuming systems.

![Temporal Fidelity](../../_assets/ui/temporal-fidelity.png "temporal fidelity")

_Figure 8: Set Regulate and External Update rate in scene config._

## Re-identification Support in Hierarchy

**Hierarchy ReID rules (short):**

- Prefer local children on one controller when practical.
- **Unrelated** controllers may **share** one ReID DB or run **separate**
  instances.
- Under one parent, do **not** give different children (or child vs parent)
  **different** ReID databases if you expect one identity space.
- **Parent-owned cameras:** parent enrolls. **Child-forwarded** embeddings
  (`retrack=True`): parent queries with provenance; sole-enrolls on
  query-no-match when the child has no ReID (or child writes have failed and
  provenance has no `will_enroll`); after rematch, enhances that UUID's
  embedding cluster with further vetted forwarded vectors **unless** the child
  claimed `will_enroll` / `enrolled`.
- When using ReID in a hierarchy and you want one identity space across
  children and parent cameras, **enable Retrack**. With Retrack **off**, the
  parent keeps child UUIDs and strips reid—no fusion—so child enrollments and
  parent-camera enrollments can land in the DB under **different** UUIDs.
- **Parent ReID + children without ReID** (embedding passthrough) is
  [supported](./deploy-multi-controller-on-one-host.md#hierarchy-supported-reid-layouts):
  parent enrolls child-only crops on no-match and rematches siblings to that UUID.
- **Shared ReID on parent and children:** children withhold local hierarchy reid
  until the schema is ready and the first DB write succeeds, then stamp
  `will_enroll` so the parent does not double-enroll. See
  [write authority](./deploy-multi-controller-on-one-host.md#write-authority-on-the-hierarchy-wire-will_enroll--enrolled).
- When children need local rematch, put parent and those children on the
  **same** shared backend.

Scenes that are **not** in a parent/child relationship:
[share or separate ReID](./deploy-multi-controller-on-one-host.md#unrelated-scenes-share-a-db-or-use-separate-instances).

How a parent scene handles identity depends on the **Retrack** setting of each child link:

- **Retrack disabled**: the child's identities are taken as final. The parent
  forwards child objects with the UUIDs the child assigned, strips forwarded
  reid, and does not re-identify them. **Do not use this with ReID** if you
  expect parent cameras and children to share one durable UUID—enable Retrack
  instead ([details](./deploy-multi-controller-on-one-host.md#retrack-when-using-reid-in-a-hierarchy)).
- **Retrack enabled**: the parent runs its own tracker, queries its ReID
  database with forwarded embeddings (when present and provenance-vetted), and
  enrolls those crops only on query-no-match when the child did not claim
  `will_enroll` / `enrolled`. Durable rematch to enrolled IDs is reliable when
  tracks rematch **sequentially**; two live parent tracks will not both adopt
  the same database UUID
  ([ADR 0015](https://github.com/open-edge-platform/scenescape/blob/main/docs/adr/0015-hierarchy-reid-provenance.md#how-should-two-live-parent-tracks-share-one-reid-database-identity)).
  Geometric tracker merge can still collapse detections that project to the same place.

Embeddings a child forwards carry the id of the scene and camera that produced them, along with
confirmation that the crop passed the `minimum_bbox_area` quality gate where it was measured. A
parent uses those embeddings to match identities. The camera-owning scene with ReID enrolls the
crop; when it stamps `will_enroll` / `enrolled`, the parent still queries but does not write a
second UUID for the same embedding. Parent-only ReID (children without write intent) leaves those
flags unset so the parent may sole-enroll on no-match.

> [!NOTE]
> Refer to [Re-identification Guide](../../other-topics/how-to-enable-reidentification.md) for more details.
> Full matrix:
> [ReID Across Controllers](./deploy-multi-controller-on-one-host.md#reid-across-controllers-what-is-supported).

## Understanding Transform Type and Values

The child link's transform describes where the child scene's origin sits inside
the parent scene, and how the child's axes are rotated and scaled relative to
the parent's. **Child Type** does not change this: local and remote children
use the exact same **Transform Type** field and values.

Use the **Transform Type** dropdown to pick one of three representations of
the same underlying transform. Switching the dropdown updates the visible
fields and their labels; values you already entered for translation are
carried over where possible (for example, editing the Euler translation also
updates the Quaternion translation).

### Matrix

A 4x4 [homogeneous transformation matrix](https://en.wikipedia.org/wiki/Transformation_matrix#Affine_transformations)
(row-major) mapping a point in the child scene's coordinate system to the
parent scene's coordinate system:

|           | Column 1     | Column 2     | Column 3     | Column 4     |
| --------- | ------------ | ------------ | ------------ | ------------ |
| **Row 1** | Matrix (1,1) | Matrix (1,2) | Matrix (1,3) | Matrix (1,4) |
| **Row 2** | Matrix (2,1) | Matrix (2,2) | Matrix (2,3) | Matrix (2,4) |
| **Row 3** | Matrix (3,1) | Matrix (3,2) | Matrix (3,3) | Matrix (3,4) |
| **Row 4** | Matrix (4,1) | Matrix (4,2) | Matrix (4,3) | Matrix (4,4) |

- **Rows 1-3, columns 1-3** (Matrix (1,1) through Matrix (3,3)) are the
  combined rotation-and-scale part of the transform.
- **Rows 1-3, column 4** (Matrix (1,4), Matrix (2,4), Matrix (3,4)) is the
  translation of the child origin in the parent scene, in meters, for X, Y,
  and Z respectively.
- **Row 4** (Matrix (4,1) through Matrix (4,4)) is always `[0, 0, 0, 1]` and
  the fields are disabled/read-only. This row is a fixed requirement of the
  homogeneous-matrix format itself (it makes the matrix multiplication work
  for combined rotate+translate+scale operations) — it does not represent a
  rotation angle or direction, so there is nothing to configure there.

The default value is the identity matrix (Matrix (1,1), (2,2), (3,3), (4,4)
= `1`, all others `0`), meaning the child scene's origin, axes, and scale
are identical to the parent's until you change the values.

Because raw matrix values are hard to reason about, most users find it
easier to select **Euler** or **Quaternion** instead and let Scenescape
compute the equivalent matrix.

### Euler

- **X/Y/Z Translation (meters)**: position of the child scene's origin in
  the parent scene's coordinate system.
- **X/Y/Z Rotation (degrees)**: rotation of the child scene's axes relative
  to the parent's, applied in intrinsic `XYZ` order (rotations about the child
  scene's local X axis, then local Y, then local Z), in degrees. Rotation
  follows the right-hand rule (looking from the positive end of an axis toward
  the origin, a positive angle rotates counterclockwise).
- **Scale**: uniform scale factor applied to the child scene (`1` = no
  scaling). Setting this field also updates the Y and Z scale used
  internally, since non-uniform scale is not exposed in this view.

### Quaternion

- **X/Y/Z Translation (meters)**: same meaning as in Euler.
- **X/Y/Z/W Quaternion**: rotation of the child scene's axes relative to
  the parent's, expressed as a unit quaternion, using the same axis
  convention as Euler above.
- **Scale**: same meaning as in Euler.

> [!TIP]
> If you do not know the exact offset/rotation between the two
> scenes, start from the identity/default values (no translation, no
> rotation, scale `1`), add the child scene, then adjust the values while
> watching the child scene's analytics render in the parent scene map until
> they line up with the expected real-world position.
