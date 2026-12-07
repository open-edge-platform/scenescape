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
4. Scenescape queries OpenStreetMap for roads and footways in view (or, with an area selection, in the selected area plus a 30 m margin), buffers each one into a polygon, and draws the proposed regions with a dashed outline and an `OSM` badge. Names and widths are inferred from OpenStreetMap tags (road name, lane count, or road type). If the area contains more ways than the configured limit (`OSM_MAX_ROI_FEATURES`, default 200), select a smaller area and try again.
5. Proposed regions are editable like any other region (drag vertices, rename, merge, delete).
6. Click `Save Regions and Tripwires` to persist the proposed regions — they are not saved until you do.

> **Tip:** With a selection box active, `Select Area` also lets you press `Backspace` to delete all ROIs whose centers fall inside the box, or click `+ New Region` to create a single rectangular ROI matching the box. The `Tripwires` tab has its own, independent `Select Area` tool (see [Select an Area to Delete Tripwires](#select-an-area-to-delete-tripwires)).

> **Known limitation:** When the scene's map bearing is not 0, the box dragged with `Select Area` is in the rotated canvas frame, but the server matches it against the un-rotated points, so suggestions limited to the box do not line up with it.

The same suggestions are available over REST: `POST /api/v1/scene/<scene_uid>/osm-roi-previews` returns the proposed ROIs without saving, and `POST /api/v1/scene/<scene_uid>/osm-rois` creates the ones you send back, without replacing other regions. See the tripwire [REST API example](#auto-generate-tripwires-from-openstreetmap-geospatial-scenes), which works the same way.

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

There are two ways to delete a tripwire, and they differ in when the change is saved:

- **Double right-click** the tripwire on the scene. The removal is staged: the tripwire disappears from the scene and from the `Tripwires` tab, but it is deleted from the database only when you click `Save Regions and Tripwires`. Regions work the same way.
- Click the **trash button** in the tripwire's row in the `Tripwires` tab. After you confirm, Scenescape saves the scene immediately, including every other staged change. Removing an unsaved OSM suggestion with the trash button only discards that suggestion and does not save anything.

#### Select an Area to Delete Tripwires

The `Tripwires` tab has its own `Select Area` tool, separate from the one in the `Regions` tab.

1. Click on the `Tripwires` tab below the scene map view.
2. Click `Select Area` and drag a box on the map. The button stays highlighted while the selection is active.
3. Press `Backspace` and confirm to delete every tripwire that touches the box. Like the double right-click, the removal is staged until you click `Save Regions and Tripwires`.

A tripwire is in the selection when its line intersects the box, even if both endpoints are outside it. This is the same rule the server uses to scope OpenStreetMap suggestions. (The `Regions` tab tests ROI centers instead.) Tripwires in a hidden type group are skipped, and `Backspace` is ignored while you type in a text box.

The two tabs keep independent selections: starting a selection in one tab drops the other, and `Backspace` acts on the selection of the tab you are viewing.

#### Merge Tripwires

To replace two tripwires that meet at an endpoint with one tripwire, use `Ctrl+click` (or `Cmd+click` on macOS) on an endpoint of the first tripwire, then `Ctrl+click` an endpoint of the second. Both picked endpoints are removed and the two remaining endpoints are joined by one straight line. That line is a chord: if the two tripwires met at a bend, the merged tripwire cuts across the corner instead of following it, so drag its endpoints afterwards if needed. The first tripwire keeps its name and type, and the second tripwire is removed. The merged tripwire starts at the first tripwire's remaining endpoint, so check its flag direction after merging. While the first endpoint is picked, you can click other tripwires (including overlapping endpoints) without losing the pick. Clicking the background or a non-tripwire element cancels the merge.

Click `Save Regions and Tripwires` to persist the merge.

#### Group Tripwires by Type

Tripwires can have an optional `Type` (up to 150 characters) that groups related lines together, the same way Regions of Interest are grouped by type. Each group appears as its own box in the `Tripwires` tab, and its tripwires are drawn in that group's color on the map. Tripwires without a type are listed under `Uncategorized`.

1. Click on the `Tripwires` tab below the scene map view.
2. In a tripwire's `Type` field, enter a label such as `entrance`. Tripwires with the same label are grouped together.
3. In a group header, use the checkbox to show or hide the group on the map, use the color picker to change its color, or edit the group name to rename the type for every tripwire in that group.
4. Click `Save Regions and Tripwires` to persist your changes.

> **Warning:** Tripwires in a hidden group are deleted when you save, saved ones included. This is deliberate and differs from regions, where hiding a group keeps the saved regions. Show the group again before saving to keep its tripwires.

> **Note:** The `Type` field is available in the tripwire form for superuser accounts.

#### Auto-Generate Tripwires from OpenStreetMap (Geospatial Scenes)

For scenes using a geospatial map, Scenescape can propose tripwires along the boundaries between the `Road`, `Pedestrian`, and `Bike` areas in OpenStreetMap, for example where a sidewalk meets a street. This works independently of the ROI suggestions: it builds the same buffered road and footway polygons, but only keeps the shared edges between the chosen categories.

**Prerequisites:**

- The same as for [Auto-Generate ROIs from OpenStreetMap](#auto-generate-rois-from-openstreetmap-geospatial-scenes): a `Geospatial Map` scene with `Generate Geospatial Bounds & Snapshot` run, and an OpenStreetMap API key (see [Configure Geospatial Map Service API Keys](./configure-geospatial-map-service-api-keys.md)).
- The scene must have its calibration (`trs_matrix`) available, which needs `output_lla` enabled and the controller running. Otherwise the suggestion fails and tells you so.

**Steps:**

1. Click on the `Tripwires` tab below the scene map view.
2. **Optional**: Click `Select Area` and drag a box over part of the map to limit suggestions to that area. A suggestion is kept, whole and unclipped, if its line intersects the box. The box is cleared once the suggestions are drawn.
3. In the `Suggest tripwires from OSM` panel, select at least two categories.
4. Click `Suggest Tripwires with OSM`. If the button is disabled, hover over it to see why (scene is not geospatial, or no OSM API key is configured).
5. Each pair of selected categories gets tripwires along the edge where they meet. Each suggestion is grouped by its pair, for example `Road -> Pedestrian`, and drawn with a dashed line. It is named after the two ROIs it separates, for example `Main St / Sidewalk`. If several suggestions share the same name, the later ones get a number suffix, such as `Main St / Sidewalk-2`.
6. Suggested tripwires are editable like any other tripwire (drag endpoints, rename, change type, merge, delete).
7. Click `Save Regions and Tripwires` to persist the suggestions. They are not saved until you do. Hiding a suggested group before saving excludes it from the save, as it does for any other tripwire group.

**How it works:**

- **Categories are presets.** Each category stands for a group of OpenStreetMap way types. They only simplify OpenStreetMap's many near-duplicate tags; the REST API accepts any way type (see below).

  | Category     | OpenStreetMap way types                                                                                                                                                                                                                     |
  | ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | `Road`       | `motorway`, `trunk`, `primary`, `secondary`, `tertiary`, `unclassified`, `residential`, `service`, `living_street`, `track`, and the `*_link` slip roads (`motorway_link`, `trunk_link`, `primary_link`, `secondary_link`, `tertiary_link`) |
  | `Pedestrian` | `footway`, `path`, `pedestrian`, `steps`, `platform`                                                                                                                                                                                        |
  | `Bike`       | `cycleway`                                                                                                                                                                                                                                  |

- **Direction.** Every tripwire runs so that crossing from the first category of its pair into the second reports `direction` `1`. In the UI the pairs follow the fixed order of the checkboxes (`Road`, `Pedestrian`, `Bike`): with all three selected you get `Road -> Pedestrian`, `Road -> Bike` and `Pedestrian -> Bike`. To get the opposite order, such as `Pedestrian -> Road`, flip the tripwire by dragging its endpoints, or request the pair through the REST API, which takes the order you give it.
- **One straight segment per tripwire.** A tripwire is a single line between two points. A curved boundary becomes several tripwires, one per straight segment. Merging two of them gives one straight line (see the chord note under [Merge Tripwires](#merge-tripwires)).
- **Where categories overlap**, such as a pedestrian crossing that runs over a road, both sides of a boundary can lie inside the second category. The `1` side is then the side that belongs only to the second category. If that does not decide it, the side away from the part that belongs only to the first category is used, and as a last resort the line runs toward the larger x (then y) coordinate. The result does not depend on the order of the OpenStreetMap data.
- **Touching is a heuristic.** OpenStreetMap shapes rarely meet exactly, so two categories count as touching when the gap between their areas is at most 1 meter. This tolerance is fixed and may be revisited. Fragments shorter than 1.5 meters, and the short perpendicular ends that the tolerance leaves at both ends of a shared edge, are dropped.
- **Limits.** A suggestion fails with a request to select a smaller area or fewer categories if it would return more than `OSM_MAX_TRIPWIRES` tripwires (default 200, range 1-2000). Each boundary segment is one tripwire, so this limit is separate from `OSM_MAX_ROI_FEATURES` (default 200), which caps the OpenStreetMap ways fetched for the area. Either can trigger first. See [Configure Geospatial Map Service API Keys](./configure-geospatial-map-service-api-keys.md) to change them. Names longer than the name limit are truncated.

> **Known limitation:** When the scene's map bearing is not 0, the box dragged with `Select Area` is in the rotated canvas frame, but the server matches it against the un-rotated points. Suggestions then do not line up with the box. The same applies to ROI suggestions. Until this is fixed, do not use `Select Area` on scenes with a map bearing other than 0, or check the result before saving.

**REST API:**

Everything the UI does can be done over REST. Send the API token as `Authorization: Token $TOKEN`; the preview and accept calls need a superuser token.

```bash
# 1. Discover the categories, accepted OpenStreetMap way types and limits
curl -sk https://<manager-host>/api/v1/osm-tripwire-categories \
    -H "Authorization: Token $TOKEN"

# 2. Preview tripwires between two categories (nothing is saved)
curl -sk -X POST https://<manager-host>/api/v1/scene/<scene_uid>/osm-tripwire-previews \
    -H "Authorization: Token $TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"types": ["road", "pedestrian"]}' > preview.json

# 3. Accept the tripwires you want; other tripwires in the scene are left alone
jq '{tripwires: .tripwires}' preview.json | \
curl -sk -X POST https://<manager-host>/api/v1/scene/<scene_uid>/osm-tripwires \
    -H "Authorization: Token $TOKEN" \
    -H "Content-Type: application/json" \
    -d @-
```

- `types` takes at least two categories; each is a preset key (`road`, `pedestrian`, `bike`) or a raw OpenStreetMap way type such as `footway` or `residential`. Presets win if a name is both, so `pedestrian` is the preset, not the single `pedestrian` way type. Entries must be lowercase letters, digits and underscores, at most 40 characters, and entries that share a way type (for example `road` and `residential`) cannot be paired. Up to 12 entries are accepted.
- `pairs` replaces `types` when you need an explicit direction: `{"pairs": [["pedestrian", "road"], ["road", "bike"]]}` gives `Pedestrian -> Road` and `Road -> Bike`. Up to 32 pairs are accepted. Send `types` or `pairs`, not both.
- `bounds` (`{"minX": ..., "minY": ..., "maxX": ..., "maxY": ...}` in scene-local meters) limits the result like `Select Area` does, with the same bearing limitation.
- The accept call takes the preview shape (`uuid`, `name`, `type`, `points`) directly. It creates all tripwires in one transaction and keeps the point order, which sets the direction. A `uuid` that already exists returns `409` and creates nothing. To edit or delete tripwires afterwards, use the regular `tripwire` endpoints; merging in the UI ends in the same update and delete calls.
- The ROI flow has the same two steps: `POST /api/v1/scene/<scene_uid>/osm-roi-previews` and `POST /api/v1/scene/<scene_uid>/osm-rois`.

See the [API Reference](../../api-reference.md) (source: `docs/user-guide/api-docs/api.yaml`) for the full request and response fields.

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
- [Scenescape README](https://github.com/open-edge-platform/scenescape/blob/release-2026.3.0/README.md)
