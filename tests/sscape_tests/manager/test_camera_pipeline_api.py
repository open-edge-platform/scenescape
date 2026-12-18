# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Camera pipeline selection endpoint used by the React camera sheet."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from manager.models import Cam, Pipeline, Scene

URL = '/api/v1/camera/{}/pipeline'


class CameraPipelineApiTests(TestCase):

  @classmethod
  def setUpTestData(cls):
    user_model = get_user_model()
    cls.admin = user_model.objects.create_user(
      username='pipeline-admin', is_staff=True, is_superuser=True)
    cls.viewer = user_model.objects.create_user(username='pipeline-viewer')
    cls.scene = Scene.objects.create(name='pipeline-api-scene')
    cls.first = Pipeline.objects.create(name='First', pipeline='first ! fakesink')
    cls.second = Pipeline.objects.create(name='Second', pipeline='second ! fakesink')

  def setUp(self):
    with patch('manager.models.sendUpdateCommand'):
      self.camera = Cam.objects.create(sensor_id='api-cam', name='Api', scene=self.scene)
      self.other = Cam.objects.create(sensor_id='other-cam', name='Other', scene=self.scene,
                                      pipeline=self.second)
    self.client = APIClient()
    self.client.force_authenticate(user=self.admin)

  def test_get_reports_flag_state_and_unassigned_options(self):
    response = self.client.get(URL.format(self.camera.sensor_id))
    self.assertEqual(response.status_code, 200)
    self.assertFalse(response.data['enabled'])
    self.assertIn('--enable-mlops-flow', response.data['disabledHint'])
    self.assertEqual([o['name'] for o in response.data['options']], ['First'])
    self.assertIsNone(response.data['pipeline'])

  def test_unknown_camera_is_not_found(self):
    self.assertEqual(self.client.get(URL.format('missing')).status_code, 404)

  def test_options_without_a_camera_exclude_assigned_pipelines(self):
    response = self.client.get('/api/v1/pipelines')
    self.assertEqual(response.status_code, 200)
    self.assertEqual([o['name'] for o in response.data['options']], ['First'])
    self.assertIsNone(response.data['pipeline'])
    self.assertEqual(self.client.put('/api/v1/pipelines', {}, format='json').status_code, 405)

  def test_put_is_rejected_while_flow_disabled(self):
    response = self.client.put(URL.format(self.camera.sensor_id),
                               {'pipeline': self.first.pk}, format='json')
    self.assertEqual(response.status_code, 403)
    self.camera.refresh_from_db()
    self.assertIsNone(self.camera.pipeline)

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_select_and_clear_pipeline_reconciles(self):
    with patch('manager.views.reconcile_camera_pipeline') as reconcile, \
         patch('manager.models.sendUpdateCommand'):
      reconcile.side_effect = lambda pk, on_warnings=None: on_warnings(['careful'])
      response = self.client.put(URL.format(self.camera.sensor_id),
                                 {'pipeline': self.first.pk}, format='json')
      self.assertEqual(response.status_code, 200, response.data)
      self.assertEqual(response.data['pipeline'], self.first.pk)
      self.assertEqual(response.data['warnings'], ['careful'])
      self.camera.refresh_from_db()
      self.assertEqual(self.camera.pipeline, self.first)

      response = self.client.put(URL.format(self.camera.sensor_id),
                                 {'pipeline': None}, format='json')
      self.assertEqual(response.status_code, 200, response.data)
      self.camera.refresh_from_db()
      self.assertIsNone(self.camera.pipeline)
    self.assertEqual(reconcile.call_count, 2)

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_pipeline_used_by_another_camera_is_rejected(self):
    with patch('manager.views.reconcile_camera_pipeline') as reconcile:
      response = self.client.put(URL.format(self.camera.sensor_id),
                                 {'pipeline': self.second.pk}, format='json')
    self.assertEqual(response.status_code, 400)
    reconcile.assert_not_called()

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_invalid_pipeline_id_is_rejected(self):
    for value in ('abc', 99999):
      with self.subTest(value=value):
        response = self.client.put(URL.format(self.camera.sensor_id),
                                   {'pipeline': value}, format='json')
        self.assertEqual(response.status_code, 400)

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_non_superuser_cannot_select_pipeline(self):
    self.client.force_authenticate(user=self.viewer)
    response = self.client.put(URL.format(self.camera.sensor_id),
                               {'pipeline': self.first.pk}, format='json')
    self.assertEqual(response.status_code, 403)
    self.camera.refresh_from_db()
    self.assertIsNone(self.camera.pipeline)

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_get_includes_live_dlsps_status_when_available(self):
    live = {'state': 'RUNNING', 'message': 'Pipeline is healthy'}
    with patch('manager.views.describe_camera_instance', return_value=live):
      response = self.client.get(URL.format(self.camera.sensor_id))
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data['status'], 'RUNNING')
    self.assertEqual(response.data['message'], 'Pipeline is healthy')

  def test_get_omits_status_when_describe_returns_none(self):
    with patch('manager.views.describe_camera_instance', return_value=None):
      response = self.client.get(URL.format(self.camera.sensor_id))
    self.assertEqual(response.status_code, 200)
    self.assertNotIn('status', response.data)
    self.assertNotIn('message', response.data)
