# Configure Geospatial Map Service API Keys

## API Key Configuration

The geospatial mapping functionality requires API keys for Google Maps or Mapbox. The OpenStreetMap-based [auto-ROI generation feature](./configure-spatial-analytics.md#auto-generate-rois-from-openstreetmap-geospatial-scenes) needs either a separate OpenStreetMap (ohsome API) key or [local OpenStreetMap data](#local-openstreetmap-data-optional). These should be configured as environment variables for security.

### Environment Variables For API Keys

```bash
# Google Maps API Key (for Google Maps provider)
export GOOGLE_MAPS_API_KEY="your_google_maps_api_key_here"

# Mapbox API Key (for Mapbox provider)
export MAPBOX_API_KEY="your_mapbox_api_key_here"

# OpenStreetMap API Key (for the "Suggest ROIs with OSM" auto-ROI feature)
export OHSOME_API_KEY="your_ohsome_api_key_here"
```

### Getting API Keys

#### Google Maps API Key

1. Go to [Google Cloud Console](https://console.cloud.google.com/).
2. Create a new project or select an existing one.
3. Enable the following APIs:
   - Maps JavaScript API
   - Maps Static API
   - Geocoding API
4. Create credentials → API Key.
5. Restrict the API key to your domain for security.

#### Mapbox API Key

1. Go to [Mapbox Account](https://console.mapbox.com/).
2. Create an account or sign in.
3. Go to the Access Tokens section.
4. Create a new token or use the default public token.
5. Ensure it has the required scopes for your use case.

#### OpenStreetMap (ohsome) API Key

1. Sign up for a free key at [HeiGIT's ohsome account portal](https://account.heigit.org/signup).
2. Set it as the `OHSOME_API_KEY` environment variable. Without it, the `Suggest ROIs with OSM` button is disabled.

Optionally, set `OSM_MAX_ROI_FEATURES` to change the maximum number of OpenStreetMap ways processed per query (default `200`, allowed range `1`–`1000`). Queries returning more ways fail with a request to select a smaller area. Invalid values fall back to the default.

#### Local OpenStreetMap data (optional)

Instead of the ohsome API, the `Suggest ROIs with OSM` feature can read road data from a local file. This needs no API key and no internet access at run time. The default source stays `ohsome`, so existing deployments are unaffected.

| Variable       | Default          | Description                                                                                             |
| -------------- | ---------------- | ------------------------------------------------------------------------------------------------------- |
| `OSM_SOURCE`   | `ohsome`         | `ohsome` or `local`. Any other value is reported as a configuration error; there is no silent fallback. |
| `OSM_DATA_DIR` | `/workspace/osm` | Directory in the `web` container that holds `meta.json` and the `roads-<id>.parquet` file it names (set by the override file). |

1. Install the data once. `OSM_EXTRACT` is a path on `download.geofabrik.de`, for example `europe/monaco-latest.osm.pbf`:

   ```bash
   make install-osm OSM_EXTRACT=europe/monaco-latest.osm.pbf
   ```

   This builds a small importer image on demand, downloads the extract (HTTPS, fixed host, redirects only to that host, size limit `OSM_MAX_DOWNLOAD_MB`, default `2048`), converts it to the `<COMPOSE_PROJECT_NAME>_vol-osm` volume and then discards the download. Use `OSM_PBF=<file.osm.pbf>` to convert a file you already have instead of downloading. Conversion keeps all roads of the extract in memory, so choose a regional extract.

2. Deploy with the override file. It is an override, not a Compose profile. See [Deploy Scenescape on Docker](../deployment/deploy-docker.md#optional-use-local-openstreetmap-data):

   ```bash
   make deploy DEPLOY_COMPOSE_ARGS='-f docker-compose.yml -f sample_data/compose/compose.osm-override.yml'
   ```

#### Choosing a Geofabrik extract

`OSM_EXTRACT` must be a path under [download.geofabrik.de](https://download.geofabrik.de/). Paths use lowercase letters, digits, `-` and `/`, and end in `.osm.pbf`. Examples:

- `europe/monaco-latest.osm.pbf` (small, for a first test)
- `north-america/us/california-latest.osm.pbf` (regional)

Keep these constraints in mind:

- **Size:** The download is capped at `OSM_MAX_DOWNLOAD_MB` (default `2048`). Choose a regional extract, not a planet-scale file, because conversion keeps all roads of the extract in memory.
- **Coverage:** Suggestions only cover the installed extract. Choose the region that contains the scenes you want to annotate.
- **Network:** The download uses HTTPS to `download.geofabrik.de` only. Redirects are followed only to that host, and `HTTP(S)_PROXY` is honored.
- **Offline installs:** Download the `.osm.pbf` yourself and pass it with `OSM_PBF=<file.osm.pbf>`. `OSM_EXTRACT` is optional in that case, but `meta.json` then records no Geofabrik path.

The data keeps working indefinitely; refreshing is optional and never required. There is no scheduler and no expiry. To refresh, run `make refresh-osm` (the same as `make install-osm OSM_REFRESH=true`), which re-downloads the extract recorded in `meta.json`; add `OSM_EXTRACT=<path>` to switch extract. A running manager picks up new data without a restart, and a failed refresh leaves the existing data unchanged. Running `make install-osm` again with the same extract does nothing. With a different `OSM_EXTRACT` (or `OSM_PBF`), it asks whether to replace the installed data; answer `n` to keep it. In a non-interactive shell it exits with an error, so use `OSM_REFRESH=true` to replace the data without a prompt.

The installed data is a snapshot of the extract at download time, not the latest OpenStreetMap state, and `meta.json` records its source, download time and checksum. Suggestions only cover the installed area: a scene outside it reports that the area is not covered, and a missing data file disables the button with a message naming `make install-osm`, and an unreadable or unsupported file is reported when you request suggestions.

> [!NOTE]
> Map data © OpenStreetMap contributors, available under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). This applies to both the ohsome and the local source, including regions derived from it.

### Docker Deployment

When deploying with Docker, add the environment variables to your docker-compose.yml:

```yaml
services:
  manager:
    environment:
      # set api key for the mapping service of choice. you need only one.
      - GOOGLE_MAPS_API_KEY=your_google_maps_api_key_here
      - MAPBOX_API_KEY=your_mapbox_api_key_here
      # required only to use the OSM auto-ROI generation feature
      - OHSOME_API_KEY=your_ohsome_api_key_here
      # optional cap on OpenStreetMap ways per query (default 200, max 1000)
      - OSM_MAX_ROI_FEATURES=200
```

### Security Notes

- **Never commit API keys to source code**
- Use environment variables for all deployments
- Restrict API keys to specific domains/IPs when possible
- Rotate API keys regularly
- Monitor API usage for unexpected spikes

### Troubleshooting

If maps are not loading:

1. Check browser console for API key errors
2. Verify environment variables are set correctly
3. Ensure API keys have proper permissions/scopes
4. Check API quotas and billing (for Google Maps)
