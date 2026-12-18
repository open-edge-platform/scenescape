# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit coverage for React UI backend port fixes (serializers / archive / bootstrap)."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, override_settings
from rest_framework.test import APIClient, APIRequestFactory

from manager.models import Cam, ChildScene, Scene
from manager.scene_archive import SceneArchiveSerializer
from manager.serializers import CamSerializer, ChildSceneSerializer, SceneSerializer
from manager.services.ui_bootstrap import (
  build_scene_detail_bootstrap,
  build_scenes_home_bootstrap,
  resolve_ui_bootstrap,
)


class MeshTransformZeroTests(TestCase):
  """Scene mesh getters must preserve legitimate 0.0 components."""

  def test_zero_translation_and_rotation_are_preserved(self):
    scene = Scene.objects.create(name="mesh-zeros")
    scene.translation_x = 0.0
    scene.translation_y = 5.0
    scene.translation_z = 0.0
    scene.rotation_x = 0.0
    scene.rotation_y = 0.0
    scene.rotation_z = 90.0
    scene.scale_x = 0.0
    scene.scale_y = 1.0
    scene.scale_z = 1.0
    scene.save()

    data = SceneSerializer(scene).data
    self.assertEqual(data["mesh_translation"], [0.0, 5.0, 0.0])
    self.assertEqual(data["mesh_rotation"], [0.0, 0.0, 90.0])
    self.assertEqual(data["mesh_scale"], [0.0, 1.0, 1.0])

  def test_unset_mesh_components_use_defaults(self):
    scene = Scene(
        name="mesh-unset",
        translation_x=None, translation_y=None, translation_z=None,
        rotation_x=None, rotation_y=None, rotation_z=None,
        scale_x=None, scale_y=None, scale_z=None,
    )
    data = SceneSerializer(scene).data
    self.assertEqual(data["mesh_translation"], [0, 0, 0])
    self.assertEqual(data["mesh_rotation"], [0, 0, 0])
    self.assertEqual(data["mesh_scale"], [1, 1, 1])


class SceneArchiveContextTests(TestCase):
  """Nested archive serialization must forward request context to cameras."""

  @classmethod
  def setUpTestData(cls):
    cls.admin = get_user_model().objects.create_user(
        username="archive-admin", is_staff=True, is_superuser=True)
    cls.viewer = get_user_model().objects.create_user(username="archive-viewer")
    cls.parent = Scene.objects.create(name="archive-parent")
    cls.child = Scene.objects.create(name="archive-child")
    ChildScene.objects.create(
        parent=cls.parent, child=cls.child, child_type="local")
    with patch("manager.models.sendUpdateCommand"):
      Cam.objects.create(
          sensor_id="nested-cam", name="Nested", scene=cls.child,
          camera_pipeline="secret ! fakesink", use_camera_pipeline=True,
          command="gst-launch secret")

  def test_nested_export_keeps_pipeline_for_superuser(self):
    request = APIRequestFactory().get("/")
    request.user = self.admin
    exported = SceneArchiveSerializer(self.parent, context={"request": request}).data
    camera = exported["children"][0]["cameras"][0]
    self.assertEqual(camera["camera_pipeline"], "secret ! fakesink")
    self.assertEqual(camera["command"], "gst-launch secret")

  def test_nested_export_redacts_without_superuser_context(self):
    exported = SceneArchiveSerializer(self.parent).data
    camera = exported["children"][0]["cameras"][0]
    self.assertNotIn("camera_pipeline", camera)
    self.assertNotIn("command", camera)

    request = APIRequestFactory().get("/")
    request.user = self.viewer
    redacted = SceneArchiveSerializer(
        self.parent, context={"request": request}).data
    camera = redacted["children"][0]["cameras"][0]
    self.assertNotIn("camera_pipeline", camera)


class ManageThingSerializerContextTests(TestCase):
  """Camera GET must pass request context so superusers see sensitive fields."""

  @classmethod
  def setUpTestData(cls):
    cls.admin = get_user_model().objects.create_user(
        username="ctx-admin", is_staff=True, is_superuser=True)
    cls.viewer = get_user_model().objects.create_user(username="ctx-viewer")
    with patch("manager.models.sendUpdateCommand"):
      cls.camera = Cam.objects.create(
          sensor_id="ctx-cam", name="Ctx",
          camera_pipeline="pipe ! fakesink", command="cmd")

  def test_superuser_get_includes_sensitive_fields(self):
    client = APIClient()
    client.force_authenticate(user=self.admin)
    response = client.get(f"/api/v1/camera/{self.camera.sensor_id}")
    self.assertEqual(response.status_code, 200)
    self.assertEqual(response.data["camera_pipeline"], "pipe ! fakesink")
    self.assertEqual(response.data["command"], "cmd")

  def test_non_superuser_get_redacts_sensitive_fields(self):
    client = APIClient()
    client.force_authenticate(user=self.viewer)
    response = client.get(f"/api/v1/camera/{self.camera.sensor_id}")
    self.assertEqual(response.status_code, 200)
    self.assertNotIn("camera_pipeline", response.data)
    self.assertNotIn("command", response.data)


class RemoteChildMqttPasswordTests(TestCase):
  """Partial updates of existing remote children may omit mqtt_password."""

  def setUp(self):
    self.parent = Scene.objects.create(name="remote-parent")
    self.remote_id = uuid4()
    self.link = ChildScene.objects.create(
        parent=self.parent,
        child_type="remote",
        remote_child_id=self.remote_id,
        child_name="Remote",
        host_name="remote.example",
        mqtt_username="mqtt-user",
        mqtt_password="stored-secret",
    )

  def _remote_payload(self, **overrides):
    data = {
        "child_type": "remote",
        "parent": self.parent.pk,
        "remote_child_id": str(self.remote_id),
        "child_name": "Remote",
        "host_name": "remote.example",
        "mqtt_username": "mqtt-user",
    }
    data.update(overrides)
    return data

  def test_partial_update_omits_password_and_keeps_stored(self):
    serializer = ChildSceneSerializer(
        self.link, data=self._remote_payload(child_name="Renamed"), partial=True)
    self.assertTrue(serializer.is_valid(), serializer.errors)
    updated = serializer.save()
    self.assertEqual(updated.child_name, "Renamed")
    self.assertEqual(updated.mqtt_password, "stored-secret")

  def test_create_remote_still_requires_password(self):
    serializer = ChildSceneSerializer(data=self._remote_payload(
        remote_child_id=str(uuid4()), child_name="New remote"))
    self.assertFalse(serializer.is_valid())
    self.assertIn("mqtt_password", serializer.errors)

  def test_switching_to_remote_requires_password(self):
    local_child = Scene.objects.create(name="local-child")
    local_link = ChildScene.objects.create(
        parent=self.parent, child=local_child, child_type="local")
    serializer = ChildSceneSerializer(
        local_link,
        data=self._remote_payload(remote_child_id=str(uuid4())),
        partial=True,
    )
    self.assertFalse(serializer.is_valid())
    self.assertIn("mqtt_password", serializer.errors)


@override_settings(ENABLE_MLOPS_FLOW=False)
class SensorIdMlopsGateTests(TestCase):
  """CamSerializer.validate_sensor_id mirrors CamUpdateForm's MLOps gate."""

  def setUp(self):
    with patch("manager.models.sendUpdateCommand"):
      self.camera = Cam.objects.create(sensor_id="plain-cam", name="Plain")

  def test_legacy_mqtt_special_ids_allowed_when_disabled(self):
    for sensor_id in ("legacy/cam", "legacy+cam", "legacy#cam"):
      with self.subTest(sensor_id=sensor_id):
        serializer = CamSerializer(
            self.camera,
            data={"name": self.camera.name, "sensor_id": sensor_id},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

  @override_settings(ENABLE_MLOPS_FLOW=True)
  def test_legacy_mqtt_special_ids_rejected_when_enabled(self):
    serializer = CamSerializer(
        self.camera,
        data={"name": self.camera.name, "sensor_id": "legacy/cam"},
        partial=True,
    )
    self.assertFalse(serializer.is_valid())
    self.assertIn("sensor_id", serializer.errors)


class GeospatialBootstrapKeyTests(TestCase):
  """Home and scene-detail bootstraps expose Map API keys for SPA shells."""

  @override_settings(GOOGLE_MAPS_API_KEY="gmaps-test", MAPBOX_API_KEY="mapbox-test")
  def test_home_bootstrap_includes_map_keys(self):
    user = get_user_model().objects.create_user(username="home-user")
    # Non-empty scene list exercises detailUrl / detail3dUrl reverses.
    Scene.objects.create(name="home-map-keys")
    request = RequestFactory().get("/")
    request.user = user
    payload = build_scenes_home_bootstrap(request)
    self.assertEqual(payload["googleMapsApiKey"], "gmaps-test")
    self.assertEqual(payload["mapboxApiKey"], "mapbox-test")
    self.assertEqual(len(payload["scenes"]), 1)

  @override_settings(GOOGLE_MAPS_API_KEY="gmaps-test", MAPBOX_API_KEY="mapbox-test")
  def test_scene_detail_bootstrap_includes_map_keys(self):
    user = get_user_model().objects.create_user(username="scene-user")
    scene = Scene.objects.create(name="map-keys-scene")
    request = RequestFactory().get(f"/{scene.id}/")
    request.user = user
    payload = build_scene_detail_bootstrap(request, scene.id)
    self.assertEqual(payload["googleMapsApiKey"], "gmaps-test")
    self.assertEqual(payload["mapboxApiKey"], "mapbox-test")

  @override_settings(GOOGLE_MAPS_API_KEY="gmaps-test", MAPBOX_API_KEY="mapbox-test")
  def test_ui_bootstrap_resolve_scene_includes_map_keys(self):
    user = get_user_model().objects.create_user(username="api-user")
    scene = Scene.objects.create(name="map-keys-api")
    request = RequestFactory().get("/api/v1/ui-bootstrap/")
    request.user = user
    payload = resolve_ui_bootstrap(request, "scene", str(scene.id))
    self.assertEqual(payload["googleMapsApiKey"], "gmaps-test")
    self.assertEqual(payload["mapboxApiKey"], "mapbox-test")

  def test_scene_serializer_children_forward_context(self):
    parent = Scene.objects.create(name="ctx-parent")
    child = Scene.objects.create(name="ctx-child")
    ChildScene.objects.create(parent=parent, child=child, child_type="local")
    request = MagicMock()
    request.user = SimpleNamespace(is_superuser=True)
    serializer = SceneSerializer(parent, context={"request": request})
    # Exercise get_children; nested serializers must accept the same context.
    children = serializer.data["children"]
    self.assertEqual(len(children), 1)
    self.assertEqual(children[0]["name"], "ctx-child")
