# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Safety-hardened server-side helper for querying the ohsome API (HeiGIT).

Fetches OSM road/footway geometries for a scene's map bounding box.
Requires an ohsome API key: sign up at https://account.heigit.org/signup
and set it in the OHSOME_API_KEY environment variable.

Security controls (see .github/skills/security/SKILL.md):
- Endpoint is restricted to an HTTPS allow-list; no user-supplied URLs.
- The ohsome filter string is a fixed constant; no free-form/user-controlled
  text is ever concatenated into it (no filter-injection surface).
- The bbox is re-validated (range + max span) here regardless of what the
  browser sent; client input is never trusted as-is.
- API key is read only from the OHSOME_API_KEY environment variable; never
  hardcoded or logged.
- Responses are read with a hard size cap to avoid resource exhaustion.
- TLS certificate verification is never disabled.
- Requests are throttled and retried with bounded attempts/backoff.
"""

import io
import logging
import os
import time

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import fcntl

import pandas as pd
import requests
from shapely import wkb

logger = logging.getLogger(__name__)

# Publicly documented ohsome API instance; arbitrary/user-supplied endpoints
# are always rejected.
ALLOWED_OHSOME_ENDPOINTS = (
  "https://api.heigit.org/ohsome-api/v2-rc",
)
DEFAULT_ENDPOINT = ALLOWED_OHSOME_ENDPOINTS[0]
EXTRACTION_PATH = "/extraction/features.parquet"

# Fixed, non-user-controlled ohsome filter (see docs.ohsome.org/.../filter.html).
ROAD_FILTER = "type:way and (highway=* or footway=*)"

API_KEY_ENV_VAR = "OHSOME_API_KEY"
OSM_SOURCE_ENV_VAR = "OSM_SOURCE"
OSM_SOURCES = ("ohsome", "local")
DEFAULT_OSM_SOURCE = OSM_SOURCES[0]
USER_AGENT = "scenescape-manager-osm-query/0.1 (+https://github.com/open-edge-platform/scenescape)"

REQUEST_TIMEOUT_S = 30
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MIN_REQUEST_INTERVAL_S = 1.0
MAX_RETRIES = 3
RETRY_BACKOFF_S = 2.0
MAX_BBOX_SPAN_DEG = 0.05  # ~5.5km at the equator; keeps queries/responses small
# Safety cap on raw ways processed for geometry extraction; override via OSM_MAX_ROI_FEATURES.
MAX_ROI_FEATURES_ENV_VAR = "OSM_MAX_ROI_FEATURES"
DEFAULT_MAX_ROI_FEATURES = 200
MAX_ROI_FEATURES_LIMIT = 1000

_last_request_time = 0.0
_THROTTLE_LOCK_PATH = "/tmp/.scenescape_osm_throttle.lock"


class OsmQueryError(Exception):
  """Raised when an ohsome request cannot be safely built or completed."""


class FeatureLimitError(OsmQueryError):
  """Raised when a query returns more ways than the configured cap; not retried."""


class OsmConfigError(OsmQueryError):
  """Raised when the OSM source is misconfigured or its local data is missing or unusable."""


class OsmCoverageError(OsmQueryError):
  """Raised when the requested area is outside the installed local OSM data."""


@dataclass(frozen=True)
class BoundingBox:
  south: float
  west: float
  north: float
  east: float

  def as_aoi(self) -> List[float]:
    # ohsome's AOI order is [xmin, ymin, xmax, ymax] i.e. [west, south, east, north].
    return [self.west, self.south, self.east, self.north]


def validate_bbox(south: float, west: float, north: float, east: float) -> BoundingBox:
  """Re-validate a browser-supplied bbox; never trust it as-is."""
  values = (south, west, north, east)
  if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
    raise OsmQueryError("bbox values must be numeric")
  if not (-90.0 <= south <= 90.0) or not (-90.0 <= north <= 90.0):
    raise OsmQueryError("latitude out of range [-90, 90]")
  if not (-180.0 <= west <= 180.0) or not (-180.0 <= east <= 180.0):
    raise OsmQueryError("longitude out of range [-180, 180]")
  if south >= north:
    raise OsmQueryError("south must be less than north")
  if west >= east:
    raise OsmQueryError("west must be less than east")
  if (north - south) > MAX_BBOX_SPAN_DEG or (east - west) > MAX_BBOX_SPAN_DEG:
    raise OsmQueryError(f"bbox span exceeds max allowed of {MAX_BBOX_SPAN_DEG} degrees")
  return BoundingBox(south=south, west=west, north=north, east=east)


def validate_endpoint(endpoint: str) -> str:
  """Ensure the ohsome endpoint is on the trusted, HTTPS-only allow-list."""
  if endpoint not in ALLOWED_OHSOME_ENDPOINTS:
    raise OsmQueryError(f"ohsome endpoint not in allow-list: {endpoint}")
  if urlparse(endpoint).scheme != "https":
    raise OsmQueryError(f"ohsome endpoint must use HTTPS: {endpoint}")
  return endpoint


def get_api_key() -> str:
  """Read the ohsome API key from the environment; never hardcode or log it."""
  api_key = os.environ.get(API_KEY_ENV_VAR)
  if not api_key:
    raise OsmQueryError(f"Missing ohsome API key: set the {API_KEY_ENV_VAR} environment variable")
  return api_key


def get_osm_source() -> str:
  """Read OSM_SOURCE per call; anything but 'ohsome' (default) or 'local' is an error."""
  source = os.environ.get(OSM_SOURCE_ENV_VAR, "").strip() or DEFAULT_OSM_SOURCE
  if source not in OSM_SOURCES:
    raise OsmConfigError(f"Invalid {OSM_SOURCE_ENV_VAR}={source!r}; expected one of {OSM_SOURCES}")
  return source


def get_osm_unavailable_reason() -> Optional[str]:
  """Why the selected OSM source cannot be used right now, or None when it can."""
  try:
    source = get_osm_source()
  except OsmConfigError as exc:
    return str(exc)
  if source == "local":
    from . import osm_local  # lazy: osm_local imports this module
    return osm_local.missing_data_reason()
  if not os.environ.get(API_KEY_ENV_VAR):
    return f"OSM API key ({API_KEY_ENV_VAR}) is not configured"
  return None


def get_max_roi_features() -> int:
  """Read the way-count cap from the environment, falling back to the default if unset or invalid."""
  raw = os.environ.get(MAX_ROI_FEATURES_ENV_VAR, "").strip()
  if not raw:
    return DEFAULT_MAX_ROI_FEATURES
  try:
    value = int(raw)
  except ValueError:
    value = 0
  if not 1 <= value <= MAX_ROI_FEATURES_LIMIT:
    logger.warning(
      f"Ignoring invalid {MAX_ROI_FEATURES_ENV_VAR}={raw!r}; expected an integer in "
      f"[1, {MAX_ROI_FEATURES_LIMIT}]. Using {DEFAULT_MAX_ROI_FEATURES}."
    )
    return DEFAULT_MAX_ROI_FEATURES
  return value


def _throttle() -> None:
  """Enforce a minimum interval between requests to be a good API citizen.

  Uses a flock-ed state file so the interval is shared across worker
  processes, not just within the one handling this request.
  """
  global _last_request_time
  with open(_THROTTLE_LOCK_PATH, "a+") as lock_file:
    fcntl.flock(lock_file, fcntl.LOCK_EX)
    try:
      lock_file.seek(0)
      raw = lock_file.read().strip()
      last = float(raw) if raw else _last_request_time
      elapsed = time.monotonic() - last
      if elapsed < MIN_REQUEST_INTERVAL_S:
        time.sleep(MIN_REQUEST_INTERVAL_S - elapsed)
      _last_request_time = time.monotonic()
      lock_file.seek(0)
      lock_file.truncate()
      lock_file.write(str(_last_request_time))
    finally:
      fcntl.flock(lock_file, fcntl.LOCK_UN)
  return


def _read_bounded(response: requests.Response) -> bytes:
  """Read a streamed response body, enforcing a max size to avoid resource exhaustion."""
  content_length = response.headers.get("Content-Length")
  # Defensively parse Content-Length header; use size cap if header is malformed or missing
  if content_length is not None:
    try:
      parsed_content_length = int(content_length)
      if parsed_content_length > MAX_RESPONSE_BYTES:
        raise OsmQueryError(f"Response too large ({content_length} bytes)")
    except (TypeError, ValueError):
      logger.warning(
        "Ignoring malformed Content-Length header from ohsome response: %r; "
        "will enforce max size during streaming",
        content_length,
      )

  chunks: List[bytes] = []
  total = 0
  for chunk in response.iter_content(chunk_size=65536):
    total += len(chunk)
    if total > MAX_RESPONSE_BYTES:
      raise OsmQueryError(f"Response exceeded max size of {MAX_RESPONSE_BYTES} bytes")
    chunks.append(chunk)
  return b"".join(chunks)


def _feature_type(tags: dict) -> str:
  """Extract the road type from OSM tags, with sensible fallbacks."""
  if not isinstance(tags, dict):
    return "way"
  return tags.get("highway") or tags.get("footway") or "way"


def _normalize_tags(raw_tags: Any) -> Dict[str, Any]:
  """Convert the parquet 'tags' column into a plain dict.

  Pandas/pyarrow decode the underlying Map<string,string> column as a list
  of [key, value] pairs (not a dict), so downstream dict-based tag lookups
  (width/lanes extraction, type detection) would otherwise silently no-op.
  """
  if isinstance(raw_tags, dict):
    return raw_tags
  if raw_tags is None:
    return {}
  try:
    return {str(k): v for k, v in raw_tags}
  except (TypeError, ValueError):
    logger.warning(f"Unable to parse OSM tags, unexpected format: {type(raw_tags)}")
    return {}


def _row_to_geometries(row) -> List[Dict[str, Any]]:
  """Decode one parquet row into zero or more geometry dicts.

  A MultiLineString row is split into one dict per sub-line (see module
  docstring for why disconnected segments must not be bridged).
  """
  tags = _normalize_tags(row.get("tags"))
  way_type = _feature_type(tags)
  geom_bytes = row.get("geom")
  if geom_bytes is None:
    return []

  try:
    geom = wkb.loads(geom_bytes)
  except Exception as exc:
    logger.warning(f"Failed to decode WKB geometry for way {row.get('osm_id')}: {exc}")
    return []

  if geom.geom_type == "LineString":
    coords = [(lat, lng) for lng, lat in geom.coords]
    return [{"type": way_type, "coords": coords, "tags": tags}]
  if geom.geom_type == "MultiLineString":
    # Emit each line component separately. Concatenating disconnected segments
    # creates artificial bridges in buffered polygons (e.g., across tunnels/rivers).
    return [
      {"type": way_type, "coords": coords, "tags": tags}
      for line in geom.geoms
      if (coords := [(lat, lng) for lng, lat in line.coords])
    ]
  return []


def _rows_to_results(ways) -> List[Dict[str, Any]]:
  """Decode every way row into its geometry dict(s)."""
  results: List[Dict[str, Any]] = []
  for _, row in ways.iterrows():
    results.extend(_row_to_geometries(row))
  return results


def _fetch_ways(url: str, body: dict, headers: dict, max_features: int) -> List[Dict[str, Any]]:
  """Perform one throttled ohsome request and decode its ways into geometries.

  Raises FeatureLimitError if the response exceeds max_features (not retried),
  or OsmQueryError/requests.RequestException on transport/parsing failure
  (retried by the caller).
  """
  _throttle()
  response = requests.post(
    url,
    json=body,
    headers=headers,
    timeout=REQUEST_TIMEOUT_S,
    stream=True,
  )
  response.raise_for_status()
  content = _read_bounded(response)
  features_df = pd.read_parquet(io.BytesIO(content))
  ways = features_df[features_df["osm_type"] == "way"]

  if len(ways) > max_features:
    raise FeatureLimitError(
      f"Query returned {len(ways)} ways, exceeding limit of {max_features}. "
      "Please shrink the bounding box."
    )

  results = _rows_to_results(ways)
  logger.info(
    f"ohsome geometry query succeeded: url={url} way_count={len(ways)} "
    f"geometry_count={len(results)}"
  )
  return results


def query_osm_ways_geometry(
  south: float, west: float, north: float, east: float,
  endpoint: str = DEFAULT_ENDPOINT,
) -> List[Dict[str, Any]]:
  """Query ohsome for road/footway ways in a bbox and return geometry.

  Returns a list of dicts, each with keys:
    - "type": OSM road type (highway, footway, or fallback "way")
    - "coords": list of (lat, lng) tuples representing the line geometry
    - "tags": dict of OSM tags for the way (e.g., width, lanes, footway, surface)
  If any way is a MultiLineString, it is split into one entry per sub-line,
  preserving the same tags/type for each. This avoids creating artificial bridges
  across disconnected segments (tunnels, rivers, etc.).

  Raises OsmQueryError if the bbox is too large for geometry extraction or if
  the upstream request fails.
  """
  bbox = validate_bbox(south, west, north, east)
  if get_osm_source() == "local":
    from . import osm_local  # lazy: osm_local imports this module
    return osm_local.query_local_ways(bbox, get_max_roi_features())
  endpoint = validate_endpoint(endpoint)
  api_key = get_api_key()
  aoi = bbox.as_aoi()
  body = {"aoi": aoi, "filter": ROAD_FILTER, "time": "latest", "clip": True}
  headers = {"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT}
  url = endpoint + EXTRACTION_PATH
  max_features = get_max_roi_features()

  logger.info(f"Querying ohsome for geometries: url={url} aoi={aoi}")

  last_error: Optional[Exception] = None
  for attempt in range(1, MAX_RETRIES + 1):
    try:
      return _fetch_ways(url, body, headers, max_features)
    except FeatureLimitError:
      raise
    except (requests.RequestException, OsmQueryError, OSError, ValueError) as exc:
      last_error = exc
      logger.warning(f"ohsome request attempt {attempt}/{MAX_RETRIES} failed: url={url} error={exc}")
      if attempt < MAX_RETRIES:
        time.sleep(RETRY_BACKOFF_S * attempt)

  raise OsmQueryError(f"ohsome geometry query failed after {MAX_RETRIES} attempts: {last_error}")

