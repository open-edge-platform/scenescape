# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from importlib import import_module
from unittest.mock import patch
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from manager.api import ManageThing
from manager.forms import CamCalibrateForm, CamUpdateForm, PipelineForm
from manager.models import Cam, PendingDLSPSStop, Pipeline, PubSubACL, Scene
from manager.serializers import CamSerializer


def pipelines_api(user):
  """Authenticated API client for the React Pipelines REST surface."""
  client = APIClient()
  client.force_authenticate(user=user)
  return client


class PipelineFormTests(TestCase):

  def test_pipeline_preserves_whitespace(self):
    text = '  videotestsrc !\n  fakesink  '
    field = PipelineForm.base_fields['pipeline']
    self.assertEqual(field.clean(text), text)

  def test_blank_pipeline_is_rejected(self):
    form = PipelineForm(data={'name': 'Blank', 'pipeline': ' \n '})
    self.assertFalse(form.is_valid())
    self.assertIn('pipeline', form.errors)

  def test_form_uses_responsive_styled_widgets(self):
    form = PipelineForm()
    self.assertEqual(form.fields['name'].widget.attrs['class'], 'form-control')
    editor_attrs = form.fields['pipeline'].widget.attrs
    self.assertEqual(editor_attrs['class'], 'form-control text-monospace')
    self.assertEqual(editor_attrs['rows'], 12)
    self.assertEqual(editor_attrs['spellcheck'], 'false')

  def test_camera_forms_offer_pipeline(self):
    self.assertIn('pipeline', CamCalibrateForm.base_fields)
    self.assertIn('pipeline', CamUpdateForm.base_fields)
    self.assertFalse(CamCalibrateForm.base_fields['pipeline'].required)
    self.assertFalse(CamUpdateForm.base_fields['pipeline'].required)

  def test_pipeline_not_added_to_camera_api(self):
    self.assertNotIn('pipeline', CamSerializer().fields)

  def test_dlsps_instance_id_is_not_editable(self):
    self.assertFalse(Cam._meta.get_field('dlsps_instance_id').editable)
    for form_class in (CamUpdateForm, CamCalibrateForm):
      self.assertNotIn('dlsps_instance_id', form_class.base_fields)
    self.assertNotIn('dlsps_instance_id', CamSerializer().fields)

  def test_vippet_pipeline_id_is_not_editable(self):
    self.assertFalse(Pipeline._meta.get_field('vippet_pipeline_id').editable)
    self.assertNotIn('vippet_pipeline_id', PipelineForm.base_fields)


@override_settings(ENABLE_MLOPS_FLOW=True)
class PipelineTests(TestCase):

  @classmethod
  def setUpTestData(cls):
    cls.admin = get_user_model().objects.create_user(
      username='pipeline-admin', is_staff=True, is_superuser=True)
    cls.reader = get_user_model().objects.create_user(username='pipeline-reader')

  def setUp(self):
    self.client.force_login(self.admin)

  def test_unique_names(self):
    Pipeline.objects.create(name='Shared', pipeline='videotestsrc ! fakesink')
    with self.assertRaises(IntegrityError), transaction.atomic():
      Pipeline.objects.create(name='Shared', pipeline='fakesrc ! fakesink')

  def test_names_sorted(self):
    Pipeline.objects.create(name='Zebra', pipeline='fakesrc ! fakesink')
    Pipeline.objects.create(name='Alpha', pipeline='fakesrc ! fakesink')
    self.assertEqual(list(Pipeline.objects.values_list('name', flat=True)), ['Alpha', 'Zebra'])

  def test_dlsps_instance_id_is_optional_and_persisted(self):
    with patch('manager.models.sendUpdateCommand'):
      camera = Cam.objects.create(sensor_id='external-camera', name='External')
    camera.refresh_from_db()
    self.assertIsNone(camera.dlsps_instance_id)
    instance_id = UUID('3f1c0d2e-8a4b-4d6c-9e1f-2a3b4c5d6e7f')
    Cam.objects.filter(pk=camera.pk).update(dlsps_instance_id=instance_id)
    camera.refresh_from_db()
    self.assertEqual(camera.dlsps_instance_id, instance_id)

  def test_user_cannot_set_or_overwrite_dlsps_instance_id(self):
    instance_id = UUID('3f1c0d2e-8a4b-4d6c-9e1f-2a3b4c5d6e7f')
    scene = Scene.objects.create(name='External scene')
    data = {'name': 'External', 'sensor_id': 'external-camera', 'scene': str(scene.pk),
            'dlsps_instance_id': str(instance_id)}
    rest = APIClient()
    rest.force_authenticate(user=self.admin)
    with patch('manager.models.sendUpdateCommand'):
      response = rest.post('/api/v1/camera', data, format='json')
    self.assertEqual(response.status_code, 201, response.content)
    camera = Cam.objects.get(sensor_id='external-camera')
    self.assertIsNone(camera.dlsps_instance_id)
    Cam.objects.filter(pk=camera.pk).update(dlsps_instance_id=instance_id)
    data['dlsps_instance_id'] = '00000000-0000-0000-0000-000000000001'
    with patch('manager.models.sendUpdateCommand'):
      response = rest.put('/api/v1/camera/external-camera', data, format='json')
    self.assertEqual(response.status_code, 200, response.content)
    camera.refresh_from_db()
    self.assertEqual(camera.dlsps_instance_id, instance_id)
    page = self.client.get(reverse('cam_calibrate', args=[camera.pk]), {'embed': '1'})
    self.assertNotContains(page, 'name="dlsps_instance_id"')

  def test_form_rejects_duplicate_name(self):
    Pipeline.objects.create(name='Shared', pipeline='fakesrc ! fakesink')
    form = PipelineForm(data={'name': 'Shared', 'pipeline': 'videotestsrc ! fakesink'})
    self.assertFalse(form.is_valid())
    self.assertIn('name', form.errors)

  def test_vippet_pipeline_id_is_optional_persisted_and_displayed(self):
    pipeline = Pipeline.objects.create(name='Vippet', pipeline='fakesrc ! fakesink')
    pipeline.refresh_from_db()
    self.assertIsNone(pipeline.vippet_pipeline_id)
    pipeline.vippet_pipeline_id = 'pipeline-a3f5d9e1'
    pipeline.save(update_fields=['vippet_pipeline_id'])
    pipeline.refresh_from_db()
    self.assertEqual(pipeline.vippet_pipeline_id, 'pipeline-a3f5d9e1')
    response = pipelines_api(self.admin).get('/api/v1/pipelines')
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data['pipelines'][0]['vippetPipelineId'], 'pipeline-a3f5d9e1')

  def test_user_cannot_set_or_overwrite_vippet_pipeline_id(self):
    data = {'name': 'Vippet', 'pipeline': 'fakesrc ! fakesink',
            'vippet_pipeline_id': 'pipeline-forged'}
    api = pipelines_api(self.admin)
    created = api.post('/api/v1/pipelines', data, format='json')
    self.assertEqual(created.status_code, 201, created.content)
    pipeline = Pipeline.objects.get(name='Vippet')
    self.assertIsNone(pipeline.vippet_pipeline_id)
    self.assertIsNone(created.data.get('vippetPipelineId'))
    pipeline.vippet_pipeline_id = 'pipeline-a3f5d9e1'
    pipeline.save(update_fields=['vippet_pipeline_id'])
    updated = api.put(f'/api/v1/pipelines/{pipeline.pk}', data, format='json')
    self.assertEqual(updated.status_code, 200, updated.content)
    pipeline.refresh_from_db()
    self.assertEqual(pipeline.vippet_pipeline_id, 'pipeline-a3f5d9e1')
    self.assertEqual(updated.data.get('vippetPipelineId'), 'pipeline-a3f5d9e1')

  def test_vippet_pipeline_id_is_returned_as_text_in_api(self):
    Pipeline.objects.create(name='Vippet', pipeline='fakesrc ! fakesink',
                            vippet_pipeline_id='<script>alert(1)</script>')
    response = pipelines_api(self.admin).get('/api/v1/pipelines')
    self.assertEqual(response.status_code, 200)
    # React renders via text nodes; API must not HTML-escape, but must round-trip the raw id.
    self.assertEqual(
      response.data['pipelines'][0]['vippetPipelineId'], '<script>alert(1)</script>')

  def test_pipeline_is_exclusive_and_delete_clears_reference(self):
    pipeline = Pipeline.objects.create(name='Shared', pipeline='fakesrc ! fakesink')
    with patch('manager.models.sendUpdateCommand'):
      first = Cam.objects.create(sensor_id='pipeline-first', name='First', pipeline=pipeline)
      with self.assertRaises(IntegrityError), transaction.atomic():
        Cam.objects.create(sensor_id='pipeline-second', name='Second', pipeline=pipeline)
      self.assertEqual(pipeline.cameras.count(), 1)
      pipeline.delete()
    first.refresh_from_db()
    self.assertIsNone(first.pipeline_id)

  def test_camera_selectors_exclude_assigned_pipelines_and_keep_current(self):
    selected = Pipeline.objects.create(name='Selected', pipeline='fakesrc ! fakesink')
    free = Pipeline.objects.create(name='Free', pipeline='fakesrc ! fakesink')
    other = Pipeline.objects.create(name='Other', pipeline='fakesrc ! fakesink')
    with patch('manager.models.sendUpdateCommand'):
      camera = Cam.objects.create(sensor_id='selected-camera', name='Selected', pipeline=selected)
      Cam.objects.create(sensor_id='other-camera', name='Other', pipeline=other)
    for form_class in (CamUpdateForm, CamCalibrateForm):
      with self.subTest(form=form_class.__name__):
        self.assertEqual(list(form_class().fields['pipeline'].queryset), [free])
        self.assertEqual(set(form_class(instance=camera).fields['pipeline'].queryset),
                         {selected, free})
        form = form_class(data={'pipeline': other.pk}, instance=camera)
        self.assertFalse(form.is_valid())
        self.assertIn('pipeline', form.errors)
    camera.pipeline = None
    with patch('manager.models.sendUpdateCommand'):
      camera.save()
    self.assertIn(selected, CamUpdateForm().fields['pipeline'].queryset)

  def test_pipeline_uuid_is_displayed_read_only(self):
    instance_id = UUID('3f1c0d2e-8a4b-4d6c-9e1f-2a3b4c5d6e7f')
    with patch('manager.models.sendUpdateCommand'):
      camera = Cam.objects.create(sensor_id='visible-camera', name='Visible',
                                  dlsps_instance_id=instance_id)
    # React camera sheet reads instance id from the dedicated pipeline API.
    state = pipelines_api(self.admin).get(f'/api/v1/camera/{camera.sensor_id}/pipeline')
    self.assertEqual(state.status_code, 200)
    self.assertEqual(state.data['dlspsInstanceId'], str(instance_id))
    page = self.client.get(reverse('pipelines'))
    self.assertContains(page, 'id="ss-spa-root"')
    self.assertContains(page, 'ui/spa.js')
    self.assertNotContains(page, 'DLSPS instance UUID')

  def test_pipeline_does_not_change_camera_runtime_data(self):
    pipeline = Pipeline.objects.create(name='Shared', pipeline='fakesrc ! fakesink')
    camera = Cam(sensor_id='pipeline-runtime', name='Runtime')
    before = camera.cameraData('update')
    camera.pipeline = pipeline
    self.assertEqual(camera.cameraData('update'), before)

  def test_list_requires_login(self):
    self.client.logout()
    self.assertEqual(self.client.get(reverse('pipelines')).status_code, 302)

  def test_empty_list(self):
    response = pipelines_api(self.admin).get('/api/v1/pipelines')
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data.get('pipelines'), [])
    page = self.client.get(reverse('pipelines'))
    self.assertContains(page, 'id="ss-spa-root"')
    self.assertContains(page, 'ui/spa.js')

  def test_list_returns_pipeline_string_via_api(self):
    Pipeline.objects.create(name='<b>Name</b>', pipeline='<script>alert(1)</script>')
    response = pipelines_api(self.admin).get('/api/v1/pipelines')
    self.assertEqual(response.status_code, 200)
    row = response.data['pipelines'][0]
    self.assertEqual(row['name'], '<b>Name</b>')
    self.assertEqual(row['pipeline'], '<script>alert(1)</script>')

  def test_non_superusers_cannot_list_or_mutate(self):
    pipeline = Pipeline.objects.create(name='Shared', pipeline='secret ! fakesink')
    staff = get_user_model().objects.create_user(username='pipeline-staff', is_staff=True)
    for user in (self.reader, staff):
      with self.subTest(user=user):
        self.client.force_login(user)
        response = self.client.get(reverse('pipelines'))
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(b'secret ! fakesink', response.content)
        api = pipelines_api(user)
        listed = api.get('/api/v1/pipelines')
        self.assertEqual(listed.status_code, 403)
        self.assertNotIn(b'secret ! fakesink', listed.content)
        self.assertEqual(api.post('/api/v1/pipelines',
                                  {'name': 'X', 'pipeline': 'a ! b'},
                                  format='json').status_code, 403)
        self.assertEqual(api.put(f'/api/v1/pipelines/{pipeline.pk}',
                                 {'name': 'X', 'pipeline': 'a ! b'},
                                 format='json').status_code, 403)
        self.assertEqual(api.delete(f'/api/v1/pipelines/{pipeline.pk}').status_code, 403)

  def test_create_update_delete(self):
    api = pipelines_api(self.admin)
    response = api.post('/api/v1/pipelines',
                        {'name': 'Shared', 'pipeline': 'fakesrc ! fakesink'}, format='json')
    self.assertEqual(response.status_code, 201, response.content)
    pipeline = Pipeline.objects.get(name='Shared')
    self.assertEqual(str(pipeline), 'Shared')
    page = self.client.get(reverse('pipelines'))
    self.assertContains(page, 'id="ss-spa-root"')
    self.assertContains(page, 'ui/spa.js')
    response = api.put(f'/api/v1/pipelines/{pipeline.pk}',
                       {'name': 'Updated', 'pipeline': 'videotestsrc ! fakesink'},
                       format='json')
    self.assertEqual(response.status_code, 200, response.content)
    pipeline.refresh_from_db()
    self.assertEqual(pipeline.name, 'Updated')
    self.assertTrue(Pipeline.objects.filter(pk=pipeline.pk).exists())
    response = api.delete(f'/api/v1/pipelines/{pipeline.pk}')
    self.assertEqual(response.status_code, 200, response.content)
    self.assertFalse(Pipeline.objects.filter(pk=pipeline.pk).exists())

  def test_mutations_require_csrf(self):
    client = Client(enforce_csrf_checks=True)
    client.force_login(self.admin)
    response = client.post('/api/v1/pipelines',
                           data='{"name": "Rejected", "pipeline": "fakesink"}',
                           content_type='application/json')
    self.assertEqual(response.status_code, 403)
    self.assertFalse(Pipeline.objects.filter(name='Rejected').exists())

  def test_scene_creation_serializes_cameras_with_migrated_schema(self):
    request = APIRequestFactory().post(
      '/api/v1/scene', {'name': 'Import regression', 'scale': 100}, format='json')
    force_authenticate(request, user=self.admin)
    with patch('manager.models.sendUpdateCommand'):
      response = ManageThing.as_view()(request, thing_type='scene')
    self.assertEqual(response.status_code, 201)
    self.assertNotIn('cameras', response.data)
    self.assertTrue(Scene.objects.filter(name='Import regression').exists())

  def test_migration_matches_pipeline_model(self):
    executor = MigrationExecutor(connection)
    self.assertEqual(executor.loader.detect_conflicts(), {})
    self.assertEqual(executor.loader.detect_conflicts(), {})
    graph = executor.loader.graph
    self.assertEqual(graph.leaf_nodes('manager'),
                     [('manager', '0020_meshgenerationrequest_replace_glb')])
    self.assertIn(('manager', '0013_dlsps_pipeline_integration'),
                  graph.forwards_plan(('manager', '0020_meshgenerationrequest_replace_glb')))
    state = executor.loader.project_state()
    historical = state.apps.get_model('manager', 'Pipeline')
    for name in ('id', 'name', 'pipeline', 'vippet_pipeline_id'):
      self.assertEqual(historical._meta.get_field(name).deconstruct()[1:],
                       Pipeline._meta.get_field(name).deconstruct()[1:])
    module = import_module('manager.migrations.0013_dlsps_pipeline_integration')
    self.assertEqual(module.Migration.dependencies, [('manager', '0012_scene_map_origin')])
    self.assertEqual(len(module.Migration.operations), 8)
    historical_camera = state.apps.get_model('manager', 'Cam')
    for name in ('dlsps_instance_id', 'dlsps_pipeline_digest', 'dlsps_launch_id'):
      self.assertEqual(historical_camera._meta.get_field(name).deconstruct()[1:],
                       Cam._meta.get_field(name).deconstruct()[1:])
    historical_stop = state.apps.get_model('manager', 'PendingDLSPSStop')
    for field in PendingDLSPSStop._meta.get_fields():
      self.assertEqual(historical_stop._meta.get_field(field.name).deconstruct()[1:],
                       field.deconstruct()[1:])
    historical_acl = state.apps.get_model('manager', 'PubSubACL')
    self.assertEqual(historical_acl._meta.get_field('topic').deconstruct()[1:],
                     PubSubACL._meta.get_field('topic').deconstruct()[1:])


class PipelineMigrationTests(TransactionTestCase):

  def test_upgrade_and_rollback_preserve_camera(self):
    old_target = [('manager', '0012_scene_map_origin')]
    new_target = [('manager', '0013_dlsps_pipeline_integration')]
    executor = MigrationExecutor(connection)
    executor.migrate(old_target)
    try:
      old_apps = executor.loader.project_state(old_target).apps
      camera = old_apps.get_model('manager', 'Cam').objects.create(
        sensor_id='migration-camera', name='Existing')
      camera_pk = camera.pk
      user = old_apps.get_model('auth', 'User').objects.create(username='migration-acl')
      acl = old_apps.get_model('manager', 'PubSubACL').objects.create(
        user_id=user.pk, topic='DATA_CAMERA', access=1)
      executor = MigrationExecutor(connection)
      executor.migrate(new_target)
      apps = executor.loader.project_state(new_target).apps
      camera_model = apps.get_model('manager', 'Cam')
      self.assertIsNone(camera_model.objects.get(pk=camera_pk).pipeline_id)
      self.assertEqual(apps.get_model('manager', 'PubSubACL').objects.get(pk=acl.pk).topic,
                       'DATA_CAMERA')
      pending = apps.get_model('manager', 'PendingDLSPSStop').objects.create(
        instance_id=UUID('3f1c0d2e-8a4b-4d6c-9e1f-2a3b4c5d6e7f'))
      self.assertIsNone(pending.next_retry_at)
      pipeline = apps.get_model('manager', 'Pipeline').objects.create(
        name='Migrated', pipeline='fakesrc ! fakesink')
      self.assertIsNone(pipeline.vippet_pipeline_id)
      pipeline.vippet_pipeline_id = 'pipeline-a3f5d9e1'
      pipeline.save()
      pipeline.refresh_from_db()
      self.assertEqual(pipeline.vippet_pipeline_id, 'pipeline-a3f5d9e1')
      migrated_camera = camera_model.objects.get(pk=camera_pk)
      self.assertIsNone(migrated_camera.dlsps_instance_id)
      migrated_camera.dlsps_instance_id = UUID('3f1c0d2e-8a4b-4d6c-9e1f-2a3b4c5d6e7f')
      migrated_camera.save()
      migrated_camera.refresh_from_db()
      self.assertEqual(str(migrated_camera.dlsps_instance_id),
                       '3f1c0d2e-8a4b-4d6c-9e1f-2a3b4c5d6e7f')
      camera_model.objects.filter(pk=camera_pk).update(pipeline_id=pipeline.pk)
      second = camera_model.objects.create(sensor_id='second-migration-camera', name='Second')
      with self.assertRaises(IntegrityError), transaction.atomic():
        camera_model.objects.filter(pk=second.pk).update(pipeline_id=pipeline.pk)
      executor = MigrationExecutor(connection)
      executor.migrate(old_target)
      self.assertTrue(old_apps.get_model('manager', 'Cam').objects.filter(pk=camera_pk).exists())
      self.assertEqual(old_apps.get_model('manager', 'PubSubACL').objects.get(pk=acl.pk).topic,
                       'DATA_CAMERA')
    finally:
      executor = MigrationExecutor(connection)
      executor.migrate(executor.loader.graph.leaf_nodes())
