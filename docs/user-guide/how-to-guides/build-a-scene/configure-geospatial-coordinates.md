# Configure Geospatial Coordinates for a Scene

With this guide, you will learn how to configure Scenescape to output geospatial coordinates of detected objects. It involves:

- Setting up reference points of the scene, using local and geospatial coordinate systems.
- Configuring Scenescape to properly calculate and publish geospatial coordinates (latitude, longitude, altitude).
- Verifying if the coordinates of detected objects are published in MQTT messages.

## Assumptions

To ensure reliability of converting the local coordinates to geospatial ones (accuracy within ~1 meter), certain conditions need to be met. Deviating from these base assumptions may result in inaccurate values of latitude, longitude, and altitude. You can still use the feature without meeting the conditions, in which case, the accuracy of the conversions must be validated experimentally.

- The scene surface is horizontal and relatively flat.
- Both scene surface dimensions (X and Y) are less than 400 meters in length.
- Detected objects are located less than two meters above the scene surface.
- Map corners' geographic coordinates are measured with a negligible measurement error.

## Prerequisites

- **Dependencies Installed**: Scenescape deployed, MQTT client installed, and MQTT access credentials configured.
- **Access and Permissions**: Appropriate access to edit the scene with the UI and receive MQTT messages on the scene regulated topic.

## Steps to Leverage Built-In Geospatial Map Creation

1. Before launching an Scenescape instance, ensure the API keys are configured for the selected map provider ([Configure geospatial map service API keys](./configure-geospatial-map-service-api-keys.md)). If the instance is already running, stop the current Web UI container and start a new instance.
1. Click the "New Scene" button at the top right corner of the web homepage.```
1. Switch the "Map Type" to "Geospatial Map".
1. Select the provider for which you have configured the API key.
1. Type the address of interest in the "Location" field and click "Go".
1. Use the controls on the map frame to zoom in or out as needed. Mapbox maps can be rotated (drag with the right mouse button or use the compass control); Google Maps stays north-up. The generated corners and snapshot follow the current rotation.
1. Click "Generate Geospatial Bounds & Snapshot" so that:
   - "Output Geospatial Coordinates" field is set to "Yes".
   - "Map Corners" are autopopulated with the geospatial coordinates of the
     four corners of the **snapshot image** (a 1280×1280 square at the current
     center, zoom, and heading), not the on-screen map widget.
   - "Pixels per meter" field is autopopulated with the scale of the scene.
   - A scene saved with a rotated Mapbox map before rotation support was enabled keeps its saved corners until you click "Generate Geospatial Bounds & Snapshot" again. Regenerate its bounds to match the current view.
   - Map tile size is set per provider: Mapbox maps use 512 px tiles and Google Maps uses 256 px. At the same zoom, a Mapbox scene's "Pixels per meter" is twice the Google value. Scenes already saved with either provider keep their current scale and corners; no re-save is needed.
1. Click "Save Scene".
1. For additional details on configuring a scene, follow the [new scene guide](./create-new-scene.md)

## Alternative: Steps to Manually Configure Geospatial Coordinates of the Scene

1. Launch the Scenescape UI and **Log In**.
1. Create a scene as outlined in the [new scene guide](./create-new-scene.md):

- A scene surface map should be rectangular with edges aligned to the X and Y axes (explicit alignment is required for scenes using 3D models, flat maps loaded from images use it by design). See the next sections for how to verify this condition in practice.
- Scene scale (pixels per meter) is set up properly.
- The geospatial coordinates of the four map corners have been measured at the scene surface level. Refer to the [Conventions](#conventions) section for how to determine the scene corners.

1. If the scene map is loaded as a 3D model, set up axes, otherwise, skip to step 2.
   - Click the **3D** button.
   - Make sure the scene is properly positioned relative to X and Y axis. The X axis is red. The Y axis is green.
   - Go back to the scene setup page.
1. Click the **Edit** button (pencil icon).
1. Set `Output geospatial coordinates` to `Yes`.
1. Input the geospatial coordinates of the four map corners in the JSON format. See the [Conventions](#conventions) section for details on how to specify the input value.
1. Click the **Save Scene Updates** button. Check for any errors reported and fix them if they appear. A scene with `Output geospatial coordinates` set to `Yes` must keep a map: ticking **Clear** on the map is rejected, so upload a replacement map instead.

### Conventions

- **Determining the Reference Points**: The reference points needed for the conversion are four map corners, which are determined relative to the map using the following convention:
  - For scene maps loaded as an image, Scenescape internally determines the map corners as the corners of the image.
  - For scene maps loaded as a 3D model, Scenescape internally determines the map corners by projecting the scene to the XY plane and calculating an axis-aligned bounding box of the scene projection.

- **Specifying the Geospatial Coordinates of the Reference Points**: The geospatial coordinates of the reference points, which are the four map corners, should be specified using the following convention:
  - Input format should be a JSON array, for example:

    ```json
    [
      [33.842058, -112.136117, 539],
      [33.842175, -112.134245, 539],
      [33.843923, -112.134407, 539],
      [33.843811, -112.136257, 539]
    ]
    ```

  - The expected order of the four map corners is counterclockwise starting in the lower left as depicted in the figure below:

    ![Map corners convention](../../_assets/geospatial-corners-convention.png "map corners convention")

  - Corners listed clockwise from the same starting corner (lower left, upper left, upper right, lower right) are accepted as well. This is the order written by the built-in geospatial map generation. Scenescape detects the direction automatically, but the first corner must always be the one at the scene origin (lower left).

## Verify Successful Geospatial Coordinate Configuration

1. Open the MQTT client and connect to the Scenescape server on port 1883 with valid credentials.
1. Open the scene topic at `scenescape/regulated/scene` in the MQTT client and monitor the notifications about detected objects.

**Expected Result**: the `.object[].lat_long_alt` field in the messages contains correct geospatial coordinates of detected objects.

## Using a 3D Model as Scene Map

For scenes that use a 3D model (GLB file) as the map:

### 3D Model Prerequisites

- The scene's **Map Type** is **Geospatial Map**. The 3D model layers and the REST endpoints reject other map types.
- The scene has a saved map centre (latitude and longitude). Until the scene is saved with a map centre, the upload request returns `400`. Select a location on the map as described in [Steps to Leverage Built-In Geospatial Map Creation](#steps-to-leverage-built-in-geospatial-map-creation) and click **Save Scene**.
- The `.glb` file is no larger than the upload limit. The limit is 132 MB by default and is set by the `GLB_UPLOAD_MAX_SIZE_MB` environment variable of the Manager service (value in MB). A larger file is rejected with `413`. The stock `docker-compose.yml` does not forward this variable, so add it to the Manager service's `environment` to change it. The number of 3D models a scene can hold is set by `GLB_MAX_LAYERS` (see [Multiple 3D Models](#multiple-3d-models)).
- The scene map is a flat image, not a `.glb`. A model can only be shown on the scene map over a flat base map image. If the scene map is a `.glb`, or a model is applied but no base map image is stored, placing the model is rejected with `400`. A model uploaded to a scene without a flat base map is stored but not placed. Replace the scene map with an image first.
- Adding, placing, moving, renaming, replacing, or removing a model requires a superuser account.

### Anchor and Heading

The position of the model on the map is stored as an anchor:

- **Anchor** (`lat`, `lng`): the latitude and longitude of the centre of the model's footprint (its bounding rectangle on the ground plane). A new model starts at the scene's saved map centre. The anchor must be within 50 km of the map centre; the API rejects a farther position with `400`.
- **Heading** (`heading_deg`): the clockwise rotation of the model's +Y axis from true north, in degrees. `0` points north and `90` points east. The **Rotate** tool sets it; the API normalises any value to the range 0 to below 360.

The saved anchor of each model is also reported by `GET /api/v1/scene/<scene_uid>/geospatial-glbs` (see [Multiple 3D Models](#multiple-3d-models)).

### Axis Convention

Scenescape expects an uploaded `.glb` to be Y-up, the glTF standard, and rotates it by `90.0` degrees about X (the scene's **X Rotation**) to bring it into the Z-up scene frame. This is the same convention as for every other uploaded `.glb` map, and a map downloaded from a scene can be uploaded to another scene as is. In the scene frame the X and Y axes span the ground plane and +Z points up. The footprint is the bounding rectangle of the rotated model in the XY plane, and the model is placed so that its lowest point sits at ground level (`z = 0`). The heading is measured from the +Y axis of the model in that Z-up frame (see [Anchor and Heading](#anchor-and-heading)).

Export the model as Y-up. A model that is already Z-up would be rotated onto its side.

### Hybrid View

When a model is shown on the scene map, Scenescape keeps the scene's flat map image as a base layer and places the model over it:

- The 3D scene view draws the base map image as a flat plane at ground level, with each placed model on top.
- The 3D view frames the base map and the models together.
- The scene thumbnail shows the model's top-down view composited over the base map image.
- A scene whose map is a `.glb` with no base map image (a model uploaded directly as the scene map) is a legacy GLB-only scene. It shows only the model, with no flat plane, and the 3D view frames the model alone. Replace its map with an image to use the hybrid view.

### Adding a 3D Model

1. Open the scene in the scene workspace as a superuser.
1. In the **Scene map** group of the Outliner, click **+** and choose **Add GLB layer**.
1. Select a `.glb` file. A small spinner next to the **Scene map** group name shows while the file is uploaded and processed; the scene reloads when it finishes.

The server validates the file (extension, GLB structure and size) and adds it as a layer named after the file, at the scene's saved map centre with heading `0`. When the scene has a flat base map image, the layer is placed on the scene map at once; otherwise it is stored but not placed. The new layer is selected. There is no separate preview or confirmation step: position it afterwards as described below. **+** also offers **Add flat map** when the scene has no flat map.

### Managing 3D Models

Layers are listed in the **Scene map** group of the Outliner, below the flat map row.

- **Place or take off the map:** the marker button at the left of a layer row places the layer on the scene map or takes it off. A layer taken off the map is kept but is not drawn in the viewport and has no label.
- **Select:** click a layer in the Outliner or in the 3D viewport. With the **Select area** tool (Q), dragging a box selects the layers whose anchor is inside it and shows a node on each; clicking a node switches to the **Move** tool for that layer.
- **Move and rotate:** with a layer selected, use the **Move** tool (W) to drag it along the ground and the **Rotate** tool (E) to turn it about the vertical axis. While one of these tools is active the selected layer is drawn at 60% opacity so the map shows through. The latitude, longitude and heading update to match.
- **Properties:** shows the layer's editable **Name**, its **UUID**, its footprint in metres, and its **Lat** and **Lng**. The name starts as the uploaded file name without its extension. Click **Save** to store the name and position; saving also places the layer on the scene map.
- **Replace file:** in Properties, choose a new `.glb`. The new file is stored at the layer's current position and keeps its placed state.
- **Download:** in Properties, downloads the layer's file.
- **Remove:** delete the layer from the Outliner (a confirmation dialog appears first). This cannot be undone.

The individual layers are what you work with. The combined scene map that Scenescape builds from the placed layers is not shown or editable in the workspace, and every save, place, take-off or removal rebuilds it. To discard an unsaved move, reload the page.

The following table describes what each action changes. Cameras, regions, sensors, and the scene's local coordinates are never changed by these actions. A placed model uses the local coordinate frame of the map it sits on, with its origin at the south-west corner of that map, so regions, cameras, and sensors stay at the same place on the map, and objects keep the same latitude and longitude, when a model is applied, unapplied, moved, or replaced. The 2D scene views offset the model's image by its position in that frame, so a region drawn on an applied model is stored in the same frame as one drawn on the map.

| Action                                  | Stored model and position                                                                                                  | Scene map                                                                                                                                                                                                                                                                                  |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **Add GLB layer**                       | Stores the new layer at the map centre. A failed upload stores nothing.                                                    | If the scene has a flat base map image, the layer is placed: the current scene map is snapshotted as the base map, then rebuilt from the placed layers. Otherwise the scene map is unchanged.                                                                                              |
| Place (marker button)                   | Sets the layer's placed state. The model is kept.                                                                          | Saves a snapshot of the current scene map in its own file type as the base map (if no layer is placed yet), then rebuilds the scene map from the placed layers.                                                                                                                            |
| Take off (marker button)                | Clears the layer's placed state. The model is kept.                                                                        | Rebuilds the scene map without the layer. When no layer is left on the map, restores the snapshot taken when the first layer was placed, in its original file type. If the scene had no map when it was placed, the scene map is left empty and must be replaced before the next save. |
| **Save** (name and position)            | Updates the name and the saved position, and places the layer.                                                             | Rebuilds the scene map with the layer at its new position.                                                                                                                                                                                                                                 |
| **Replace file**                        | Stores the new file at the same position. The replaced model and its preview are deleted only after the new one is stored. | If the layer is placed, the scene map is rebuilt with the new file.                                                                                                                                                                                                                        |
| **Remove**                              | Deletes the model file, its preview, and its position.                                                                     | If the layer was placed, the scene map is rebuilt without it, and the original map is restored when it was the last one.                                                                                                                                                                   |

### Replacing a 3D Model

To replace a saved 3D model:

1. In the **Scene map** group of the Outliner, select the layer. In Properties, click **Replace file** and choose the new `.glb` file. The new file is stored at the layer's current position and keeps its placed state.
1. Adjust the position of the layer, then click **Save**.

### Multiple 3D Models

A scene can hold up to `GLB_MAX_LAYERS` 3D models, called layers. The default is `100`. Set `GLB_MAX_LAYERS` in the Manager service's environment to a different number to change the limit, or to `1` to allow a single model. With Docker Compose, set it in the Manager service's environment.

- Each layer has its own file, name, anchor and heading, and placed state. The name is the uploaded file name without its extension and can be edited in Properties; Properties also shows the layer's UUID. The stored file is named after the UUID, so its file name is not shown.
- Layers are listed in draw order, which is upload order. The order cannot be changed.
- The placed layers are combined into the scene map. The Outliner offers **Add GLB layer** until the scene holds `GLB_MAX_LAYERS` layers.
- Replacing the file of an existing layer does not count toward the limit. Adding a layer to a scene that already holds `GLB_MAX_LAYERS` layers is rejected with `409`.
- Removing a layer deletes its file and preview. If it was placed, the scene map is rebuilt without it.
- Placing two or more layers combines them into one scene map in memory. The placed layers together must stay under `GLB_BAKE_MAX_SIZE_MB` (default `1024`), set in the Manager service's environment. The size counts each layer's geometry and its textures decoded to RGBA, so a small file with large textures counts for more than its size. Placing a layer that goes over the limit is rejected with `409`.
- The 50 km anchor limit, the file size limit, and the superuser requirement apply to each layer.
- A client must re-read the scene after a change, because the map image, scale, and map origin depend on the scene map.

The layer endpoints are:

- `POST /api/v1/scene/<scene_uid>/geospatial-glb-preview`: validate and stage an uploaded `.glb`; returns a token, the footprint and a default anchor.
- `GET /api/v1/scene/<scene_uid>/geospatial-glbs`: list the layers and `max_layers`.
- `POST /api/v1/scene/<scene_uid>/geospatial-glbs`: store a staged file as a new layer, or as the new file of `layer_id`.
- `PUT /api/v1/scene/<scene_uid>/geospatial-glbs/<layer_id>`: move a layer (`anchor`), rename it (`name`) or place it on the map (`enabled`).
- `DELETE /api/v1/scene/<scene_uid>/geospatial-glbs/<layer_id>`: remove a layer.
- `GET /api/v1/scene/<scene_uid>/geospatial-glbs/<layer_id>/download`: download the layer's file.

The single-model routes under `/geospatial-glb` were replaced by these routes. Clients that used them must switch to the layer routes.

### Effect on Running Services

Every save that changes the scene, including applying, unapplying, moving, replacing, or removing a 3D model, makes the Manager publish a database update notice over MQTT when the change is committed. The Scene Controller and Analytics services react to it by reloading the scenes from the Manager, so no restart is needed. When the scene data changed, the Scene Controller builds a new scene with a new tracker, so tracking in that scene starts over and object IDs can change.

## REST API Reference

Geospatial output can also be configured without the UI by creating the scene first (see
[Create and Configure a New Scene](./create-new-scene.md#rest-api-reference)) and then updating it
with `PUT /api/v1/scene/<scene_uid>` (the manager applies this as a partial update, so omitted
fields are left unchanged; the endpoint does not support `PATCH`):

```bash
curl -sk -X PUT https://<manager-host>/api/v1/scene/<scene_uid> \
    -H "Authorization: Token $TOKEN" \
    -H "Content-Type: application/json" \
    -d '{
        "output_lla": true,
        "map_corners_lla": [
            [<lat1>, <lon1>, <alt1>],
            [<lat2>, <lon2>, <alt2>],
            [<lat3>, <lon3>, <alt3>],
            [<lat4>, <lon4>, <alt4>]
        ]
    }'
```

- `map_corners_lla` is required whenever `output_lla` is `true` — the request is rejected
  otherwise.
- The four corners follow the same counterclockwise-from-lower-left convention described in
  [Conventions](#conventions) above (clockwise from the lower left is accepted as well).
- Full field reference: [API Reference](../../api-reference.md) (`Scene` schema).
