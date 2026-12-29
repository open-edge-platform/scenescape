<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# ADR 21: Child-Scene Creation from a Parent Area

- **Author(s)**: Scenescape
- **Date**: 2026-12-21
- **Status**: `Proposed`
- **Amends**: [ADR 13](./0013-controller-breakdown-microservices.md), [ADR 16](./0016-unified-external-source-ingestion.md), [ADR 17](./0017-geospatial-child-scene-linking.md) (no supersession; see [Differences from previous ADRs](#differences-from-previous-adrs))

## Context

An operator builds a parent scene on a central Manager, attaches many children,
and deploys each child to its own edge device. Today a child is always a scene
that already exists: the operator attaches it (ADR 17 batch attach, ADR 18
placement) and then builds its cameras, regions, tripwires, and sensors again.
When the content already exists in the parent, that is repeated work and the
child ZIP an edge device needs is empty.

The Analytics service evaluates a scene's regions and tripwires against that
scene's own objects, and objects only flow upward in a hierarchy
([ADR 13](./0013-controller-breakdown-microservices.md#recursive-hierarchy-via-sub-scenes)).
A region moved into a child therefore produces no events unless the cameras that
see it move with it.

## Decision

Add `POST /api/v1/scene/{uid}/child-links/from-area/` and an area bar action in
the Manager UI. The operator selects a rectangle of a parent scene, in scene
meters, and names a child.

- Crop the parent map to the rectangle and create a **new child scene** whose
  `map_corners_lla` is the rectangle's footprint, derived from the parent's
  corners. Create a normal `ChildScene` link with `transform_source=geospatial`.
- By default (`move_elements=true`), move the parent's elements in the
  rectangle to the child in the same transaction:
  - Regions, tripwires, and singleton sensors move when **all** their points
    (and a sensor's anchor) are inside.
  - Cameras move when their **position** is inside. A camera without a usable
    pose, or with a matrix pose, stays.
  - Moved coordinates and camera poses are rebased to the child origin by
    subtracting the rectangle's south-west corner. Both scenes share scale and
    axes, so this is a pure translation.
  - Partly overlapping elements and calibration markers stay with the parent.
- With `move_elements=false`, only the cropped child and its link are created.
- The result is an ordinary geospatial child. No ownership flag, no locked pose,
  and no parent-side editing of child content.

## Differences from previous ADRs

| ADR                                                | Previous position                                                                                                      | This ADR                                                                                                                                                                                   | Why                                                                                                                                                                                                   |
| -------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [13](./0013-controller-breakdown-microservices.md) | A node sees only its children's outputs. Aggregation only, no data flows down.                                         | **Unchanged at runtime.** No new message goes from parent to child. What changes is where a child's content comes from: it can be split off a parent once, at creation.                    | The parent loses direct tracking of the moved area and sees it through the child, which is the aggregation ADR 13 describes. Moving elements without their cameras would leave them with no objects.  |
| [13](./0013-controller-breakdown-microservices.md) | Does not say how a child is created. In practice children are created independently and attached.                      | A child can also be created from a parent area, together with its content.                                                                                                                 | Matches the operator flow: author a parent, split it across edge devices.                                                                                                                             |
| [16](./0016-unified-external-source-ingestion.md)  | Publisher-centric topics. A child is a static binding with `retrack` on the link.                                      | **Unchanged.** Topics, bindings, and `retrack` behave as before. A moved camera keeps its `sensor_id`; the scene it belongs to changes.                                                    | Detections are routed by camera ID to the scene that owns the camera, so nothing changes on the wire.                                                                                                 |
| [17](./0017-geospatial-child-scene-linking.md)     | The pose is computed from two existing scenes' corners. Both scenes' corners are inputs.                               | The child's corners are an **output** of the area, derived from the parent's corners and the rectangle. The pose is still computed with the ADR 17 path and the same residual gate.        | The child exists only because of the rectangle, so its footprint is known exactly.                                                                                                                    |
| [17](./0017-geospatial-child-scene-linking.md)     | Geospatial links are recomputed when either scene's map, scale, or corners change. Manual links are never overwritten. | **Unchanged.** A from-area link is a normal geospatial link and follows the same recompute rules. Later parent map edits do not move the child's elements, which are in the child's frame. | An earlier design added an ownership lock to exempt these links from recompute. It made two kinds of links, which is confusing in a hierarchy that also has attached scenes. Not needed for the goal. |
| [17](./0017-geospatial-child-scene-linking.md)     | Remote children cannot auto-link until the parent has the child's corners.                                             | The corners are known at creation.                                                                                                                                                         | Helps remote deployment, but this ADR does not build the local-to-remote deploy step.                                                                                                                 |
| [18](./0018-3d-child-scene-placement.md)           | Non-geo scenes are placed visually (`transform_source=visual`).                                                        | **Unchanged.** From-area requires a georeferenced parent with an image map and a scale.                                                                                                    | The footprint is computed from the parent's corners, so it has no meaning without them.                                                                                                               |

## Alternatives Considered

- **Crop only (no move).** Smallest change and fully consistent with ADR 13 and 17. The operator rebuilds every camera and region in each child. Kept as the
  opt-out (`move_elements=false`) and as the fallback if the default proves
  wrong.
- **Move regions, tripwires, and sensors but keep cameras.** Rejected. Objects
  do not flow down, so moved regions stop producing events with no error.
- **Copy elements into the child and keep the originals.** Rejected. The parent
  also shows child events, so events are counted twice.
- **Child ownership lock plus parent preview and edit delegation.** Rejected.
  Delegation is a new cross-scene write path with no precedent, and the lock
  needs an exception to ADR 17 recompute. The stated goal needs neither.

## Consequences

### Positive

- A child created from a built parent is deployable: its ZIP holds the cameras
  and elements for its area.
- No new runtime data path and no new link type.
- Creation is one database transaction. Any failure rolls back the child, its
  link, and all moves.

### Negative

- The parent no longer tracks the moved area directly. For an edge deployment
  there is a gap between creating the child and bringing its device up.
- A camera that spans the rectangle boundary is assigned by its position only.
- Calibration markers stay with the parent. Whether a moved camera needs them
  in the child for autocalibration is not verified.
- The child map is a copy of the crop. Replacing the parent map later does not
  update it.
- Matrix-pose cameras stay with the parent.
- There is no inverse operation to merge a child back into its parent.
- The `retrack` default and ReID provenance
  ([ADR 15](./0015-hierarchy-reid-provenance.md)) for objects first seen by the
  child are not verified against this flow.
- Not verified end to end: that a moved camera produces events in the child on
  a running controller. Routing was checked in code only.

## References

- [ADR 13: Controller breakdown into microservices](./0013-controller-breakdown-microservices.md)
- [ADR 16: Unified external source ingestion](./0016-unified-external-source-ingestion.md)
- [ADR 17: Geospatial child-scene linking](./0017-geospatial-child-scene-linking.md)
- [ADR 18: 3D child-scene placement](./0018-3d-child-scene-placement.md)
- [Configure a hierarchy of scenes](../user-guide/how-to-guides/build-a-scene/configure-hierarchy-of-scenes.md)
