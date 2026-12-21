# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for batch geospatial child attach and placed child creation."""

import io
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from manager.models import ChildScene, Scene
from scene_common.options import TRANSFORM_SOURCE_GEOSPATIAL, TRANSFORM_SOURCE_MANUAL
from tests.utils.geo_footprint import localFootprintCornersLLA

CENTER_LAT = 37.3869
CENTER_LNG = -121.9641
WIDTH_M = 9.0
HEIGHT_M = 6.0
SCALE = 10.0
IMAGE_SIZE = (90, 60)


def _png_bytes(width, height):
  buffer = io.BytesIO()
  Image.new('RGB', (width, height), color=(80, 80, 80)).save(buffer, format='PNG')
  return buffer.getvalue()


def _geo_scene(name, center_lng=CENTER_LNG, georeferenced=True):
  scene = Scene(name=name, scale=SCALE)
  if georeferenced:
    scene.output_lla = True
    scene.map_corners_lla = localFootprintCornersLLA(
        CENTER_LAT, center_lng, 0.0, WIDTH_M, HEIGHT_M, alt=8.0).tolist()
  scene.map.save(
      f'{name}.png',
      SimpleUploadedFile(f'{name}.png', _png_bytes(*IMAGE_SIZE), content_type='image/png'),
      save=False)
  scene.save()
  return scene


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ChildLinkBatchTests(TestCase):
  def setUp(self):
    self.admin = User.objects.create_superuser('batch_admin', 'batch@example.com', 'pw')
    self.viewer = User.objects.create_user('batch_viewer', 'viewer@example.com', 'pw')
    self.admin_client = self._client_for(self.admin)
    self.viewer_client = self._client_for(self.viewer)
    self.parent = _geo_scene('Parent')
    self.child = _geo_scene('Child', center_lng=CENTER_LNG + 0.00005)
    self.url = f'/api/v1/scene/{self.parent.pk}/child-links/'

  def _client_for(self, user):
    token = Token.objects.create(user=user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
    return client

  def test_get_lists_geospatial_children(self):
    self.admin_client.post(self.url, {'children': [{'child': str(self.child.pk)}]},
                           format='json')
    response = self.admin_client.get(self.url)
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data['results'], [{
        'child': str(self.child.pk),
        'name': 'Child',
        'transform_source': TRANSFORM_SOURCE_GEOSPATIAL,
    }])

  def test_attach_creates_geospatial_link_and_is_idempotent(self):
    body = {'children': [{'child': str(self.child.pk)}]}
    first = self.admin_client.post(self.url, body, format='json')
    self.assertEqual(first.status_code, 200)
    self.assertEqual(first.data['results'][0]['status'], 'created')
    link = ChildScene.objects.get(parent=self.parent, child=self.child)
    self.assertEqual(link.transform_source, TRANSFORM_SOURCE_GEOSPATIAL)
    self.assertLess(first.data['results'][0]['residual_m'], 0.05)

    second = self.admin_client.post(self.url, body, format='json')
    self.assertEqual(second.data['results'][0]['status'], 'unchanged')
    self.assertEqual(ChildScene.objects.filter(parent=self.parent).count(), 1)

  def test_batch_with_one_bad_item_writes_nothing(self):
    not_georeferenced = _geo_scene('Plain', georeferenced=False)
    response = self.admin_client.post(self.url, {'children': [
        {'child': str(self.child.pk)},
        {'child': str(not_georeferenced.pk)},
    ]}, format='json')
    self.assertEqual(response.status_code, 400)
    self.assertEqual(len(response.data['errors']), 1)
    self.assertEqual(response.data['errors'][0]['child'], str(not_georeferenced.pk))
    self.assertFalse(ChildScene.objects.filter(parent=self.parent).exists())

  def test_item_errors_for_self_missing_and_manual_links(self):
    manual = _geo_scene('Manual', center_lng=CENTER_LNG + 0.0001)
    ChildScene.objects.create(
        parent=self.parent, child=manual, transform_source=TRANSFORM_SOURCE_MANUAL)
    missing = '11111111-1111-1111-1111-111111111111'
    response = self.admin_client.post(self.url, {'children': [
        {'child': str(self.parent.pk)},
        {'child': missing},
        {'child': str(manual.pk)},
    ]}, format='json')
    self.assertEqual(response.status_code, 400)
    errors = {item['child']: item['error'] for item in response.data['errors']}
    self.assertEqual(errors[str(self.parent.pk)], 'A scene cannot be its own child.')
    self.assertEqual(errors[missing], 'Scene not found.')
    self.assertIn('manual or visual', errors[str(manual.pk)])

  def test_child_linked_to_other_parent_is_rejected(self):
    other = _geo_scene('Other', center_lng=CENTER_LNG + 0.0001)
    ChildScene.objects.create(
        parent=other, child=self.child, transform_source=TRANSFORM_SOURCE_GEOSPATIAL)
    response = self.admin_client.post(self.url, {'children': [
        {'child': str(self.child.pk)}]}, format='json')
    self.assertEqual(response.status_code, 400)
    self.assertIn('Already a child of "Other"', response.data['errors'][0]['error'])

  def test_invalid_payloads_return_400(self):
    for body in ({}, {'children': []}, {'children': [{'child': 'not-a-uuid'}]},
                 {'children': [{'child': str(self.child.pk)}] * 2}):
      response = self.admin_client.post(self.url, body, format='json')
      self.assertEqual(response.status_code, 400, body)

  def test_unknown_parent_returns_404(self):
    url = '/api/v1/scene/22222222-2222-2222-2222-222222222222/child-links/'
    response = self.admin_client.post(url, {'children': [{'child': str(self.child.pk)}]},
                                      format='json')
    self.assertEqual(response.status_code, 404)

  def test_viewer_cannot_attach(self):
    response = self.viewer_client.post(
        self.url, {'children': [{'child': str(self.child.pk)}]}, format='json')
    self.assertEqual(response.status_code, 403)
    self.assertFalse(ChildScene.objects.filter(parent=self.parent).exists())

  def test_place_child_crops_parent_rectangle(self):
    url = f'/api/v1/scene/{self.parent.pk}/child-links/placed/'
    response = self.admin_client.post(url, {
        'name': 'Placed', 'x': 10, 'y': 10, 'width': 40, 'height': 30,
    }, format='json')
    self.assertEqual(response.status_code, 201)
    placed = Scene.objects.get(pk=response.data['child'])
    self.assertEqual(placed.name, 'Placed')
    self.assertEqual(Image.open(placed.map.path).size, (40, 30))
    link = ChildScene.objects.get(parent=self.parent, child=placed)
    self.assertEqual(link.transform_source, TRANSFORM_SOURCE_GEOSPATIAL)
    self.assertLess(response.data['residual_m'], 0.05)

  def test_place_child_rejects_bad_rectangles(self):
    url = f'/api/v1/scene/{self.parent.pk}/child-links/placed/'
    bad_bodies = [
        {'name': 'A', 'x': 80, 'y': 10, 'width': 40, 'height': 30},
        {'name': 'B', 'x': 10, 'y': 10, 'width': 0, 'height': 30},
        {'name': 'C', 'x': 'left', 'y': 10, 'width': 40, 'height': 30},
        {'x': 10, 'y': 10, 'width': 40, 'height': 30},
    ]
    for body in bad_bodies:
      response = self.admin_client.post(url, body, format='json')
      self.assertEqual(response.status_code, 400, body)
    self.assertFalse(Scene.objects.filter(name__in=['A', 'B', 'C']).exists())
