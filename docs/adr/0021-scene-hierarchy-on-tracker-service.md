<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# ADR 21: Scene Hierarchy on the Tracker Service

- **Author(s)**: [Lukasz Talarczyk](https://github.com/ltalarcz), [Tomasz Dorau](https://github.com/tdorauintc)
- **Date**: 2026-12-11
- **Status**: `Proposed`
- **Related**: [ADR 7](./0007-tracker-service.md),
  [ADR 13](./0013-controller-breakdown-microservices.md),
  [ADR 15](./0015-hierarchy-reid-provenance.md),
  [ADR 16](./0016-unified-external-source-ingestion.md)
- **Implementation plan**:
  [tracker-hierarchy-parity.md](../../.github/plans/tracker-hierarchy-parity.md)

## TLDR

Scene hierarchy moves from the Scene Controller to the Tracker Service and Analytics
without a new service and without a change on the wire.

- A child scene keeps publishing its tracked objects on
  `scenescape/external/{child_scene_uid}/{thing_type}`.
- The Tracker gets a second pipeline. The **observation pipeline** turns detections
  without identity into tracks, as today. The new **track pipeline** takes tracks that
  already have an identity and moves them into the scene's frame. A message is routed by
  what it contains, not by who sent it.
- A child link is a track source of the parent scene. With `retrack=false` its tracks are
  published as they are. With `retrack=true` they get a parent ID and are deduplicated
  against the scene's own tracks. Deduplication selects one track per object; it does not
  track again.
- Analytics publishes the hierarchy output, republishes child events to the parent and
  relays remote children.

## Context

The legacy Scene Controller supports scene hierarchies: a child scene publishes its
tracked objects, and the parent transforms them with the link pose and either tracks them
again (`retrack=True`) or trusts them (`retrack=False`). The Tracker Service has none of
this; `docs/design/tracker-service.md` lists "Scene hierarchy" and "Multi-scene fusion"
as non-goals. Hierarchy is therefore one of the features that keep deployments on the
Controller, which is planned for removal (Tracker feature parity plan,
[PR #2316](https://github.com/open-edge-platform/scenescape/pull/2316)).

Earlier decisions frame the solution:

- ADR 13 describes a child scene as "pose + observations" and wants services to stay
  unaware of hierarchy specifics. It leaves "Retracking redesign" open and notes that
  current retracking "causes unnecessary ID reassignment and mishandles active trackers".
- ADR 16 makes `scenescape/external/{publisher_id}/{thing_type}` a publisher-owned topic
  that consumers bind to. Its binding record already has a reason `static_child` and a
  `retrack` field reserved for hierarchy.
- The parity plan separates two kinds of input, observations and tracks, and gives each
  its own pipeline.

Constraints from the current services:

- `scenescape/data/scene/{scene}/{type}` has one publisher, and each message is the
  complete object set. Analytics and `reid-service` rely on that.
- Global identity, sensor readings and events are produced by Analytics, after the
  Tracker.
- The Tracker is distroless, has one MQTT client without credentials, and restarts on
  every `scenescape/cmd/database` message.
- Legacy and Tracker stacks must work in the same hierarchy during the migration.

How the legacy parent handles `retrack=True` is the point this ADR changes. It feeds
child tracks to its tracker as if they were detections. A child track that is already
confirmed must then be confirmed again by every parent, and its state is estimated a
second time from positions alone; the child's velocity, rotation and uncertainty are
discarded.

## Decision

### 1. The wire does not change

A scene publishes its tracked objects on `scenescape/external/{scene_uid}/{thing_type}`
with the payload the Controller publishes today. No topic and no payload is added.

### 2. Two pipelines in the Tracker

```mermaid
flowchart LR
  MH[Message handling]
  subgraph OPL["Observation pipeline (unchanged)"]
    O1[Time-chunk batching] --> O2[Observation processing] --> O3[Multi-object tracking]
  end
  subgraph TPL["Track pipeline (new)"]
    T1["Rate regulation: latest set per source, per chunk"] --> T2[Transform with source pose]
  end
  MH -->|detections| O1
  MH -->|tracks| T1
  O3 -->|own tracks| DD[Deduplication]
  T2 -->|retrack = true| DD
  T2 -->|retrack = false| PUB[Publish]
  DD --> PUB
```

- The observation pipeline is not changed.
- The track pipeline uses the same time chunks. Rate regulation keeps the latest message
  per source and chunk. The transform applies the source pose to position, rotation and
  velocity. The tracks use the structure of the Tracker's own output tracks.
- Both pipelines end in one publish per scene, category and chunk, so
  `scenescape/data/scene` keeps one publisher and complete messages.
- The multi-object tracker (`robot_vision`) is not changed.

### 3. A child link is a track source

The parent Tracker loads child links with its scenes and subscribes to each linked
child's topic. A link is held as a generic track source: publisher, pose and `retrack`.
This is the consumer-side binding of ADR 16 with reason `static_child`. Messages from
publishers without a link are not used.

The Tracker keeps the latest set of tracks per source. A new message replaces the set, an
empty message empties it, and a set that is not replaced within `max_unreliable_time_s`
is removed. A scene that holds child tracks is processed on every chunk, so a parent
without cameras also publishes at the chunk rate.

### 4. What `retrack` means

| `retrack` | ID in the parent                     | State in the parent                                                                  | Overlap with other sources       |
| --------- | ------------------------------------ | ------------------------------------------------------------------------------------ | -------------------------------- |
| `false`   | The child's ID                       | As reported by the child, in the parent frame                                        | Duplicates, as in the Controller |
| `true`    | A parent ID, stable through handover | As reported by the child, or by the parent's own tracker when it sees the object too | Deduplicated                     |

The flag stays per link, as stored by the Manager today. For `retrack=false` the
child's velocity is published in the parent frame; the Controller's `[0, 0, 0]` is not
reproduced.

### 5. Deduplication selects, it does not track

Deduplication runs only in scenes that have a `retrack=true` source. A _member_ is one
track of one source; the scene's own tracker counts as one source. A _group_ is a set of
members taken to be the same object.

1. Child tracks are moved to the chunk time with their own velocity before distances are
   measured. This is used for matching only.
2. A member without a group joins the nearest group within the merge radius that has no
   member from the same source. Otherwise it starts a new group. Two tracks of one source
   are never merged.
3. A member stays in its group until it disappears or moves further away than the release
   distance. Groups are never merged with each other.
4. A group publishes the state of one member, unchanged: the scene's own track when it
   has one, otherwise the member it published last while it remains in the group,
   otherwise the most recently updated member. Nothing is averaged or extrapolated.
5. A group started by an own track uses that track's ID. A group started by a child track
   gets a new parent ID. The ID stays with the group while it has members.

The merge radius starts as `tracking.association.birth_cluster_radius_m` and the release
distance as 1.5 times that. Both are tuned once with a measurement on a multi-camera
dataset; the measurement is not an acceptance gate.

### 6. Analytics owns what needs identity, sensors or a second broker

Behind one flag, default off and set only when the stack runs the Tracker:

- **Hierarchy output.** Analytics publishes `external/{scene_uid}/{thing_type}` at the
  scene's `external_update_rate`. Only Analytics has global IDs and sensor readings.
- **Events.** Analytics republishes child events on the parent's topics, transformed,
  with the `from_child_scene` chain. The code is copied from the Controller, which is not
  changed.
- **Remote children.** Analytics hosts the relay, a copy of the Controller's
  `ChildSceneController`. It copies a remote child's `external/` topic to the local broker,
  feeds remote events into the republish, writes catalogs and publishes the link status.
  The Tracker never connects to a second broker.

### 7. Link changes use the existing restart

The Manager sends `scenescape/cmd/database` on every link edit, and the Tracker restarts
and reloads its scenes and links. No runtime reconfiguration is added.

### 8. ReID

Hierarchy output on the Tracker path carries no embedding. `retrack=false` keeps the
child's global ID. Child tracks never enter the observation pipeline and no ReID field is
copied from them, so a child's crop cannot be enrolled again by the parent. The
provenance and passthrough behaviour of ADR 15 is not ported here; it follows
`reid-service` and ADR 15's open questions.

### 9. Implementation order

The scene hierarchy work lands the shared track structures first. External-agent
ingestion ([PR #1984](https://github.com/open-edge-platform/scenescape/pull/1984)) lands
afterward, once it has been adapted to reuse those structures. Remote children land
last among the hierarchy changes, before the Controller is removed.

### Relationship to other decisions

- **ADR 13.** Delivers hierarchy migration (phase 6) before the Scene Graph (phase 2):
  links are read from the Manager, and only the loader changes when the Scene Graph
  exists. Answers "Retracking redesign" in part: child tracks are not tracked again, and
  overlapping coverage is deduplicated. The per-link flag is kept, and "first-assigned
  global UUID persists" is not adopted yet.
- **ADR 16.** The Tracker becomes a binder for `static_child`, and `retrack` gets a
  defined meaning for it. External agents can use the same track pipeline and stay
  `retrack=false`. The sentence "Root scenes must not emit hierarchy echoes onto the
  external topic" is relaxed: every scene publishes, as the Controller does today, and
  parents subscribe only to linked children.
- **`docs/design/tracker-service.md`.** The non-goals "Scene hierarchy" and "Multi-scene
  fusion" are removed.

## Alternatives Considered

### Track child objects again in the observation pipeline

Child tracks enter the observation pipeline as 3D detections with the link pose as sensor
pose. This is what the Controller does, and it reuses the tracker's merge across sources.
Not chosen: a confirmed child track waits again at every level (up to
`max_unreliable_time_s`), the child's velocity, rotation and uncertainty are discarded,
the observation pipeline stops being sensor-only, and sources that track themselves do
not fit.

### A second multi-object tracker over tracks

Run a tracker over own tracks and child tracks together. Rejected: the scene's own tracks
would be filtered and confirmed twice, their IDs and ReID sightings would have to be
carried through it, and it is the most code.

### No deduplication

Publish every source's tracks and ignore `retrack`. Rejected: overlapping coverage gives
duplicate objects and there is no handover, so `retrack=true` scenes lose parity.

### A separate binder service

A new service transforms child data and republishes it for the parent. Rejected: a new
image, build target and deployment entry, one more hop on the latency path, and for
trusted tracks a second publisher on the parent's scene topic.

### The Tracker publishes the hierarchy output

Rejected: the Tracker has no global identity, sensor readings or regions, so the payload
would differ from what legacy parents expect.

### The parent reads the child's `data/scene` topic

Rejected: no global identity and no sensor readings on that topic, it is not what legacy
children publish, and `external_update_rate` would not apply.

### Merge child objects in the parent's Analytics

Rejected: the parent's `data/scene` would no longer be the complete set that
`reid-service` and other consumers read.

### A second broker client in the Tracker for remote children

Rejected: credentials, TLS settings and a second client in a distroless C++ service, for
code that already exists in Python.

## Consequences

### Positive

- Hierarchy works on the Tracker path with no new service, no new topic and no change to
  `robot_vision`.
- Legacy and Tracker stacks interoperate in one hierarchy, in both directions.
- Child tracks are not filtered or confirmed twice. A child object appears in the parent
  in the next chunk, at every level.
- The observation pipeline stays sensor-only.
- The track pipeline is the same one external agents need, so it is built once.
- Scenes without `retrack=true` sources are not affected.

### Negative

- Deduplication is new tracking behaviour. It needs tuning on a dataset and can merge
  wrongly or miss a merge. When the published member of a group changes, the state can
  jump, because states are selected, not fused.
- With `retrack=true` the parent no longer smooths a noisy child. Output quality follows
  the child's tracker.
- A link edit, like any database edit, restarts the Tracker: a short gap, and
  parent-assigned IDs reset.
- Each hierarchy level adds up to one chunk period of latency.
- With default settings a child must publish at 1 Hz or more to stay continuous in the
  parent.
- Analytics gains hierarchy duties and, for remote children, a second broker connection.
  The flag must stay off while a Controller shares the broker.
- Event republish and the remote relay exist twice, in the Controller and in Analytics,
  until the Controller is removed.
- Cross-level ReID under `retrack=true` is not available on the Tracker path until ADR
  15's questions are decided.

## Open Questions

- **Group ID.** Whether a deduplicated group should take the ID of its oldest member
  ("first-assigned global UUID persists", ADR 13) instead of a parent ID. A parent ID
  keeps the behaviour that the existing retrack tests assert. Tied to ADR 15, "How should
  a retracking parent use the child's resolved global ID?".
- **Shared options.** Whether deduplication and the hold time can keep sharing
  `birth_cluster_radius_m` and `max_unreliable_time_s`, or need their own options. The
  dataset measurement answers this.

## References

- [Implementation plan](../../.github/plans/tracker-hierarchy-parity.md): parity matrix,
  contracts, phases and tests
- [Tracker feature parity plan (PR #2316)](https://github.com/open-edge-platform/scenescape/pull/2316)
- [External agents in the Tracker (PR #1984)](https://github.com/open-edge-platform/scenescape/pull/1984)
- [ADR 7: Tracker Service](./0007-tracker-service.md)
- [ADR 13: Controller Breakdown into Functionality-Aligned Microservices](./0013-controller-breakdown-microservices.md)
- [ADR 15: Hierarchy ReID Provenance and Enrollment Scope](./0015-hierarchy-reid-provenance.md)
- [ADR 16: Unified External-Source Ingestion Contract](./0016-unified-external-source-ingestion.md)
- [Tracker Service design](../design/tracker-service.md)
- [ReID Service design](../design/reid-service.md)
