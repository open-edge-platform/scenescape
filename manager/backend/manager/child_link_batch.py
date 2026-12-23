# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Batch attach of geospatial child scenes and placed child creation for the React UI."""

import io
import math
import os

import numpy as np
from PIL import Image

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from rest_framework.serializers import ValidationError

from manager.camera_frame import camera_position_xy, shifted_pose
from manager.geospatial_child_link import (
    IMAGE_MAP_EXTENSIONS,
    apply_geospatial_pose,
    compute_pose_for_scenes,
    pose_to_child_fields,
)
from manager.glb_state import footprint_to_lla
from manager.models import (
    Cam,
    ChildScene,
    Region,
    RegionPoint,
    Scene,
    SingletonAreaPoint,
    SingletonSensor,
    Tripwire,
    TripwirePoint,
    sendUpdateCommand,
)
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

AREA_EPSILON_M = 1e-9
MOVED_KINDS = ('regions', 'tripwires', 'sensors', 'cameras')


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


def create_child_from_area(parent, name, area_min, area_max, move_elements=True):
  """Create a geospatial child scene from an area of the parent.

  The area is in parent scene meters (SW origin, Y up). The child crops the parent map
  inside the area. With move_elements, the parent's elements in the area move to the child:
  regions, tripwires and singleton sensors whose points all lie inside the area, and cameras
  whose position lies inside it. Elements that only partly overlap the area stay with the
  parent. Moved coordinates and camera poses are rebased to the child origin.

  Args:
    name: Name of the new child scene.
    area_min: (x, y) south-west corner of the area in parent meters.
    area_max: (x, y) north-east corner of the area in parent meters.
    move_elements: When False the child is only a placed crop and nothing moves.

  Returns:
    Tuple (child Scene, summary dict with residual_m and moved counts).

  Raises:
    ValidationError: Parent, area or name is invalid.
  """
  image_size = _placeable_parent_size(parent)
  box = _area_box(area_min, area_max, parent.scale, image_size)
  corners = _footprint_corners(parent, box, image_size)
  _validate_placed_fields(name, corners)
  if Scene.objects.filter(name=name).exists():
    raise ValidationError({'name': ['A scene with this name already exists.']})

  origin = _box_origin_m(box, parent.scale, image_size)
  extent = _box_extent_m(box, parent.scale)
  with transaction.atomic():
    child = _create_child_scene(parent, name, corners, _crop_png(parent, box))
    pose = compute_pose_for_scenes(parent, child)
    ChildScene.objects.create(parent=parent, child=child, **pose_to_child_fields(pose))
    moved = (_transfer_elements(parent, child, origin, extent) if move_elements
             else dict.fromkeys(MOVED_KINDS, 0))
    transaction.on_commit(sendUpdateCommand)
  return child, {'residual_m': float(pose['residual_m']), 'moved': moved}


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


def _area_box(area_min, area_max, scale, image_size):
  """Integer pixel crop box (left, top, right, bottom) for a meter area of the parent.

  Scene meters map to pixels as px_x = m_x * scale and px_y = H - m_y * scale.
  """
  if not all(math.isfinite(value) for value in (*area_min, *area_max)):
    raise ValidationError({'area': ['Area coordinates must be finite numbers.']})
  if area_max[0] <= area_min[0] or area_max[1] <= area_min[1]:
    raise ValidationError({'area': ['Area max must be greater than min on both axes.']})
  _, image_height = image_size
  left = round(area_min[0] * scale)
  right = round(area_max[0] * scale)
  top = round(image_height - area_max[1] * scale)
  bottom = round(image_height - area_min[1] * scale)
  return _checked_box(left, top, right, bottom, image_size)


def _checked_box(left, top, right, bottom, image_size):
  image_width, image_height = image_size
  if left < 0 or top < 0 or right > image_width or bottom > image_height:
    raise ValidationError({'area': ['Area must lie inside the parent map.']})
  if right <= left or bottom <= top:
    raise ValidationError({'area': ['Area must be at least one pixel wide and high.']})
  return left, top, right, bottom


def _box_origin_m(box, scale, image_size):
  """Parent-meter position of the child's SW corner, matching _footprint_corners."""
  left, _, _, bottom = box
  _, image_height = image_size
  return left / scale, (image_height - bottom) / scale


def _box_extent_m(box, scale):
  left, top, right, bottom = box
  return (right - left) / scale, (bottom - top) / scale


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


def _transfer_elements(parent, child, origin, extent):
  """Move parent regions, tripwires, singleton sensors and cameras in the area to child.

  Moved points and camera poses are rebased so that the child origin becomes (0, 0).
  """
  return {
      'regions': _move_polygons(Region, RegionPoint, 'region', parent, child, origin, extent),
      'tripwires': _move_polygons(Tripwire, TripwirePoint, 'tripwire', parent, child, origin, extent),
      'sensors': _move_sensors(parent, child, origin, extent),
      'cameras': _move_cameras(parent, child, origin, extent),
  }


def _move_polygons(model, point_model, point_fk, parent, child, origin, extent):
  moved = 0
  for owner in model.objects.filter(scene=parent):
    points = list(point_model.objects.filter(**{point_fk: owner}))
    if _inside_area([(p.x, p.y) for p in points], origin, extent):
      _rebase_points(point_model, points, origin)
      model.objects.filter(pk=owner.pk).update(scene=child)
      moved += 1
  return moved


def _move_sensors(parent, child, origin, extent):
  moved = 0
  for sensor in SingletonSensor.objects.filter(scene=parent):
    points = list(SingletonAreaPoint.objects.filter(singleton=sensor))
    anchor = [(sensor.map_x, sensor.map_y)]
    if _inside_area(anchor + [(p.x, p.y) for p in points], origin, extent):
      _rebase_points(SingletonAreaPoint, points, origin)
      SingletonSensor.objects.filter(pk=sensor.pk).update(
          scene=child,
          map_x=sensor.map_x - origin[0],
          map_y=sensor.map_y - origin[1],
      )
      moved += 1
  return moved


def _move_cameras(parent, child, origin, extent):
  moved = 0
  for cam in Cam.objects.filter(scene=parent):
    position = camera_position_xy(cam, parent.scale)
    if position is None or not _inside_area([position], origin, extent):
      continue
    cam.transforms = shifted_pose(cam, origin)
    cam.scene = child
    cam._pose_supplied = True
    cam.save()
    moved += 1
  return moved


def _inside_area(coords, origin, extent):
  """True when every coordinate lies in the area. Empty or unset coordinates never match."""
  if not coords or any(x is None or y is None for x, y in coords):
    return False
  x0, y0 = origin
  width, height = extent
  return all(
      x0 - AREA_EPSILON_M <= x <= x0 + width + AREA_EPSILON_M
      and y0 - AREA_EPSILON_M <= y <= y0 + height + AREA_EPSILON_M
      for x, y in coords)


def _rebase_points(model, points, origin):
  for point in points:
    model.objects.filter(pk=point.pk).update(x=point.x - origin[0], y=point.y - origin[1])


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
