# SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
import re
import tempfile
import uuid
from zipfile import ZipFile

from django.conf import settings
from django.core.exceptions import ValidationError
import numpy as np
import open3d as o3d
from PIL import Image
from plyfile import PlyData, PlyParseError

from scene_common.earth_lla import signedArea

# Allow-list character class (letters, digits, space, dash, underscore, dot).
# SCENE_NAME_DB_PATTERN is POSIX-safe for PostgreSQL CheckConstraint (no lookarounds).
# SCENE_NAME_PATTERN is the canonical full rule for Python validation; api.yaml
# Scene.name.pattern must match it (enforced by test_scene_name_validation).
# DB Q filters in models/migrations encode the same leading-'.' / '..' bans.
SCENE_NAME_CHAR_CLASS = r'[\w \-.]'
SCENE_NAME_DB_PATTERN = rf'^{SCENE_NAME_CHAR_CLASS}+$'
SCENE_NAME_PATTERN = rf'^(?!.*\.\.)(?!\.){SCENE_NAME_CHAR_CLASS}+$'
SCENE_NAME_RE = re.compile(SCENE_NAME_PATTERN)

# Camera IDs are used as one MQTT topic level (scenescape/data/camera/<id>) by the publisher.
CAMERA_ID_MAX_LENGTH = 20
CAMERA_ID_FORBIDDEN = ('/', '+', '#', '\x00')

# Videos are only accepted as input to Generate Mesh, never stored as the scene map.
ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
VIDEO_MAP_ERROR = ("Video files cannot be used as a scene map. Create the scene first, "
                   "then upload the video with Generate Mesh on the scene's edit page.")

def camera_id_topic_error(value):
  """Return why ``value`` cannot be a camera ID, or None when it can."""
  if not isinstance(value, str) or not value:
    return "must be a non-empty MQTT topic segment."
  if len(value) > CAMERA_ID_MAX_LENGTH:
    return f"must contain no more than {CAMERA_ID_MAX_LENGTH} characters."
  if any(character in value for character in CAMERA_ID_FORBIDDEN):
    return "must be a single MQTT topic segment without '/', '+', '#', or NUL."
  return None

def is_valid_scene_name(name):
  return bool(name) and bool(SCENE_NAME_RE.fullmatch(name))

def sanitize_scene_name(name, used_names):
  """Normalize a legacy scene name to satisfy SCENE_NAME_PATTERN and uniqueness."""
  cleaned = re.sub(r'[^\w \-.]', '_', name or '')
  while '..' in cleaned:
    cleaned = cleaned.replace('..', '_')
  # Strip leading whitespace and dots together so names like " .hidden"
  # become "hidden" (lstrip('.') alone leaves a leading dot after strip).
  cleaned = cleaned.lstrip(' .').strip() or 'scene'
  cleaned = cleaned[:200]
  candidate = cleaned
  suffix = 1
  while candidate in used_names or not is_valid_scene_name(candidate):
    suffix_str = f'_{suffix}'
    candidate = f"{cleaned[:200 - len(suffix_str)]}{suffix_str}"
    suffix += 1
  return candidate

def validate_scene_name(value):
  if not is_valid_scene_name(value):
    raise ValidationError(
        "Scene name may only contain letters, digits, spaces, dashes, underscores, and dots, "
        "and may not start with a dot or contain '..'.")
  return value

from scene_common import log

def validate_glb(value):
  with tempfile.NamedTemporaryFile(suffix=".glb") as glb_file:
    glb_file.write(value.read())
    glb_file.flush()
    try:
      mesh = o3d.io.read_triangle_model(glb_file.name)
      if len(mesh.meshes) == 0 or mesh.materials[0].shader is None:
        raise ValidationError("Only valid glTF binary (.glb) files are supported for 3D assets.")
    except ValidationError:
      raise
    except Exception as e:
      raise ValidationError(f"Failed to read glTF binary (.glb) file: {e}")
    finally:
      value.seek(0)
  return value

def validate_image(value):
  with Image.open(value) as img:
    try:
      img.verify()
    except Exception as e:
      raise ValidationError(f'Failed to read image file.{e}')
    header = img.format.lower()
    extension = os.path.splitext(value.name)[1].lower()[1:]
    extension = "jpeg" if extension == "jpg" else extension
    if header != extension:
      raise ValidationError(f"Mismatch between file extension {extension} and file header {header}")
  return value

def validate_ply(value):
  try:
    # plyfile's ASCII TextIOWrapper closes its stream; validate a separate copy.
    with tempfile.NamedTemporaryFile(suffix=".ply") as ply_file:
      for chunk in value.chunks():
        ply_file.write(chunk)
      ply_file.flush()
      PlyData.read(ply_file.name)
  except (PlyParseError, ValueError) as exc:
    raise ValidationError("Invalid PLY file") from exc
  finally:
    value.seek(0)
  return value

def validate_map_file(value):
  ext = os.path.splitext(value.name)[1].lower()[1:]
  if f".{ext}" in ALLOWED_VIDEO_EXTENSIONS:
    raise ValidationError(VIDEO_MAP_ERROR)
  if ext == "glb":
    validate_glb(value)
  elif ext == "zip":
    validate_zip_file(value)
  elif ext in ["jpg", "jpeg", "png"]:
    validate_image(value)
  elif ext == "ply":
    validate_ply(value)
  return

def add_form_error(error, form):
  error = error.args[0]
  key = error[error.find('(') + 1: error.find(')')]
  form.add_error(key, "Sensor with this {} already exists.".format(key.capitalize()))
  return form

def poly_datasets(filenames, is_map_glb):
  """! Filter for polycam dataset folders"""
  if not filenames:
    return [], ["Empty zip file"]
  folders = set()
  for f in filenames:
    if '/' in f:
      tf = f.split('/')[0]
    if tf != "keyframes":
      folders.add(tf)

  valid_datasets, error = [], None
  if not folders:
    folders = {""}
  for folder in folders:
    is_valid, error_msg = is_polycam_dataset(folder, filenames, is_map_glb)
    if is_valid:
      valid_datasets.append(folder)
    elif error_msg:
      error = f"{folder}: {error_msg}"
      return [], [error]
  return valid_datasets, error

def is_polycam_dataset(basefilename, filenames, is_map_glb):
  """! Verify required polycam dataset structure.

  @param  basefilename   Dataset files path prefix
  @param  filenames      List of files in the dataset zip file
  @return boolean        Is the input a valid polycam dataset
  """
  prefix = f"{basefilename}/" if basefilename else ""

  if f"{prefix}mesh_info.json" not in filenames:
    return False, f"Missing {prefix}mesh_info.json file"

  if not is_map_glb and f"{prefix}raw.glb" not in filenames:
    return False, f"Missing {prefix}raw.glb file. This is required unless map is a glb file."

  keyframes = [f for f in filenames if f.startswith(f"{prefix}keyframes/")]
  if not keyframes:
    return False, "Missing keyframes folder"

  images = [f for f in keyframes if "/images/" in f and f.endswith(".jpg")]
  depth = [f for f in keyframes if "/depth/" in f and f.endswith(".png")]
  cameras = [f for f in keyframes if "/cameras/" in f and f.endswith(".json")]

  counts = [len(images), len(depth), len(cameras)]
  if not (counts[0] == counts[1] == counts[2] > 0):
    return False, f"Image count mismatch: {counts[0]} images, {counts[1]} depth, {counts[2]} cameras"

  return True, None

def validate_zip_file(value, is_map_glb=False):
  """! Validate the polycam zip file uploaded via Scene update.

  @param  value   Django File Field.
  @return value   Django File Field after validation or Validation error.
  """
  ext = os.path.splitext(value.name)[1].lower()
  if ext == ".zip":
    filenames = ZipFile(value, "r").namelist()
    error = "Zip file contains no polycam dataset"
    datasets, error = poly_datasets(filenames, is_map_glb)
    if not datasets:
      raise ValidationError(error)
    if len(datasets) > 1:
      raise ValidationError(f"Zip file contains multiple polycam datasets")
  return value

def validate_uuid(value):
  try:
    check_uuid = uuid.UUID(value)
    return True
  except ValueError:
    return False

def _parse_map_corner(index, corner):
  """Validate one [latitude, longitude, altitude] corner; index is the 1-based label.

  Returns (latitude, longitude) as floats.
  """
  if not isinstance(corner, list) or len(corner) != 3:
    raise ValidationError(f"Corner {index} must be an array of [latitude, longitude, altitude].")
  try:
    lat, lon, _alt = float(corner[0]), float(corner[1]), float(corner[2])
  except (ValueError, TypeError):
    raise ValidationError(f"Corner {index} coordinates must be numeric values.")
  if not (-90 <= lat <= 90):
    raise ValidationError(f"Corner {index} latitude ({lat}) must be between -90 and 90 degrees.")
  if not (-180 <= lon <= 180):
    raise ValidationError(f"Corner {index} longitude ({lon}) must be between -180 and 180 degrees.")
  return lat, lon

# Minimum absolute shoelace area (square degrees) for the map corner quadrilateral.
# Coordinates near 180 degrees carry about 1e-14 deg of float error, so collinear input
# produces cross-product noise around 1e-15; this threshold sits well above that noise.
MIN_CORNER_AREA_DEG2 = 1e-13

def validate_map_corners_lla(value):
  """
  Validates that map_corners_lla is an array containing exactly 4 corner coordinates.
  Each corner should be [latitude, longitude, altitude] where:
  - latitude: -90 to 90 degrees
  - longitude: -180 to 180 degrees
  - altitude: any numeric value (meters)
  The corners must also enclose a non-zero area.
  """
  if value is None:
    return  # Allow None values since field is nullable
  if not isinstance(value, list):
    raise ValidationError("map_corners_lla must be a JSON array of coordinates.")
  if len(value) != 4:
    raise ValidationError("map_corners_lla must contain exactly 4 corner coordinates.")

  points = [_parse_map_corner(i + 1, corner) for i, corner in enumerate(value)]
  # Shift to the first corner before the shoelace sum to limit float error
  corners = np.array(points)
  corners -= corners[0]
  if abs(signedArea(corners[:, 0], corners[:, 1])) < MIN_CORNER_AREA_DEG2:
    raise ValidationError("map_corners_lla must enclose a non-zero area.")

  return value

def validate_camerachain(camerachain, modelconfig_filename=None):
  """Reject camerachain values that reference models missing from model-config.

  Shared by CamCalibrateForm and CamSerializer so form and REST paths agree.
  """
  from manager.ppl_generator import (
    PipelineGenerationValueError,
    PipelineGenerationNotImplementedError,
    load_model_config,
  )
  from manager.ppl_generator.model_chain import parse_model_chain

  camerachain = (camerachain or '').strip()
  if not camerachain:
    return camerachain

  # Compose deployments do not mount the models volume into the manager; there is
  # nothing to validate against then, so only an existing configs folder enforces it.
  configs_folder = os.environ.get('MODEL_CONFIGS_FOLDER', '/models/model_configs')
  if not os.path.isdir(configs_folder):
    return camerachain

  model_config_filename = modelconfig_filename or 'model_config.json'
  try:
    model_config = load_model_config(model_config_filename)
    parse_model_chain(camerachain, settings.MODEL_ROOT, model_config)
  except (PipelineGenerationValueError, PipelineGenerationNotImplementedError) as e:
    raise ValidationError(str(e)) from e
  except Exception as e:
    # Malformed (but JSON-valid) model configs can raise unexpected errors;
    # convert to a safe validation message instead of a 500 and log details.
    log.error(f"Unexpected error validating camerachain: {e}")
    raise ValidationError(
      "Unable to validate camera chain against model config.") from e

  return camerachain
