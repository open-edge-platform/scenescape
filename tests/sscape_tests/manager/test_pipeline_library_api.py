# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pipeline library REST API used by the React Pipelines page."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from manager.models import Cam, Pipeline, Scene

BASE = '/api/v1/pipelines'


class PipelineLibraryApiTests(TestCase):

  @classmethod
  def setUpTestData(cls):
    user_model = get_user_model()
    cls.admin = user_model.objects.create_user(
      username='lib-admin', is_staff=True, is_superuser=True)
    cls.viewer = user_model.objects.create_user(username='lib-viewer')

  def setUp(self):
    self.client = APIClient()
    self.client.force_authenticate(user=self.admin)
    self.first = Pipeline.objects.create(name='First', pipeline='first ! fakesink')

  def test_superuser_list_includes_pipeline_strings_and_sync_filter(self):
    response = self.client.get(BASE)
    self.assertEqual(response.status_code, 200)
    self.assertFalse(response.data['enabled'])
    self.assertEqual(response.data['pipelines'][0]['pipeline'], 'first ! fakesink')
    self.assertEqual(response.data['syncFilter'], {'tags': '', 'tagMatch': 'any'})

  def test_reader_cannot_list_pipelines(self):
    self.client.force_authenticate(user=self.viewer)
    response = self.client.get(BASE)
    self.assertEqual(response.status_code, 403)
    self.assertNotIn(b'first ! fakesink', response.content)

  def test_writes_are_forbidden_while_flow_disabled(self):
    self.assertEqual(self.client.post(BASE, {'name': 'N', 'pipeline': 'a ! b'},
                                      format='json').status_code, 403)
    self.assertEqual(self.client.put(f'{BASE}/{self.first.pk}', {}, format='json').status_code, 403)
    self.assertEqual(self.client.delete(f'{BASE}/{self.first.pk}').status_code, 403)
    self.assertEqual(self.client.post(f'{BASE}/sync', {}, format='json').status_code, 403)
    self.assertEqual(Pipeline.objects.count(), 1)

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_create_validates_and_persists(self):
    response = self.client.post(BASE, {'name': 'Second', 'pipeline': ' \n '}, format='json')
    self.assertEqual(response.status_code, 400)
    self.assertIn('pipeline', response.data)
    response = self.client.post(BASE, {'name': 'Second', 'pipeline': 'a ! b'}, format='json')
    self.assertEqual(response.status_code, 201)
    self.assertTrue(Pipeline.objects.filter(name='Second').exists())

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_update_reconciles_cameras_only_when_the_string_changes(self):
    with patch('manager.views.reconcile_pipeline_cameras') as reconcile:
      reconcile.side_effect = lambda pipeline, on_warnings=None: on_warnings(['restarted'])
      renamed = self.client.put(f'{BASE}/{self.first.pk}',
                                {'name': 'Renamed', 'pipeline': 'first ! fakesink'}, format='json')
      self.assertEqual(renamed.status_code, 200)
      reconcile.assert_not_called()
      changed = self.client.put(f'{BASE}/{self.first.pk}',
                                {'name': 'Renamed', 'pipeline': 'other ! fakesink'}, format='json')
      self.assertEqual(changed.data['warnings'], ['restarted'])
    reconcile.assert_called_once()

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_delete_reconciles_cameras_that_used_it(self):
    scene = Scene.objects.create(name='lib-scene')
    with patch('manager.models.sendUpdateCommand'):
      camera = Cam.objects.create(sensor_id='lib-cam', name='Lib', scene=scene,
                                  pipeline=self.first)
    with patch('manager.views.reconcile_camera_pipeline') as reconcile:
      response = self.client.delete(f'{BASE}/{self.first.pk}')
    self.assertEqual(response.status_code, 200)
    self.assertFalse(Pipeline.objects.filter(pk=self.first.pk).exists())
    reconcile.assert_called_once()
    self.assertEqual(reconcile.call_args.args, (camera.pk,))

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_sync_reports_summary_and_remembers_filter(self):
    result = type('R', (), {'created': ['a'], 'updated': [], 'unchanged': 2, 'skipped': ['x'],
                            'pipelines_total': 5, 'pipelines_matched': 3})()
    with patch('manager.views.sync_vippet_pipelines', return_value=result) as sync:
      response = self.client.post(f'{BASE}/sync', {'tags': 'Retail', 'tag_match': 'all'},
                                  format='json')
    self.assertEqual(response.status_code, 200, response.data)
    self.assertIn('1 created', response.data['summary'])
    self.assertEqual(response.data['skipped'], ['x'])
    self.assertTrue(sync.call_args.args[0].labels)

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_sync_rejects_an_invalid_filter(self):
    response = self.client.post(f'{BASE}/sync', {'tags': 'bad\x00tag'}, format='json')
    self.assertEqual(response.status_code, 400)

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_non_superuser_cannot_write(self):
    self.client.force_authenticate(user=self.viewer)
    self.assertEqual(self.client.post(BASE, {'name': 'N', 'pipeline': 'a ! b'},
                                      format='json').status_code, 403)

  def test_pipelines_page_is_superuser_only(self):
    self.client.logout()
    self.client.force_login(self.viewer)
    self.assertEqual(self.client.get('/pipelines/').status_code, 403)
    self.client.force_login(self.admin)
    self.assertEqual(self.client.get('/pipelines/').status_code, 200)
