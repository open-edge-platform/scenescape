# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Stage an uploaded GLB and render the top-down previews used for geospatial alignment."""

import os
import shutil
import time
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
import numpy as np
from PIL import Image

from scene_common import log
from scene_common.glb_top_view import generateOrthoView

from .models import Scene, glb_preview_name
from .validators import validate_glb

STAGING_SUBDIR = 'glb_staging'
STAGING_TTL_SECONDS = 24 * 3600
MAX_LAYER_NAME_LENGTH = 100
MAX_GLB_BYTES = settings.GLB_UPLOAD_MAX_BYTES
# Uploaded GLBs are Y-up (glTF); the same X rotation as every other GLB map brings them into the Z-up scene frame
ALIGN_ROTATION_X = Scene.DEFAULT_MESH_ROTATION


def staging_dir():
  return os.path.join(settings.MEDIA_ROOT, STAGING_SUBDIR)


class GlbAlignmentError(Exception):
  """Failure with an HTTP status and a client-safe message."""

  def __init__(self, status, message):
    super().__init__(message)
    self.status = status
    self.message = message


def purge_stale_files():
  """Delete staged files older than STAGING_TTL_SECONDS.

  Best effort: runs when a GLB is staged or committed, not on a timer.
  """
  if not os.path.isdir(staging_dir()):
    return
  cutoff = time.time() - STAGING_TTL_SECONDS
  for entry in os.scandir(staging_dir()):
    try:
      if entry.is_file() and entry.stat().st_mtime < cutoff:
        os.remove(entry.path)
    except FileNotFoundError:
      # Another request removed the file between scandir and stat/remove
      pass


def remove_staged_files(token):
  """Delete the staged GLB, preview PNG and name of a token, if present."""
  for ext in ('glb', 'png', 'name'):
    try:
      os.remove(os.path.join(staging_dir(), f'{token}.{ext}'))
    except FileNotFoundError:
      pass


def clean_layer_name(text):
  """Text without control characters or edge whitespace, capped at MAX_LAYER_NAME_LENGTH."""
  cleaned = ''.join(c for c in text if c.isprintable()).strip()
  return cleaned[:MAX_LAYER_NAME_LENGTH]


def layer_name_from_upload(filename):
  """Layer name from an uploaded file name: its stem, cleaned."""
  return clean_layer_name(os.path.splitext(os.path.basename(filename or ''))[0])


def staged_glb_name(token):
  """Layer name recorded when the token was staged; empty when there is none."""
  try:
    with open(os.path.join(staging_dir(), f'{token}.name'), encoding='utf-8') as f:
      return f.read(MAX_LAYER_NAME_LENGTH)
  except (FileNotFoundError, UnicodeDecodeError):
    return ''


def stage_glb(upload):
  """Validate an uploaded GLB and store it under a server-generated token.

  @return  token (UUID string)
  """
  purge_stale_files()
  if upload.size > MAX_GLB_BYTES:
    raise GlbAlignmentError(413, f'GLB file is too large (limit {MAX_GLB_BYTES / (1024 * 1024):g} MB)')
  try:
    validate_glb(upload)
  except ValidationError as e:
    log.error(f'Rejected GLB upload: {e}')
    raise GlbAlignmentError(400, e.messages[0])
  token = str(uuid.uuid4())
  os.makedirs(staging_dir(), exist_ok=True)
  try:
    with open(os.path.join(staging_dir(), f'{token}.glb'), 'wb') as f:
      for chunk in upload.chunks():
        f.write(chunk)
    with open(os.path.join(staging_dir(), f'{token}.name'), 'w', encoding='utf-8') as f:
      f.write(layer_name_from_upload(upload.name))
  except OSError:
    # The token is never returned, so nothing else would clean up the partial file
    remove_staged_files(token)
    raise
  return token


def staged_glb_path(token):
  """Get the file path for a staged GLB, validating the token format.

  Token must be a valid UUID string; build path only from canonical form.
  Raises GlbAlignmentError(400, 'Invalid token') if token is malformed.
  Raises GlbAlignmentError(404, 'Staged GLB not found or expired') if file does not exist.
  """
  if not isinstance(token, str):
    raise GlbAlignmentError(400, 'Invalid token')
  try:
    canonical = str(uuid.UUID(token))
  except (ValueError, AttributeError):
    raise GlbAlignmentError(400, 'Invalid token')
  path = os.path.join(staging_dir(), f'{canonical}.glb')
  try:
    expired = time.time() - os.path.getmtime(path) > STAGING_TTL_SECONDS
  except OSError:
    expired = True
  if expired:
    raise GlbAlignmentError(404, 'Staged GLB not found or expired')
  return path


def _render_top_view(scene, glb_path, png_path):
  """Render glb_path top-down with the scene's pose, save it as a PNG; returns pixels per metre."""
  img_data, px_per_m, _ = generateOrthoView(scene, glb_path)
  Image.fromarray(np.uint8(img_data)).save(png_path, format='PNG')
  return float(px_per_m)


def build_preview(token):
  """Render the staged GLB top-down (default alignment) and save it as <token>.png.

  @return  (footprint_m, px_per_m) with footprint_m = {"width": W, "height": H} in metres
  """
  scene = Scene(map=f'{STAGING_SUBDIR}/{token}.glb')
  width, height, _ = scene.autoAlignSceneMap(rotation_x=ALIGN_ROTATION_X)
  px_per_m = _render_top_view(scene, scene.map.path, os.path.join(staging_dir(), f'{token}.png'))
  return {'width': float(width), 'height': float(height)}, px_per_m


def adopt_staged_preview(layer, token):
  """Cache the staged top view as the layer's preview: the image depends only on the GLB file."""
  staged_png = os.path.join(staging_dir(), f'{token}.png')
  if os.path.isfile(staged_png):
    shutil.copyfile(staged_png, glb_preview_name(layer.file.path))


def ensure_glb_preview(layer):
  """Render the preview of a stored layer's GLB if it is not cached yet.

  The preview depends only on the GLB file, so the staged top view is normally adopted on
  commit and this only repairs a missing one. Call it outside the write transaction, never
  from the GET read path. A failed render is logged and retried on the next call.
  """
  if not layer.file:
    return
  preview_path = glb_preview_name(layer.file.path)
  if os.path.exists(preview_path):
    return
  try:
    # Alignment rotation only; generateOrthoView does not use translation
    temp_scene = Scene(map=layer.file.path)
    temp_scene.rotation_x = ALIGN_ROTATION_X
    temp_scene.rotation_y = 0.0
    temp_scene.rotation_z = 0.0
    _render_top_view(temp_scene, layer.file.path, preview_path)
  except Exception as e:
    log.warning(f'Failed to generate GLB preview: {e}')
