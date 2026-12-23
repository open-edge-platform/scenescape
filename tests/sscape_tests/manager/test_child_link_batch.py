# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Tests for batch geospatial child attach and child creation from a parent area."""

import io
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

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
)
from scene_common.options import (
    EULER,
    POINT_CORRESPONDENCE,
    TRANSFORM_SOURCE_GEOSPATIAL,
    TRANSFORM_SOURCE_MANUAL,
)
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

  def _add_elements_to_parent(self):
    """Inside the (1, 1)-(5, 4) m area: region, tripwire, sensor. Partly outside: region, sensor."""
    inside_region = Region.objects.create(name='inside', scene=self.parent)
    for seq, (x, y) in enumerate([(2, 2), (3, 2), (3, 3), (2, 3)]):
      RegionPoint.objects.create(region=inside_region, sequence=seq, x=x, y=y)
    partial_region = Region.objects.create(name='partial', scene=self.parent)
    for seq, (x, y) in enumerate([(4, 2), (6, 2), (6, 3)]):
      RegionPoint.objects.create(region=partial_region, sequence=seq, x=x, y=y)
    tripwire = Tripwire.objects.create(name='wire', scene=self.parent)
    for seq, (x, y) in enumerate([(1.5, 1.5), (4.5, 1.5)]):
      TripwirePoint.objects.create(tripwire=tripwire, sequence=seq, x=x, y=y)
    inside_sensor = SingletonSensor.objects.create(
        sensor_id='in-1', name='in-sensor', type='generic', scene=self.parent,
        map_x=2.0, map_y=2.0, area='scene')
    SingletonAreaPoint.objects.create(singleton=inside_sensor, sequence=0, x=2.0, y=2.0)
    outside_sensor = SingletonSensor.objects.create(
        sensor_id='out-1', name='out-sensor', type='generic', scene=self.parent,
        map_x=8.0, map_y=5.0, area='scene')
    return inside_region, partial_region, tripwire, inside_sensor, outside_sensor

  def _post_area(self, name, area_min, area_max, **extra):
    url = f'/api/v1/scene/{self.parent.pk}/child-links/from-area/'
    return self.admin_client.post(
        url, {'name': name, 'min': area_min, 'max': area_max, **extra}, format='json')

  def _add_camera(self, sensor_id, transform_type, transforms):
    return Cam.objects.create(
        sensor_id=sensor_id, name=sensor_id, type='camera', scene=self.parent,
        transform_type=transform_type, transforms=transforms, width=640, height=480)

  def _euler_camera(self, sensor_id, x, y):
    return self._add_camera(sensor_id, EULER, [x, y, 3.0, 180.0, 0.0, 0.0, 1.0, 1.0, 1.0])

  def test_area_child_is_sized_to_area_in_meters(self):
    response = self._post_area('Placed', [1, 1], [5, 4])
    self.assertEqual(response.status_code, 201)
    placed = Scene.objects.get(pk=response.data['child'])
    self.assertEqual(placed.name, 'Placed')
    self.assertEqual(Image.open(placed.map.path).size, (40, 30))
    link = ChildScene.objects.get(parent=self.parent, child=placed)
    self.assertEqual(link.transform_source, TRANSFORM_SOURCE_GEOSPATIAL)
    self.assertLess(response.data['residual_m'], 0.05)

  def test_area_child_moves_contained_elements_and_rebases_points(self):
    inside_region, _, tripwire, inside_sensor, _ = self._add_elements_to_parent()
    response = self._post_area('Placed', [1, 1], [5, 4])
    self.assertEqual(response.status_code, 201)
    self.assertEqual(response.data['moved'],
                     {'regions': 1, 'tripwires': 1, 'sensors': 1, 'cameras': 0})
    placed = Scene.objects.get(pk=response.data['child'])

    inside_region.refresh_from_db()
    self.assertEqual(inside_region.scene_id, placed.pk)
    region_points = sorted(RegionPoint.objects.filter(region=inside_region)
                           .values_list('x', 'y'))
    self.assertEqual(region_points, [(1.0, 1.0), (1.0, 2.0), (2.0, 1.0), (2.0, 2.0)])

    tripwire.refresh_from_db()
    self.assertEqual(tripwire.scene_id, placed.pk)
    wire_points = sorted(TripwirePoint.objects.filter(tripwire=tripwire)
                         .values_list('x', 'y'))
    self.assertEqual(wire_points, [(0.5, 0.5), (3.5, 0.5)])

    inside_sensor.refresh_from_db()
    self.assertEqual(inside_sensor.scene_id, placed.pk)
    self.assertEqual((inside_sensor.map_x, inside_sensor.map_y), (1.0, 1.0))
    self.assertEqual(list(SingletonAreaPoint.objects.filter(singleton=inside_sensor)
                          .values_list('x', 'y')), [(1.0, 1.0)])

  def test_area_child_leaves_partial_and_outside_elements_with_parent(self):
    _, partial_region, _, _, outside_sensor = self._add_elements_to_parent()
    response = self._post_area('Placed', [1, 1], [5, 4])
    self.assertEqual(response.status_code, 201)
    partial_region.refresh_from_db()
    self.assertEqual(partial_region.scene_id, self.parent.pk)
    outside_sensor.refresh_from_db()
    self.assertEqual(outside_sensor.scene_id, self.parent.pk)
    self.assertEqual((outside_sensor.map_x, outside_sensor.map_y), (8.0, 5.0))

  def test_area_child_rejects_invalid_areas_and_writes_nothing(self):
    before = Scene.objects.count()
    bad_requests = [
        ('Inverted', [5, 4], [1, 1]),
        ('Zero', [2, 2], [2, 4]),
        ('OffMap', [1, 1], [9.5, 4]),
        ('Negative', [-1, 1], [3, 4]),
        ('NotNumber', ['a', 1], [3, 4]),
    ]
    for name, area_min, area_max in bad_requests:
      response = self._post_area(name, area_min, area_max)
      self.assertEqual(response.status_code, 400, name)
    self.assertEqual(Scene.objects.count(), before)

  def test_area_child_moves_cameras_inside_area_and_rebases_euler_pose(self):
    inside = self._euler_camera('cam-in', 2.0, 2.5)
    outside = self._euler_camera('cam-out', 7.0, 5.0)
    response = self._post_area('Placed', [1, 1], [5, 4])
    self.assertEqual(response.status_code, 201)
    self.assertEqual(response.data['moved']['cameras'], 1)
    inside.refresh_from_db()
    outside.refresh_from_db()
    self.assertEqual(str(inside.scene_id), response.data['child'])
    self.assertEqual(inside.transforms[:3], [1.0, 1.5, 3.0])
    self.assertEqual(inside.transforms[3:], [180.0, 0.0, 0.0, 1.0, 1.0, 1.0])
    self.assertEqual(outside.scene_id, self.parent.pk)
    self.assertEqual(outside.transforms[:3], [7.0, 5.0, 3.0])

  def test_camera_without_pose_stays_with_parent(self):
    cam = self._add_camera('cam-bare', EULER, [])
    response = self._post_area('Placed', [1, 1], [5, 4])
    self.assertEqual(response.status_code, 201)
    cam.refresh_from_db()
    self.assertEqual(cam.scene_id, self.parent.pk)
    self.assertEqual(response.data['moved']['cameras'], 0)

  def test_area_child_rebases_point_correspondence_camera(self):
    ground = [(2.0, 1.5), (4.0, 1.5), (4.0, 2.5), (2.0, 2.5), (3.0, 1.2), (3.0, 2.8)]
    pixels = [value for x, y in ground
              for value in (570.0 * (x - 3.0) / 3.0 + 320.0, 570.0 * -(y - 2.0) / 3.0 + 240.0)]
    map_points = [value for x, y in ground for value in (x, y, 0.0)]
    cam = self._add_camera('cam-pc', POINT_CORRESPONDENCE, pixels + map_points)
    response = self._post_area('Placed', [1, 1], [5, 4])
    self.assertEqual(response.status_code, 201)
    self.assertEqual(response.data['moved']['cameras'], 1)
    cam.refresh_from_db()
    self.assertEqual(str(cam.scene_id), response.data['child'])
    self.assertEqual(cam.transforms[:len(pixels)], pixels)
    moved_points = cam.transforms[len(pixels):]
    self.assertEqual(moved_points[0::3], [x - 1.0 for x, _ in ground])
    self.assertEqual(moved_points[1::3], [y - 1.0 for _, y in ground])
    self.assertEqual(moved_points[2::3], [0.0] * len(ground))

  def test_area_child_without_move_elements_only_places_the_crop(self):
    inside_region, _, _, inside_sensor, _ = self._add_elements_to_parent()
    cam = self._euler_camera('cam-in', 2.0, 2.5)
    response = self._post_area('Placed', [1, 1], [5, 4], move_elements=False)
    self.assertEqual(response.status_code, 201)
    self.assertEqual(response.data['moved'],
                     {'regions': 0, 'tripwires': 0, 'sensors': 0, 'cameras': 0})
    for obj in (inside_region, inside_sensor, cam):
      obj.refresh_from_db()
      self.assertEqual(obj.scene_id, self.parent.pk)
    self.assertEqual(cam.transforms[:2], [2.0, 2.5])
    self.assertTrue(ChildScene.objects.filter(
        parent=self.parent, child_id=response.data['child']).exists())

  def test_area_child_rejects_non_boolean_move_elements(self):
    before = Scene.objects.count()
    response = self._post_area('Placed', [1, 1], [5, 4], move_elements='yes')
    self.assertEqual(response.status_code, 400)
    self.assertIn('move_elements', response.data)
    self.assertEqual(Scene.objects.count(), before)

  def test_area_child_requires_name(self):
    url = f'/api/v1/scene/{self.parent.pk}/child-links/from-area/'
    response = self.admin_client.post(url, {'min': [1, 1], 'max': [5, 4]}, format='json')
    self.assertEqual(response.status_code, 400)
    self.assertIn('name', response.data)

  def test_area_child_is_unchanged_when_attached_again(self):
    response = self._post_area('Placed', [1, 1], [5, 4])
    self.assertEqual(response.status_code, 201)
    attach = self.admin_client.post(
        self.url, {'children': [{'child': response.data['child']}]}, format='json')
    self.assertEqual(attach.status_code, 200)
    self.assertEqual(attach.data['results'][0]['status'], 'unchanged')

