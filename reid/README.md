<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Re-ID Service

The Re-ID service is the standalone home for the existing VDMS and Qdrant
adapters. The service exposes a backend-neutral gRPC boundary while the
Scene Controller continues to use the compatibility import paths in-process.

VDMS queries use a five-second socket timeout. A query exception or incomplete
response disconnects the client before releasing the query lock, discarding
pending replies. Normal queries and readiness probes share a rate-limited
reconnect path (at most one attempt every five seconds), so in-process Controller
callers recover without polling readiness. Failed queries are not automatically
replayed: a timed-out write may already have been applied by the backend.

## Build

```bash
make reid
```

To build all non-core services, including Re-ID:

```bash
make build-all
```

## Run with Compose

Build the image and select one backend override:

```bash
make reid

docker compose \
  -f docker-compose.yml \
  -f sample_data/compose/docker-compose.vdms-override.yml \
  up -d reid reid-service
```

The service listens on `REID_SERVICE_PORT` (default `50051`) and connects to
the backend using the existing `REID_*` settings. The baseline API declares
`Health` (including backend readiness), `FindMatches`, `FindSchemaMetadata`, `GetTrajectory`,
`PurgeExpired`, `IngestStats`, and the authorized `CreateCollection`,
`EnrollPoi`, `AppendPoiEmbeddings`, and `DeletePoi` operations. POI enrollment uses
precomputed vectors and records writer attribution; metadata management
and collection statistics remain follow-on work. Deletion uses the POI writer
token and removes only the named POI's searchable records, not its collection.
See the
[wire contract and Python client example](../docs/user-guide/microservices/reid-service/reid-service.md#baseline-grpc-contract)
for request/response shapes, validation, and status codes.

Tracker scene streams are currently ingested over MQTT, not gRPC. Controller
migration, POI metadata management, and gallery statistics are follow-on work.

## Trajectory Metadata Persistence

With ingest writes enabled, enrolled descriptors retain the authoritative
Tracker `reid_sighting.camera_id` and frame timestamp in a JSON `sighting`
property, separate from legacy persistent attributes. Each sighting includes
`camera_id`, `sighting_timestamp`, and the frame's Unix epoch seconds
(`timestamp`).
VDMS and Qdrant append records rather than overwriting a GID's earlier sightings.
These properties survive a Re-ID service restart when backend storage persists,
and expire with the general-gallery descriptor TTL (default 24 hours).

This is a best-effort diary of descriptor writes, not every video frame.
Existing quality gates, duplicate suppression, exact-match skipping, feature
slicing, and flush rules are unchanged. Missing embeddings produce no descriptor;
legacy or malformed sightings do not fabricate camera/time provenance. Repeated
embeddings retain their first valid sighting. Pending, unwritten data is in memory
and does not survive a service restart.

`GetTrajectory` returns chronological, deduplicated camera and timestamp metadata
for a GID in the configured general gallery. Unknown or expired histories return
an empty list. No images, frames, clips, or media URLs are returned; video retrieval
requires the separate media-plane integration with Stream Manager.
