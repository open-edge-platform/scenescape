<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Deploy Scenescape on Docker

This guide deploys a clean Scenescape instance with Docker Compose: an empty scene database, without the bundled demo video sources or preloaded demo scenes. To run the demo instead, see [Deploy the Demo](./deploy-demo.md).

- **Time to Complete:** 15-30 minutes

## Prerequisites

- Verify you meet the [System Requirements](../../get-started/system-requirements.md), including Docker.
- A checkout of the Scenescape repository (see [Get Scenescape](../../get-started/installation.md#step-1-get-scenescape)).
- Complete [Preparation](./preparation.md) for source-built or prebuilt images.

## Deploy

Before deploying for the first time, set the `SUPASS` environment variable to the super user password for logging into Scenescape. This should be different from your system user's password:

```bash
export SUPASS='<choose-a-strong-admin-password>'
```

Then, from the repository root, start the default Controller + Analytics deployment:

```bash
make deploy
```

`make deploy` regenerates `docker-compose.yml` and `.env` on every invocation, overwriting edits to those files, then starts the `controller` profile. It requires `SUPASS` for the initial administrator account. Image, secret, and model preparation is covered in [Preparation](./preparation.md).

If you want to keep persistent Compose customizations, such as a different Mapping image, in a separate override file and pass it through `DEPLOY_COMPOSE_ARGS`:

```bash
make deploy DEPLOY_COMPOSE_ARGS='-f docker-compose.yml -f docker-compose.custom.yml'
```

The generated `.env` is also overwritten on each run. Keep custom environment values in the shell or a separate env file and pass that file with `DEPLOY_COMPOSE_ARGS='--env-file .env.custom -f docker-compose.yml -f docker-compose.custom.yml'`.

This starts the Scenescape core: the web application, database, broker, NTP server, Scene Controller, Analytics, and Auto Camera Calibration. It does not start the separate demo video-source stack, and it does not upload any demo scenes.

Verify the containers are running:

```bash
docker compose --profile controller ps
```

## Verify a Successful Deployment

If you are running remotely, connect using `https://<ip_address>` or `https://<hostname>`, using the correct IP address or hostname of the remote Scenescape system. If accessing on a local system, use `https://localhost`. If you see a certificate warning, click the prompts to continue to the site. For example, in Chrome click "Advanced" and then "Proceed to &lt;ip_address> (unsafe)".

> [!NOTE]
> These certificate warnings are expected due to the use of a self-signed certificate for
> initial deployment purposes. This certificate is generated at deploy time and is unique to the instance.

Sign in as `admin` with the password assigned to `SUPASS`.

The scene list is empty. Import or create your own scene and configure its cameras and analytics inputs before expecting detections or tracks; see [Build a Scene](../build-a-scene/index.md).

## Docker Compose Profiles

Scenescape uses [Docker Compose profiles](https://docs.docker.com/compose/how-tos/profiles/) to organize services into logical groups. When starting or stopping services, you must specify the same profile(s) used during deployment.

The following profiles are available:

| Profile             | Description                                                                                |
| ------------------- | ------------------------------------------------------------------------------------------ |
| `controller`        | Scene Controller (tracking) + Analytics + Positioning. Used by this guide and `make demo`. |
| `mapping`           | Enables mapping service.                                                                   |
| `cluster-analytics` | Enables cluster-analytics service.                                                         |
| `tracker`           | Tracker + Analytics + Positioning (no Scene Controller). Used by `make demo-tracker`.      |

Positioning connects to the standard broker TLS listener on port 1883 with the
`positioning.auth` credentials, like the other SceneScape services. At startup it
validates its configured sources against `deployment/positioning-assignments.json`
and publishes only the status and pose topics of its resolver and assigned sources.
Protect ONVIF camera traffic with the host firewall: Compose does not provide
portable egress CIDR policies.

`CONTROLLER_PTZ_ENABLED` and `CONTROLLER_PTZ_SHADOW_MODE` default to `false`.
Do not enable either mode until the Controller's shadow acceptance gate passes. The
Tracker does not consume poses yet.

> [!NOTE]
> **ReID backends:** For raw Compose, add exactly one of `sample_data/compose/compose.vdms-override.yml`
> or `sample_data/compose/compose.qdrant-override.yml`. Both overrides provide the same logical
> `reid` service, shared host `reid.scenescape.intel.com`, port `55555`, TLS settings, and
> certificates. See [Selecting the ReID Vector Database Backend](../../other-topics/how-to-enable-reidentification.md#selecting-the-reid-vector-database-backend).

Profiles can be specified on the command line with `--profile`:

```console
docker compose --profile controller up -d
```

Multiple profiles can be combined:

```console
docker compose --profile controller --profile mapping up -d
```

Alternatively, profiles can be set via the `COMPOSE_PROFILES` environment variable:

```console
export COMPOSE_PROFILES=controller
docker compose up -d
```

For multiple profiles, use a comma-separated list:

```console
export COMPOSE_PROFILES=controller,mapping
docker compose up -d
```

## (Optional) Select the Mapping Model

> [!NOTE]
> This section is applicable only when mapping profile is selected.

Each Mapping image contains exactly one 3D reconstruction model, fixed at build time. The `mapping` service in `docker-compose.yml` uses `intel/scenescape-mapping:${VERSION}`, which is MapAnything. To run VGGT, change its `image` to `intel/scenescape-mapping:${VERSION}-vggt`.

The selected variant must exist locally or on Docker Hub. The root `make build-all` builds only the default MapAnything image; build both variants with `make -C mapping build-all` (see [Build Mapping Service from Source](../../microservices/mapping-service/build-from-source.md)).

For more details, see the [Docker Compose profiles documentation](https://docs.docker.com/compose/how-tos/profiles/) and the [COMPOSE_PROFILES environment variable reference](https://docs.docker.com/compose/how-tos/environment-variables/envvars/#compose_profiles).

> [!NOTE]
> The `--profile` flags used with `docker compose down` must match those used when starting
> the services. Otherwise, containers started under a specific profile will remain running.

## (Optional) Use Local OpenStreetMap Data

To run `Suggest ROIs with OSM` without the ohsome API, install a local OpenStreetMap extract once and add the override file `sample_data/compose/compose.osm-override.yml`. It is a Compose override, not a profile: it mounts the `<COMPOSE_PROJECT_NAME>_vol-osm` volume read-only into `web` and sets `OSM_SOURCE=local` and `OSM_DATA_DIR`.

```bash
make install-osm OSM_EXTRACT=europe/monaco-latest.osm.pbf
make deploy DEPLOY_COMPOSE_ARGS='-f docker-compose.yml -f sample_data/compose/compose.osm-override.yml'
```

With raw Compose, add `-f docker-compose.yml -f sample_data/compose/compose.osm-override.yml` before the profile flags. Installing, refreshing and the related variables are described in [Configure Geospatial Map Service API Keys](../build-a-scene/configure-geospatial-map-service-api-keys.md#local-openstreetmap-data-optional). Refreshing is optional.

## Stopping and Starting

To stop the containers, use the following command in the project directory (see [Docker Compose Profiles](#docker-compose-profiles) for details on choosing profiles):

```console
docker compose --profile controller down --remove-orphans
```

To start again after the first time:

```console
docker compose --profile controller up -d
```
