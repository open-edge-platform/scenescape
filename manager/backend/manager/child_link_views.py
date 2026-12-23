# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""REST views for batch geospatial child attach and child creation from a parent area."""

import math
import uuid

from rest_framework import authentication, status
from rest_framework.response import Response
from rest_framework.serializers import ValidationError
from rest_framework.views import APIView

from manager.api import IsAdminOrReadOnly
from manager.child_link_batch import (
    MAX_BATCH_CHILDREN,
    attach_geospatial_children,
    create_child_from_area,
)
from manager.models import ChildScene, Scene
from scene_common.options import TRANSFORM_SOURCE_GEOSPATIAL

AUTHENTICATION_CLASSES = [authentication.TokenAuthentication, authentication.SessionAuthentication]


def _scene_or_404(scene_uid):
  scene = Scene.objects.filter(pk=scene_uid).first()
  if scene is None:
    return None, Response({'detail': 'Scene not found.'}, status=status.HTTP_404_NOT_FOUND)
  return scene, None


def _parse_child_uids(data):
  children = data.get('children') if isinstance(data, dict) else None
  if not isinstance(children, list) or not children:
    raise ValidationError({'children': ['Provide a non-empty list of children.']})
  if len(children) > MAX_BATCH_CHILDREN:
    raise ValidationError(
        {'children': [f'At most {MAX_BATCH_CHILDREN} children per request.']})
  uids = []
  for item in children:
    raw = item.get('child') if isinstance(item, dict) else None
    try:
      uids.append(uuid.UUID(str(raw)))
    except (ValueError, TypeError, AttributeError) as exc:
      raise ValidationError({'children': ['Each child must be a scene UUID.']}) from exc
  if len(set(uids)) != len(uids):
    raise ValidationError({'children': ['Duplicate child in request.']})
  return uids


def _parse_point(value, key):
  if not isinstance(value, list) or len(value) != 2:
    raise ValidationError({key: ['Must be a [x, y] pair of numbers.']})
  point = []
  for number in value:
    is_number = isinstance(number, (int, float)) and not isinstance(number, bool)
    if not is_number or not math.isfinite(number):
      raise ValidationError({key: ['Must be a [x, y] pair of finite numbers.']})
    point.append(float(number))
  return tuple(point)


def _parse_area(data):
  """Parse {name, min: [x, y], max: [x, y], move_elements?} with the area in parent scene meters."""
  if not isinstance(data, dict):
    raise ValidationError({'non_field_errors': ['Expected a JSON object.']})
  name = data.get('name')
  if not isinstance(name, str) or not name.strip():
    raise ValidationError({'name': ['This field is required.']})
  move_elements = data.get('move_elements', True)
  if not isinstance(move_elements, bool):
    raise ValidationError({'move_elements': ['Must be true or false.']})
  return (name.strip(), _parse_point(data.get('min'), 'min'), _parse_point(data.get('max'), 'max'),
          move_elements)


class ChildLinks(APIView):
  """GET the geospatial children of a scene; POST attaches a batch of georeferenced scenes."""
  authentication_classes = AUTHENTICATION_CLASSES
  permission_classes = [IsAdminOrReadOnly]

  def get(self, _request, scene_uid):
    parent, missing = _scene_or_404(scene_uid)
    if missing:
      return missing
    links = ChildScene.objects.filter(
        parent=parent, child__isnull=False).select_related('child')
    return Response({'results': [
        {
            'child': str(link.child.pk),
            'name': link.child.name,
            'transform_source': link.transform_source,
        }
        for link in links
    ]})

  def post(self, request, scene_uid):
    parent, missing = _scene_or_404(scene_uid)
    if missing:
      return missing
    child_uids = _parse_child_uids(request.data)
    results, errors = attach_geospatial_children(parent, child_uids)
    if errors:
      return Response({'errors': errors}, status=status.HTTP_400_BAD_REQUEST)
    return Response({'results': results}, status=status.HTTP_200_OK)


class AreaChild(APIView):
  """POST creates a child scene from an area in parent meters; moves its elements unless opted out."""
  authentication_classes = AUTHENTICATION_CLASSES
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request, scene_uid):
    parent, missing = _scene_or_404(scene_uid)
    if missing:
      return missing
    name, area_min, area_max, move_elements = _parse_area(request.data)
    child, summary = create_child_from_area(parent, name, area_min, area_max, move_elements)
    return Response({
        'child': str(child.pk),
        'name': child.name,
        'transform_source': TRANSFORM_SOURCE_GEOSPATIAL,
        'residual_m': summary['residual_m'],
        'moved': summary['moved'],
    }, status=status.HTTP_201_CREATED)
