# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import re
from unittest.mock import patch
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from manager.context_processors import selected_settings
from manager.forms import CamCalibrateForm, CamUpdateForm
from manager.models import Cam, Pipeline, Scene
from manager.serializers import CamSerializer
from manager.pipeline_runtime import (
  PipelineSyncError,
  describe_camera_instance,
  reconcile_camera_pipeline,
  reconcile_pipeline_cameras,
  retry_pending_stops,
  sync_vippet_pipelines,
)
from manager.settings import _dlsps_stop_timeout, _env_flag

INSTANCE_ID = UUID('11111111-1111-4111-8111-111111111111')
HINT = settings.MLOPS_FLOW_DISABLED_HINT


def render_pipeline_field(camera):
  """Render the camera pipeline selector fragment (cam/pipeline_field.html) for ``camera``."""
  form = CamCalibrateForm(instance=Cam.objects.get(pk=camera.pk))
  return render_to_string('cam/pipeline_field.html', {'field': form['pipeline'], 'form': form},
                          request=RequestFactory().get('/'))


def calibrate_data(camera, **overrides):
  """Fields the calibrate sheet posts: the camera's current form values plus ``overrides``."""
  form = CamCalibrateForm(instance=camera)
  data = {name: form[name].value() for name in form.fields
          if form[name].value() not in (None, False)}
  data.update(overrides)
  return data


class EnvFlagTests(TestCase):

  def test_truthy_values_enable_flag(self):
    for value in ('true', 'TRUE', ' True ', '1', 't', 'yes', 'on'):
      with self.subTest(value=value), patch.dict('os.environ', {'ENABLE_MLOPS_FLOW': value}):
        self.assertTrue(_env_flag('ENABLE_MLOPS_FLOW'))

  def test_other_values_keep_flag_off(self):
    for value in ('', 'false', '0', 'no', 'off', 'enabled'):
      with self.subTest(value=value), patch.dict('os.environ', {'ENABLE_MLOPS_FLOW': value}):
        self.assertFalse(_env_flag('ENABLE_MLOPS_FLOW'))

  def test_unset_variable_keeps_flag_off(self):
    with patch.dict('os.environ', {}, clear=True):
      self.assertFalse(_env_flag('ENABLE_MLOPS_FLOW'))

  def test_flag_is_off_by_default_and_exposed_to_templates(self):
    self.assertFalse(settings.ENABLE_MLOPS_FLOW)
    context = selected_settings(RequestFactory().get('/'))
    self.assertFalse(context['ENABLE_MLOPS_FLOW'])
    self.assertEqual(context['MLOPS_FLOW_DISABLED_HINT'], HINT)
    self.assertIn('--enable-mlops-flow', HINT)
    self.assertIn('ENABLE_MLOPS_FLOW=true', HINT)

  def test_invalid_stop_timeout_uses_default_with_warning(self):
    for value in ('', '10s', '-1', 'nan', 'inf', '-inf'):
      with self.subTest(value=value), patch.dict('os.environ', {'DLSPS_STOP_TIMEOUT_S': value}):
        with self.assertLogs('manager.settings', level='WARNING'):
          self.assertEqual(_dlsps_stop_timeout(), 10.0)

  def test_valid_and_unset_stop_timeouts(self):
    with patch.dict('os.environ', {}, clear=True):
      self.assertEqual(_dlsps_stop_timeout(), 10.0)
    for value, expected in (('0', 0.0), ('2.5', 2.5), (' 12 ', 12.0)):
      with self.subTest(value=value), patch.dict('os.environ', {'DLSPS_STOP_TIMEOUT_S': value}):
        with self.assertNoLogs('manager.settings', level='WARNING'):
          self.assertEqual(_dlsps_stop_timeout(), expected)


@override_settings(ENABLE_MLOPS_FLOW=False)
class MlopsFlowDisabledTests(TestCase):

  @classmethod
  def setUpTestData(cls):
    cls.admin = get_user_model().objects.create_user(
      username='flag-admin', is_staff=True, is_superuser=True)
    cls.reader = get_user_model().objects.create_user(username='flag-reader')
    cls.scene = Scene.objects.create(name='Flag scene')
    cls.first = Pipeline.objects.create(name='First', pipeline='first ! fakesink')
    cls.second = Pipeline.objects.create(name='Second', pipeline='second ! fakesink')

  def setUp(self):
    self.client.force_login(self.admin)
    self.rest = APIClient()
    self.rest.force_authenticate(user=self.admin)
    for target in ('manager.pipeline_runtime.ViPPETClient', 'manager.pipeline_runtime.DLSPSClient',
                   'manager.models.sendUpdateCommand'):
      patcher = patch(target)
      self.addCleanup(patcher.stop)
      setattr(self, target.rsplit('.', 1)[1], patcher.start())

  def assert_no_external_calls(self):
    self.ViPPETClient.assert_not_called()
    self.DLSPSClient.assert_not_called()

  def post_calibrate(self, camera, **overrides):
    return self.client.post(reverse('cam_calibrate', args=[camera.pk]) + '?embed=1',
                            calibrate_data(camera, **overrides))

  def make_camera(self, pipeline=None, instance_id=None):
    camera = Cam.objects.create(sensor_id='flag-cam', name='Flag cam', scene=self.scene,
                                pipeline=pipeline)
    if instance_id is not None:
      Cam.objects.filter(pk=camera.pk).update(dlsps_instance_id=instance_id)
    return Cam.objects.get(pk=camera.pk)

  def test_pipeline_list_shows_disabled_controls_with_hint(self):
    response = self.client.get(reverse('pipeline_list'))
    self.assertContains(response, 'id="pipeline-actions-disabled"')
    self.assertContains(response, f'title="{HINT}"')
    self.assertContains(response, 'id="mlops-flow-disabled-note"')
    self.assertContains(response, 'aria-label="Update First (disabled)"')
    self.assertContains(response, 'aria-label="Delete First (disabled)"')
    for absent in ('id="pipeline-sync-form"', reverse('pipeline_sync'), reverse('pipeline_create'),
                   reverse('pipeline_update', args=[self.first.pk]),
                   reverse('pipeline_delete', args=[self.first.pk])):
      with self.subTest(absent=absent):
        self.assertNotContains(response, absent)
    self.assertContains(response, 'first ! fakesink')

  def test_disabled_buttons_cannot_submit(self):
    page = self.client.get(reverse('pipeline_list')).content.decode()
    actions = page[page.index('id="pipeline-actions-disabled"'):page.index('</div>', page.index(
      'id="pipeline-actions-disabled"'))]
    self.assertEqual(actions.count('<button'), 2)
    self.assertEqual(actions.count('type="button"'), 2)
    self.assertEqual(actions.count('aria-disabled="true"'), 2)
    self.assertNotIn('<form', actions)
    self.assertNotIn('csrfmiddlewaretoken', actions)
    inputs = re.findall(r'<input[^>]*>', actions)
    self.assertEqual(len(inputs), 3)
    for tag in inputs:
      with self.subTest(input=tag):
        self.assertIn('disabled', tag)

  def test_reader_cannot_access_pipeline_list(self):
    self.client.force_login(self.reader)
    response = self.client.get(reverse('pipeline_list'))
    self.assertEqual(response.status_code, 403)
    self.assertNotIn(b'first ! fakesink', response.content)

  def test_rest_camera_update_does_not_lock_or_reload_when_disabled(self):
    camera = self.make_camera(pipeline=self.first, instance_id=INSTANCE_ID)
    serializer = CamSerializer(camera, data={'name': 'Renamed'}, partial=True)
    self.assertTrue(serializer.is_valid(), serializer.errors)
    with patch.object(Cam.objects, 'select_for_update') as lock, \
         patch.object(camera, 'refresh_from_db') as reload:
      serializer.save()
    lock.assert_not_called()
    reload.assert_not_called()
    self.assertEqual(Cam.objects.get(pk=camera.pk).name, 'Renamed')
    self.assert_no_external_calls()

  def test_camera_posts_do_not_lock_when_disabled(self):
    camera = self.make_camera(pipeline=self.first)
    with patch.object(Cam.objects, 'select_for_update') as lock:
      self.assertEqual(self.rest.put(f'/api/v1/camera/{camera.sensor_id}', {'name': 'Renamed'},
                                     format='json').status_code, 200)
      response = self.post_calibrate(camera)
      self.assertTemplateUsed(response, 'cam/cam_calibrate_done.html')
    lock.assert_not_called()
    self.assert_no_external_calls()

  def test_superuser_cannot_mutate_or_sync(self):
    urls = (reverse('pipeline_create'), reverse('pipeline_update', args=[self.first.pk]),
            reverse('pipeline_delete', args=[self.first.pk]), reverse('pipeline_sync'))
    data = {'name': 'Changed', 'pipeline': 'changed ! fakesink'}
    for url in urls:
      for method in (self.client.get, self.client.post):
        with self.subTest(url=url, method=method.__name__):
          self.assertEqual(method(url, data).status_code, 403)
    self.assertEqual(set(Pipeline.objects.values_list('name', flat=True)), {'First', 'Second'})
    self.first.refresh_from_db()
    self.assertEqual(self.first.pipeline, 'first ! fakesink')
    self.assert_no_external_calls()

  def test_anonymous_is_still_redirected_to_sign_in(self):
    self.client.logout()
    response = self.client.post(reverse('pipeline_sync'))
    self.assertEqual(response.status_code, 302)
    self.assertIn(reverse('sign_in'), response['Location'])

  def test_camera_forms_disable_pipeline_field(self):
    camera = self.make_camera(pipeline=self.first)
    for form_class in (CamUpdateForm, CamCalibrateForm):
      with self.subTest(form=form_class.__name__):
        field = form_class(instance=camera).fields['pipeline']
        self.assertTrue(field.disabled)
        self.assertEqual(field.widget.attrs['title'], HINT)
    self.assertFalse(CamUpdateForm.base_fields['pipeline'].disabled)
    self.assertNotIn('title', CamUpdateForm.base_fields['pipeline'].widget.attrs)

  def test_camera_forms_render_greyed_selector_with_hint(self):
    camera = self.make_camera(pipeline=self.first, instance_id=INSTANCE_ID)
    fragment = render_pipeline_field(camera)
    self.assertIn('id="pipeline-mlops-flow-disabled"', fragment)
    self.assertIn(f'title="{HINT}"', fragment)
    self.assertIn(str(INSTANCE_ID), fragment)
    select = fragment[fragment.index('<select name="pipeline"'):fragment.index(
      '>', fragment.index('<select name="pipeline"'))]
    self.assertIn('disabled', select)
    page = self.client.get(reverse('cam_calibrate', args=[camera.pk]), {'embed': '1'})
    self.assertEqual(page.status_code, 200)
    self.assertContains(page, '<select name="pipeline"')
    content = page.content.decode()
    select = content[content.index('<select name="pipeline"'):content.index(
      '>', content.index('<select name="pipeline"'))]
    self.assertIn('disabled', select)
    self.assertIn(f'title="{HINT}"', select)

  def test_posted_pipeline_is_ignored_on_create(self):
    data = {'sensor_id': 'new-cam', 'name': 'New', 'scene': str(self.scene.pk),
            'pipeline': self.first.pk}
    response = self.rest.post('/api/v1/camera', data, format='json')
    self.assertEqual(response.status_code, 201, response.content)
    self.assertIsNone(Cam.objects.get(sensor_id='new-cam').pipeline)
    self.assertNotIn('pipeline', response.json())
    self.assert_no_external_calls()

  def test_stored_association_survives_update(self):
    camera = self.make_camera(pipeline=self.first, instance_id=INSTANCE_ID)
    for posted in (self.second.pk, ''):
      with self.subTest(posted=posted):
        response = self.post_calibrate(camera, name='Renamed', pipeline=posted)
        self.assertTemplateUsed(response, 'cam/cam_calibrate_done.html')
        camera.refresh_from_db()
        self.assertEqual((camera.name, camera.pipeline, camera.dlsps_instance_id),
                         ('Renamed', self.first, INSTANCE_ID))
    response = self.rest.put('/api/v1/camera/flag-cam', {'name': 'REST renamed',
                                                         'pipeline': self.second.pk},
                             format='json')
    self.assertEqual(response.status_code, 200, response.content)
    camera.refresh_from_db()
    self.assertEqual((camera.name, camera.pipeline, camera.dlsps_instance_id),
                     ('REST renamed', self.first, INSTANCE_ID))
    self.assert_no_external_calls()

  def test_calibrate_save_ignores_pipeline(self):
    camera = self.make_camera()
    response = self.post_calibrate(camera, pipeline=self.first.pk)
    self.assertTemplateUsed(response, 'cam/cam_calibrate_done.html')
    camera.refresh_from_db()
    self.assertIsNone(camera.pipeline)
    self.assert_no_external_calls()

  def test_camera_forms_accept_existing_mqtt_special_ids_when_disabled(self):
    camera = self.make_camera()
    for sensor_id in ('legacy/cam', 'legacy+cam', 'legacy#cam'):
      camera.sensor_id = sensor_id
      camera.save()
      for form_class in (CamUpdateForm, CamCalibrateForm):
        with self.subTest(sensor_id=sensor_id, form=form_class.__name__):
          form = form_class(instance=camera)
          data = {name: form[name].value() for name in form.fields
                  if form[name].value() not in (None, False)}
          bound = form_class(data=data, instance=camera)
          self.assertTrue(bound.is_valid(), bound.errors)
          bound.save()
    self.assert_no_external_calls()

  def test_saving_concurrently_deleted_camera_reinserts_when_disabled(self):
    camera = self.make_camera()
    Cam.objects.filter(pk=camera.pk).delete()
    camera.name = 'Restored'
    camera.save()
    self.assertEqual(Cam.objects.get(pk=camera.pk).name, 'Restored')
    self.assert_no_external_calls()

  def test_deleting_camera_does_not_contact_dlsps(self):
    camera = self.make_camera(pipeline=self.first, instance_id=INSTANCE_ID)
    with self.captureOnCommitCallbacks(execute=True):
      camera.delete()
    self.assert_no_external_calls()

  def test_runtime_entry_points_are_inert(self):
    camera = self.make_camera(pipeline=self.first)
    self.assertEqual(reconcile_camera_pipeline(camera.pk), [])
    self.assertEqual(reconcile_pipeline_cameras(self.first), [])
    self.assertIsNone(describe_camera_instance(camera))
    retry_pending_stops()
    with self.assertRaisesRegex(PipelineSyncError, '--enable-mlops-flow'):
      sync_vippet_pipelines()
    camera.refresh_from_db()
    self.assertIsNone(camera.dlsps_instance_id)
    self.assert_no_external_calls()


@override_settings(ENABLE_MLOPS_FLOW=True)
class MlopsFlowEnabledRenderingTests(TestCase):

  @classmethod
  def setUpTestData(cls):
    cls.admin = get_user_model().objects.create_user(
      username='flag-on-admin', is_staff=True, is_superuser=True)

  def setUp(self):
    self.client.force_login(self.admin)

  def test_enabled_flow_renders_active_controls_without_hint(self):
    pipeline_list = self.client.get(reverse('pipeline_list'))
    self.assertContains(pipeline_list, 'id="pipeline-sync-form"')
    self.assertNotContains(pipeline_list, 'mlops-flow-disabled')
    camera = Cam.objects.create(sensor_id='flag-on-cam', name='Flag on cam')
    self.assertNotIn('pipeline-mlops-flow-disabled', render_pipeline_field(camera))
    for form_class in (CamUpdateForm, CamCalibrateForm):
      with self.subTest(form=form_class.__name__):
        self.assertFalse(form_class().fields['pipeline'].disabled)
