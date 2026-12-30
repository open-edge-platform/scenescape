# How to Upgrade Scenescape

Scenescape supports only release-to-next-release transitions listed in
`tools/upgrade/compatibility.json`. Upgrade through each adjacent release when
more than one transition is required. Unknown transitions and downgrades are
refused.

The supported Docker Compose chain is exactly the adjacent transitions listed in
`tools/upgrade/compatibility.json`. At the time of writing that chain is:

```text
1.4.0 -> 2025.2 -> 2026.0.0 -> 2026.1.0 -> 2026.2.0 -> 2026.3.0 -> 2027.0.0-dev
```

Run and verify each listed hop independently, with a source checkout and target
checkout for that hop. Do not skip releases. The workflow handles these
historical boundaries:

- `1.4.0 -> 2025.2`: logical PostgreSQL 15 dump and restore into PostgreSQL 17.6, followed by the
  target release's legacy schema/data migration.
- `2025.2 -> 2026.0.0`: target legacy schema/data migration on PostgreSQL 17.6.
- `2026.0.0 -> 2026.1.0`: validated adoption of the committed `0001_initial` migration without
  recreating existing tables.
- `2026.1.0 -> 2026.2.0`: normal committed Django migrations on PostgreSQL 17.6.
- `2026.2.0 -> 2026.3.0`: logical PostgreSQL 17.6 dump and restore into PostgreSQL 18.6, followed by
  committed Django migrations through `0013_dlsps_pipeline_integration` (includes the GLB map-origin
  change in `0012_scene_map_origin`).
- `2026.3.0 -> 2027.0.0-dev`: logical PostgreSQL 18.6 dump and restore into PostgreSQL 19.0 with no
  additional Django migrations.

The automated workflow supports Docker Compose deployments. Kubernetes users
must use the read-only readiness report and operator guidance in the
[Kubernetes README](../../../kubernetes/README.md#upgrade-readiness-and-guardrails).

## Prerequisites

- Keep separate source- and target-release checkouts available until post-upgrade verification
  passes. The source checkout must match the running deployment; run upgrade commands from the
  target checkout.
- Prepare the target checkout's `.env` with the existing deployment settings. Its `SECRETSDIR`
  must reference the running deployment's secrets directory; do not generate replacement secrets.
- Use the same Compose files, profiles, project name, and secrets directory as
  the running deployment for source backup. Use the target release's Compose files for image
  preparation, service recreation, migration, and verification.
- Provide enough space for a PostgreSQL logical dump and archives of every
  persistent Docker volume.
- Resolve uncommitted deployment changes before upgrading, or explicitly accept
  them with `ALLOW_DIRTY=true` after review.
- Schedule downtime. Backup creation stops and restarts the deployment without
  deleting volumes.

## Plan the upgrade

Run preflight from the target release checkout:

```bash
make upgrade-plan \
   SOURCE_VERSION=<installed-version> \
   TARGET_VERSION=<target-version> \
  SOURCE_DEPLOYMENT_ROOT=<source-release-checkout> \
   COMPOSE_PROJECT_NAME=<project-name>
```

Review the JSON report. It includes resolved services, Compose inputs, profiles,
volumes, Git state, and transition metadata. An `unsupported` status means no
authorized adjacent path exists. An `action_required` status identifies warnings
that require review.

For custom Compose files or profiles, invoke the CLI directly and repeat each
argument:

```bash
tools/upgrade/scenescape-upgrade release-plan \
   --source-version <installed-version> \
   --target-version <target-version> \
  --source-deployment-root <source-release-checkout> \
  --source-compose-file <source-release-checkout>/compose.yml \
  --source-compose-file <source-release-checkout>/compose.override.yml \
  --source-profile controller \
  --deployment-root <target-release-checkout> \
   --project-name <project-name> \
  --compose-file <target-release-checkout>/compose.yml \
  --compose-file <target-release-checkout>/compose.override.yml \
   --profile controller
```

When `--source-compose-file` or `--source-profile` is omitted, it defaults to the target Compose
inputs. Use that shorthand only when the definitions are identical across both releases. The plan
reports source and target service, volume, Git, Compose-file, and profile inventories separately.
Review added, removed, renamed, or newly unclassified volumes before creating the backup.
The workflow refuses persistent-volume removals or physical-name changes until an explicit data
migration is implemented for that transition. This prevents a changed Compose file from silently
starting a service with empty storage.

Demo camera publishers started with `make video-source-up` are part of the same Compose project
as the core stack (see `.scenescape-demo`). Upgrade cutover must include those Compose files
(and any `docker-compose.override.yml`) so `--remove-orphans` does not drop mediaserver /
pipeline video sources. `make upgrade-plan` / `make upgrade-apply` read `.scenescape-demo`
automatically; when invoking the CLI directly, pass each video-source `-f` as an additional
`--compose-file`, or keep the marker file next to the deployment root so the CLI can expand it.
After a successful upgrade you should **not** need a manual `make video-source-up`.

Stop `make demo-mlops-flow` deployments before upgrading (the marker is not a Compose file
list). For ReID backend overrides that newly declare named volumes (`vol-reid-qdrant` /
`vol-reid-vdms`), copy existing embeddings into those volumes before cutover; otherwise the
first recreation starts with empty storage.

## Back up before cutover

Create and verify a PostgreSQL dump, persistent-volume archives, deployment
configuration, and secrets:

```bash
make upgrade-apply \
   SOURCE_VERSION=<installed-version> \
   TARGET_VERSION=<target-version> \
  SOURCE_DEPLOYMENT_ROOT=<source-release-checkout> \
   COMPOSE_PROJECT_NAME=<project-name> \
   BACKUP_DIR=<protected-backup-parent> \
   UPGRADE_STATE_DIR=<protected-operation-directory>
```

The command stops at `awaiting_database_cutover` after checksum verification.
Store the backup and operation directory securely; both contain sensitive
deployment material. Do not continue if verification fails.

For any hop with `engine_upgrade` in the compatibility manifest
(`1.4.0 -> 2025.2`, `2026.2.0 -> 2026.3.0`, and `2026.3.0 -> 2027.0.0-dev`),
continue only through `upgrade-resume`; standalone `database-migrate` does not
perform the required PostgreSQL engine transfer.

## Confirm cutover and resume

After reviewing the verified backup, prepare target images, recreate services,
apply committed Django migrations, and check Compose service health:

```bash
make upgrade-resume \
   UPGRADE_STATE_DIR=<protected-operation-directory> \
   IMAGE_ACTION=pull
```

Use `IMAGE_ACTION=build` for a source-built deployment or `IMAGE_ACTION=none`
when target images were prepared separately. If cutover records `phase: failed`,
do **not** retry `upgrade-resume`: restore the verified backup with
`make upgrade-rollback`, then start a new `make upgrade-apply`. The append-only
event log still records what failed for diagnosis.

## Verify

Re-run migration and Compose health verification at any time:

```bash
make upgrade-verify UPGRADE_STATE_DIR=<protected-operation-directory>
```

Also verify deployment-specific behavior: log in to the manager, inspect scene
and camera configuration, confirm media access, publish detector data through
MQTT, and exercise enabled mapping, analytics, and ReID services.

## Re-check 2D Regions, Tripwires, and Sensor Areas on GLB Scenes

Starting with 2026.3.0, the 2D view positions content using the world coordinates of the map image's bottom-left corner (the map origin). Before, it assumed this corner was at world `(0, 0)`. The database upgrade regenerates the 2D thumbnail, scale, and origin for every scene whose map is a `.glb` file.

For scenes that get a non-zero origin, regions, tripwires, and singleton sensor areas (circle or polygon) drawn in the 2D view before the upgrade will appear shifted on the 2D map. This is expected. Their stored world coordinates are not modified, and the new position on the map is their true world position. Shapes placed by eye against the old map were placed in the wrong world location, and analytics have been evaluated against that location.

The upgrade logs a warning for each affected scene, for example:

```text
Scene 3 (Warehouse) now has 2D map origin (-12.400, -8.150) m. Its 4 region(s), 1 tripwire(s) and 0 sensor area(s) keep their stored world coordinates but will appear shifted on the 2D map; re-check them.
```

For each scene listed, open it in the Web UI, compare the regions, tripwires, and sensor areas with the floor plan and the 3D view, and redraw any that are misplaced.

Complete this checklist after the `2026.2.0 -> 2026.3.0` hop (or any later hop that
includes migration `0012_scene_map_origin`).

## Model Management During Upgrade

Starting from 1.4.0, Scenescape stores models in Docker volumes instead of the host filesystem. This provides several benefits:

- **Automatic Preservation**: Models are automatically preserved during upgrades as Docker volumes persist across container recreations.
- **No Manual Copy Required**: You no longer need to manually copy `model_installer/models/` during upgrades.
- **Reduced Disk Usage**: Models are not duplicated between host filesystem and containers.

### Managing Models

- **To reinstall models**: `make install-models`
- **To clean models**: `make clean-models` (this will remove the Docker volume)
- **To check existing models in volume**: `docker volume ls | grep vol-models`

### Legacy Installations

If upgrading from a version that used host filesystem model storage (`model_installer/models/`), the models will be automatically reinstalled to the new Docker volume during the first deployment.

## Roll back data

Rollback is destructive: it overwrites target Docker volumes with the verified
pre-upgrade archives.

```bash
make upgrade-rollback UPGRADE_STATE_DIR=<protected-operation-directory>
```

After restoration, start the source release using the Compose configuration
saved in the backup. The command does not automatically switch Git revisions or
image tags.

Never use `rebuild-core`, `rebuild-all`, `clean-volumes`, `demo-close`, or
`docker compose down -v` during an upgrade. Those commands can remove data.

## Certificate-only maintenance

Certificate renewal is independent of release upgrades:

```bash
make certificate-check MINIMUM_VALID_DAYS=30
make certificate-renew COMPOSE_PROJECT_NAME=<project-name>
```

Renewal preserves Django, database, MQTT, and service authentication secrets.
It rotates the complete generated TLS trust set and recreates Compose services.
Distribute the new CA certificate to browsers, adapters, and external clients.

Scenescape services running on Python 3.13 or newer verify TLS chains strictly, so the root CA
certificate must contain a `keyUsage` extension that allows `keyCertSign`. CA certificates generated
by earlier releases lack it, and the services then fail with `CA cert does not include key usage
extension`. Renew the certificates with the commands above, or reissue your own CA with
`keyUsage = critical, keyCertSign, cRLSign`, before running the 2027.0.0 images.
