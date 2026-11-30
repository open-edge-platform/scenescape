# Configure Spatial Analytics in Scenescape

This guide provides step-by-step instructions to set up Regions of Interest (ROIs) and Tripwires in Scenescape through the web UI. By completing this guide, you will:

- Understand the differences between Regions of Interest and Tripwires
- Learn how to configure ROIs and Tripwires through the UI
- Verify that events are properly triggered when objects interact with your defined analytics

For MQTT topics, event schemas, REST discovery, and application code samples, see [Work with Spatial Analytics Data](../work-with-spatial-analytics-data.md).

---

## Prerequisites

Follow the steps in [Deploy the Demo](../deployment/deploy-demo.md) to bring up an instance of Scenescape with out-of-box demo scenes.

## Steps to Configure Regions of Interest

### 1. Understand Analytic Types

**Regions of Interest (ROIs)** are defined areas within a scene where you want to monitor object presence, count, and dwell time.
**Tripwires** are virtual lines that trigger events when objects cross them in either direction.

---

### 2. Configure and Use a Region of Interest

#### Create a Region of Interest

1. Log in to Scenescape.
2. Click on a scene.
3. Click on the `Regions` tab below the scene map view.
4. Click `New Region` button to create a region.
5. Draw the region on the scene by clicking points on the scene map to form a polygon. Be sure to click on the starting point to close the polygon.
6. **Optional**: Add a user-defined name and type for the ROI in the text boxes.
7. Click `Save Regions and Tripwires` to save the newly created region.

#### Modify a Region of Interest

1. Click on `Regions` at the bottom of the page.
2. Find your region in the Scene and click on the polygon to edit its shape. Drag the vertices to refine their positions. Click an edge to insert a new vertex, or right-click a vertex to remove it (double right-click to delete the whole region).
3. **Optional**: To merge two regions, Ctrl+click a vertex on each region (two clicks per region, four total). Overlapping regions combine automatically; separated regions are joined along the picked vertices.
4. Click `Save Regions and Tripwires` to persist your changes.

#### Auto-Generate ROIs from OpenStreetMap (Geospatial Scenes)

For scenes using a geospatial map, Scenescape can propose ROIs automatically from OpenStreetMap road and footway data instead of drawing every region by hand.

**Prerequisites:**

- The scene's `Map Type` is set to `Geospatial Map`, and `Generate Geospatial Bounds & Snapshot` has been run (see [Configure Geospatial Coordinates for a Scene](./configure-geospatial-coordinates.md)).
- An OpenStreetMap API key is configured. See [Configure Geospatial Map Service API Keys](./configure-geospatial-map-service-api-keys.md).

**Steps:**

1. Click on the `Regions` tab below the scene map view.
2. **Optional**: Click `Select Area` and drag a box over part of the map to limit suggestions to that area.
3. Click `Suggest ROIs with OSM`. If the button is disabled, hover over it to see why (scene is not geospatial, or no OSM API key is configured).
4. Scenescape queries OpenStreetMap for roads and footways in view (or in the selected area), buffers each one into a polygon, and draws the proposed regions with a dashed outline and an `OSM` badge. Names and widths are inferred from OpenStreetMap tags (road name, lane count, or road type). If the area contains more ways than the configured limit (`OSM_MAX_ROI_FEATURES`, default 200), select a smaller area and try again.
5. Proposed regions are editable like any other region (drag vertices, rename, merge, delete).
6. Click `Save Regions and Tripwires` to persist the proposed regions — they are not saved until you do.

> **Tip:** With a selection box active, `Select Area` also lets you press `Backspace` to delete all ROIs whose centers fall inside the box, or click `+ New Region` to create a single rectangular ROI matching the box.

#### Set 3D Visibility

In the 3D scene view, expand `Regions Settings` or `Tripwires Settings`, then
toggle `show` for the item. The visibility setting is saved immediately and is
restored after refreshing the page. This setting is shared across users and
devices that view the scene.

#### Verify the Results

1. Use a tool like [MQTT Explorer](https://mqtt-explorer.com/) to observe all topics on the broker, or use a Paho MQTT client to observe the topic shown under the region name text box. For example: `/scenescape/event/region/${scene_uuid}/${region_uuid}/count`.
2. When the center of the object enters or exits a Region of Interest, a message is received on the region event topic.

Expected fields include `counts`, `objects`, `entered`, `exited` (with `dwell` on exit), and `metadata`. For full payload examples and field descriptions, see [Event Data Structures](../work-with-spatial-analytics-data.md#event-data-structures) in the developer guide.

![Configure and Verify Region of Interest](../../_assets/create-roi.gif "configure and verify region of interest")
Figure 1: Region of Interest creation flow

> **Need help working with spatial analytics data?** See the [Working with Spatial Analytics Data](../work-with-spatial-analytics-data.md) guide for details on consuming ROI and tripwire events via MQTT, including Python and JavaScript examples and data format specifications.

#### Enable Volumetric Intersection for Region of Interest

By default, Regions of Interest trigger events when the center point of each object enters or leaves the bounds of the polygon. However, for detecting an event like a collision, computing a volumetric intersection is necessary.

1. Follow the instructions in [How to Define Object Properties](../../other-topics/how-to-define-object-properties.md) to create an entry for the object category of interest.
1. Click on the `Regions` tab below the scene map view.
1. Find the specific region in the list and click on "volumetric" checkbox to enable intersection detection.
1. **Optional**: you can add a uniform buffer around the region and vary the height of the region.
1. Click `Save Regions and Tripwires` to persist your changes.

#### Verify Volumetric Intersection

1. Subscribe to the same region event topic as above (for example `/scenescape/event/region/${scene_uuid}/${region_uuid}/count`).
2. Navigate to the 3D UI view of the Scene.
3. When an object first intersects or last intersects with the region of interest, observe a message on the event topic for that region. The payload shape matches center-point ROI events; see [Event Data Structures](../work-with-spatial-analytics-data.md#event-data-structures).

> **Note:**
> To access the broker port `1883` from outside the Docker network, you must expose the port by **uncommenting** the following lines in your `docker-compose.yml` file:
>
> ```yaml
> broker:
>   image: eclipse-mosquitto
>   # ports:
>   #   - "1883:1883"
> ```
>
> For production MQTT auth, Kubernetes NodePort options, and direct-MQTT client setup, see [Direct MQTT Access](../work-with-spatial-analytics-data.md#direct-mqtt-access-alternative-to-websockets) in the developer guide.

### 3. Configure and Use a Tripwire

#### Create a Tripwire

1. Log in to Scenescape.
2. Click on a scene.
3. Click on the `Tripwires` tab below the scene map view.
4. Click `New Tripwire` to create a tripwire.
5. Click on the Scene and a green line with two moveable endpoints will appear.
6. Click and drag each endpoint to get the right orientation and position for the tripwire (the flag line indicates the direction of positive flow).
7. **Optional**: Add a user-defined name for the tripwire in the textbox
8. Click `Save Regions and Tripwires` to create the tripwire.

#### Modify a Tripwire

1. Click on the `Tripwires` tab below the scene map view.
2. Click on the tripwire to edit on the scene.
3. Click and drag an endpoint to change the length or orientation of the tripwire.
4. Click and drag the line between the two endpoints to move the whole tripwire.
5. The selected tripwire is drawn above all other tripwires and regions. Selecting a region or another tripwire deselects the previous one.
6. Click `Save Regions and Tripwires` to persist your changes.

#### Delete a Tripwire

Double right-click the tripwire on the scene to delete it, or click its trash button in the `Tripwires` tab. Deleting saves the change immediately.

#### Merge Tripwires

To replace two tripwires that meet at an endpoint with one tripwire, use `Ctrl+click` (or `Cmd+click` on macOS) on an endpoint of the first tripwire, then `Ctrl+click` an endpoint of the second. Both picked endpoints are removed and the two remaining endpoints are joined. The first tripwire keeps its name and type, and the second tripwire is removed. The merged tripwire starts at the first tripwire's remaining endpoint, so check its flag direction after merging. While the first endpoint is picked, you can click other tripwires (including overlapping endpoints) without losing the pick. Clicking the background or a non-tripwire element cancels the merge.

Click `Save Regions and Tripwires` to persist the merge.

#### Group Tripwires by Type

Tripwires can have an optional `Type` (up to 150 characters) that groups related lines together, the same way Regions of Interest are grouped by type. Each group appears as its own box in the `Tripwires` tab, and its tripwires are drawn in that group's color on the map. Tripwires without a type are listed under `Uncategorized`.

1. Click on the `Tripwires` tab below the scene map view.
2. In a tripwire's `Type` field, enter a label such as `entrance`. Tripwires with the same label are grouped together.
3. In a group header, use the checkbox to show or hide the group on the map, use the color picker to change its color, or edit the group name to rename the type for every tripwire in that group.
4. Click `Save Regions and Tripwires` to persist your changes. Tripwires in a hidden group are removed from the scene on save, including saved ones. Show the group again before saving to keep them.

> **Note:** The `Type` field is available in the tripwire form for superuser accounts.

#### Auto-Generate Tripwires from OpenStreetMap (Geospatial Scenes)

For scenes using a geospatial map, Scenescape can propose tripwires along the boundaries between the `Road`, `Pedestrian`, and `Bike` areas in OpenStreetMap. This works independently of the ROI suggestions. The prerequisites are the same as for [Auto-Generate ROIs from OpenStreetMap](#auto-generate-rois-from-openstreetmap-geospatial-scenes).

1. Click on the `Tripwires` tab below the scene map view.
2. In the `Suggest tripwires from OSM` panel, select at least two categories.
3. Click `Suggest Tripwires with OSM`. Each pair of selected categories gets tripwires along the edge where they meet. Each suggestion is grouped by its pair, for example `Road -> Pedestrian`, and is oriented so that crossing from the first category into the second reports a direction of `1`. Each suggestion is named after the two ROIs it separates, for example `Main St / Sidewalk`. If several suggestions share the same name, the later ones get a number suffix, such as `Main St / Sidewalk-2`.
4. Suggested tripwires are editable like any other tripwire. Hiding a suggested group before saving excludes it from the save.
5. Click `Save Regions and Tripwires` to persist the suggestions. They are not saved until you do.

#### Verify the Results

1. Use a tool like [MQTT Explorer](https://mqtt-explorer.com/) or [Eclipse Paho](https://eclipse.dev/paho/) to observe data published to MQTT. The tripwire event topic is shown under the name of the tripwire in the user interface. For example: `/scenescape/event/tripwire/${scene_uuid}/${tripwire_uuid}/objects`
2. When an object walks through a tripwire, a message is received on that topic.

When an object crosses over to the side with the center line, the value of `direction` is `1` and when it crosses in the opposite direction it is `-1`. For a full tripwire payload example, see [Tripwire Event Structure](../work-with-spatial-analytics-data.md#tripwire-event-structure).

![Configure and Verify Tripwire](../../_assets/create-tripwire.gif)
Figure 2: Tripwire creation flow

---

## Supporting Resources

- [How to Visualize ROI and Sensor Areas](./visualize-regions.md)
- [Working with Spatial Analytics Data](../work-with-spatial-analytics-data.md) - Learn how to consume and process the spatial analytics data generated by ROIs and Tripwires
- [Scenescape README](https://github.com/open-edge-platform/scenescape/blob/main/README.md)
