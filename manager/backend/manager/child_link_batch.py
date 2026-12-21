# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Batch attach of geospatial child scenes and placed child creation for the React UI."""

import io
import os

import numpy as np
from PIL import Image

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from rest_framework.serializers import ValidationError

from manager.geospatial_child_link import (
    IMAGE_MAP_EXTENSIONS,
    apply_geospatial_pose,
    compute_pose_for_scenes,
    pose_to_child_fields,
)
from manager.glb_state import footprint_to_lla
from manager.models import ChildScene, Scene, sendUpdateCommand
from manager.serializers import SceneSerializer
from manager.validators import validate_map_corners_lla, validate_scene_name
from scene_common.geospatial_hierarchy import scene_is_georeferenced
from scene_common.options import EULER, TRANSFORM_SOURCE_GEOSPATIAL

MAX_BATCH_CHILDREN = 200
POSE_KEYS = [f'transform{i}' for i in range(1, 10)]
POSE_TOLERANCE_M = 1e-6

STATUS_CREATED = 'created'
STATUS_RECOMPUTED = 'recomputed'
STATUS_UNCHANGED = 'unchanged'


def attach_geospatial_children(parent, child_uids):
  """Link georeferenced scenes under parent. All-or-nothing.

  Args:
    parent: Parent Scene instance.
    child_uids: List of child scene UUIDs, already validated and unique.

  Returns:
    Tuple (results, errors). When errors is non-empty nothing was written.
  """
  try:
    with transaction.atomic():
      return _attach_locked(parent, child_uids)
  except IntegrityError as exc:
    raise ValidationError(
        {'children': ['A child link changed while attaching; retry the request.']}) from exc


def _attach_locked(parent, child_uids):
  Scene.objects.select_for_update().get(pk=parent.pk)
  scenes = Scene.objects.in_bulk(child_uids)
  links = {
      link.child_id: link
      for link in ChildScene.objects.filter(child_id__in=child_uids).select_related('parent')
  }
  plans, errors = [], []
  for uid in child_uids:
    plan, error = _plan_attachment(parent, scenes.get(uid), links.get(uid))
    if error:
      errors.append({'child': str(uid), 'error': error})
    else:
      plans.append(plan)
  if errors:
    return [], errors

  results = [_apply_attachment(parent, plan) for plan in plans]
  if any(result['status'] != STATUS_UNCHANGED for result in results):
    transaction.on_commit(sendUpdateCommand)
  return results, []


def _plan_attachment(parent, child, link):
  """Return (plan, None) when the child can be linked, else (None, message)."""
  if child is None:
    return None, 'Scene not found.'
  if child.pk == parent.pk:
    return None, 'A scene cannot be its own child.'
  if link is not None and link.parent_id != parent.pk:
    return None, f'Already a child of "{link.parent.name}".'
  if link is not None and link.transform_source != TRANSFORM_SOURCE_GEOSPATIAL:
    return None, 'Existing link uses a manual or visual transform.'
  try:
    SceneSerializer.check_circular_dependency(parent, child)
    pose = compute_pose_for_scenes(parent, child)
  except ValidationError as exc:
    return None, '; '.join(_detail_messages(exc.detail))
  return {'child': child, 'link': link, 'pose': pose}, None


def _apply_attachment(parent, plan):
  child, link, pose = plan['child'], plan['link'], plan['pose']
  fields = pose_to_child_fields(pose)
  if link is None:
    status = STATUS_CREATED
    ChildScene.objects.create(parent=parent, child=child, **fields)
  elif _pose_matches(link, fields):
    status = STATUS_UNCHANGED
  else:
    status = STATUS_RECOMPUTED
    apply_geospatial_pose(link, pose)
  return {
      'child': str(child.pk),
      'name': child.name,
      'status': status,
      'residual_m': float(pose['residual_m']),
  }


def _pose_matches(link, fields):
  current = [getattr(link, key) or 0.0 for key in POSE_KEYS]
  wanted = [fields[key] for key in POSE_KEYS]
  return link.transform_type == EULER and bool(
      np.allclose(current, wanted, atol=POSE_TOLERANCE_M, rtol=0))


def _detail_messages(detail):
  if isinstance(detail, dict):
    return [msg for value in detail.values() for msg in _detail_messages(value)]
  if isinstance(detail, list):
    return [msg for value in detail for msg in _detail_messages(value)]
  return [str(detail)]


def create_placed_child(parent, name, rectangle):
  """Crop a pixel rectangle of the parent image into a new geospatial child scene.

  The rectangle is in parent image pixels with the origin at the top-left.

  Args:
    rectangle: Dict with numeric x, y, width, height.

  Returns:
    Tuple (child Scene, residual_m float).

  Raises:
    ValidationError: Parent or rectangle is invalid, or the name is taken.
  """
  image_size = _placeable_parent_size(parent)
  box = _pixel_box(
      rectangle['x'], rectangle['y'], rectangle['width'], rectangle['height'], image_size)
  corners = _footprint_corners(parent, box, image_size)
  _validate_placed_fields(name, corners)
  if Scene.objects.filter(name=name).exists():
    raise ValidationError({'name': ['A scene with this name already exists.']})

  with transaction.atomic():
    child = _create_child_scene(parent, name, corners, _crop_png(parent, box))
    pose = compute_pose_for_scenes(parent, child)
    ChildScene.objects.create(parent=parent, child=child, **pose_to_child_fields(pose))
  return child, float(pose['residual_m'])


def _placeable_parent_size(parent):
  if not scene_is_georeferenced(parent.output_lla, parent.map_corners_lla):
    raise ValidationError(
        {'parent': ['Parent scene must have output_lla and map_corners_lla for placement.']})
  if parent.scale is None or parent.scale <= 0:
    raise ValidationError({'parent': ['Parent scene needs a positive scale to place a child.']})
  if os.path.splitext(parent.map.name or '')[1].lower() not in IMAGE_MAP_EXTENSIONS:
    raise ValidationError({'parent': ['Parent scene needs an image map to place a child.']})
  with Image.open(parent.map.path) as image:
    return image.size


def _pixel_box(x, y, width, height, image_size):
  """Integer crop box (left, top, right, bottom) inside the parent image."""
  image_width, image_height = image_size
  left, top = round(x), round(y)
  right, bottom = round(x + width), round(y + height)
  if left < 0 or top < 0 or right > image_width or bottom > image_height:
    raise ValidationError({'rectangle': ['Rectangle must lie inside the parent map.']})
  if right <= left or bottom <= top:
    raise ValidationError({'rectangle': ['Rectangle must have a positive width and height.']})
  return left, top, right, bottom


def _footprint_corners(parent, box, image_size):
  """LLA corners (SW, SE, NE, NW) of the cropped box on the parent map."""
  left, top, right, bottom = box
  image_width, image_height = image_size
  scale = parent.scale
  footprint = np.array([
      [left / scale, (image_height - bottom) / scale, 0.0],
      [right / scale, (image_height - bottom) / scale, 0.0],
      [right / scale, (image_height - top) / scale, 0.0],
      [left / scale, (image_height - top) / scale, 0.0],
  ])
  frame_size = (image_width / scale, image_height / scale)
  return footprint_to_lla(parent.map_corners_lla, footprint, frame_size)


def _validate_placed_fields(name, corners):
  try:
    validate_scene_name(name)
    validate_map_corners_lla(corners)
  except DjangoValidationError as exc:
    raise ValidationError({'child': exc.messages}) from exc


def _crop_png(parent, box):
  with Image.open(parent.map.path) as image:
    buffer = io.BytesIO()
    image.crop(box).save(buffer, format='PNG')
  return buffer.getvalue()


def _create_child_scene(parent, name, corners, png):
  lat_lng = np.array(corners)[:, :2].mean(axis=0)
  child = Scene(
      name=name,
      output_lla=True,
      map_corners_lla=corners,
      scale=parent.scale,
      geospatial_provider=parent.geospatial_provider,
      map_zoom=parent.map_zoom,
      map_bearing=parent.map_bearing,
      map_center_lat=float(lat_lng[0]),
      map_center_lng=float(lat_lng[1]),
  )
  child.map.save('placed-child.png', ContentFile(png), save=False)
  child.save()
  return child
