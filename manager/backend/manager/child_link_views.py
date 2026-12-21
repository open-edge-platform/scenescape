# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""REST views for batch geospatial child attach and placed child creation."""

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
    create_placed_child,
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


def _parse_rectangle(data):
  if not isinstance(data, dict):
    raise ValidationError({'non_field_errors': ['Expected a JSON object.']})
  name = data.get('name')
  if not isinstance(name, str) or not name.strip():
    raise ValidationError({'name': ['This field is required.']})
  numbers = {}
  for key in ('x', 'y', 'width', 'height'):
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
      raise ValidationError({key: ['Must be a finite number.']})
    numbers[key] = float(value)
  return name.strip(), numbers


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


class PlacedChild(APIView):
  """POST crops a rectangle of the parent image into a new geospatial child scene."""
  authentication_classes = AUTHENTICATION_CLASSES
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request, scene_uid):
    parent, missing = _scene_or_404(scene_uid)
    if missing:
      return missing
    name, rect = _parse_rectangle(request.data)
    child, residual_m = create_placed_child(parent, name, rect)
    return Response({
        'child': str(child.pk),
        'name': child.name,
        'transform_source': TRANSFORM_SOURCE_GEOSPATIAL,
        'residual_m': residual_m,
    }, status=status.HTTP_201_CREATED)
