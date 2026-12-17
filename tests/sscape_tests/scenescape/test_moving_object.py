# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import base64
import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from controller.moving_object import (
  ChainData,
  Chronoloc,
  MovingObject,
  SPEED_THRESHOLD_OFF,
  SPEED_THRESHOLD_ON,
  decodeReIDEmbeddingVector,
)
from scene_common.geometry import Point, Rectangle


def _camera():
  return SimpleNamespace(cameraID='cam-1')


def _base_info(*, object_id='obj-1', metadata=None, rotation=None, translation=None):
  info = {
    'id': object_id,
    'category': 'person',
    'confidence': 0.9,
    'bounding_box': {'x': 0.1, 'y': 0.2, 'width': 0.3, 'height': 0.4}
  }
  if metadata is not None:
    info['metadata'] = metadata
  if rotation is not None:
    info['rotation'] = rotation
  if translation is not None:
    info['translation'] = translation
  return info


class TestChainData:
  def test_chain_data_defaults_include_sensor_maps(self):
    chain_data = ChainData(regions={}, publishedLocations=[], persist={})

    assert chain_data.active_sensors == set()
    assert chain_data.env_sensor_state == {}
    assert chain_data.attr_sensor_events == {}


class TestMovingObject:
  def test_normalized_depth_box_matches_pixel_box_off_axis(self):
    from scene_common.transform import CameraIntrinsics, CameraPose
    intrinsics = CameraIntrinsics({'fx': 100.0, 'fy': 100.0, 'cx': 100.0, 'cy': 100.0})
    pose = CameraPose({'translation': [0.0, 0.0, 1.0],
                      'rotation': [0.5, -0.5, 0.5, -0.5], 'scale': [1, 1, 1]}, intrinsics)
    camera = SimpleNamespace(cameraID='cam-1', pose=pose)
    normalized = {**_base_info(), 'distance': 2.0}
    pixels = {**normalized, 'bounding_box_px': {
      'x': 110.0, 'y': 120.0, 'width': 30.0, 'height': 40.0,
    }}
    pixels.pop('bounding_box')
    expected = MovingObject(pixels, 1.0, camera)
    actual = MovingObject(normalized, 1.0, camera)
    assert actual.boundingBox.origin.asNumpyCartesian == pytest.approx([0.2, 0.4, 2.0])
    assert actual.boundingBox.opposite.asNumpyCartesian == pytest.approx([0.8, 1.2, 2.0])
    assert actual.sceneLoc.asNumpyCartesian == pytest.approx(expected.sceneLoc.asNumpyCartesian)
    assert actual.size == pytest.approx(expected.size)

  def test_three_dimensional_depth_box_is_not_scaled_again(self):
    info = {**_base_info(), 'distance': 2.0,
            'bounding_box': {'x': 1.0, 'y': 2.0, 'z': 3.0, 'width': 0.5, 'height': 0.8}}
    obj = MovingObject(info, 1.0, _camera())
    assert obj.boundingBox.origin.asNumpyCartesian == pytest.approx([1.0, 2.0, 3.0])

  def test_metric_distance_is_used_to_project_two_dimensional_boxes(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    projected = Rectangle({'x': 1.0, 'y': 2.0, 'width': 0.3, 'height': 0.4})
    intrinsics = SimpleNamespace(
      mapPixelToNormalizedImagePlane=Mock(return_value=projected),
      intrinsics=np.eye(3),
      distortion=np.zeros(5),
    )
    camera = SimpleNamespace(
      pose=SimpleNamespace(intrinsics=intrinsics),
    )
    info = _base_info()
    info.pop('bounding_box')
    info['bounding_box_px'] = {'x': 10, 'y': 20, 'width': 30, 'height': 40}
    info['distance'] = 2.5

    obj = MovingObject(info, when, camera)

    intrinsics.mapPixelToNormalizedImagePlane.assert_called_once_with(
      obj.boundingBoxPixels, 2.5)
    assert obj.metric_distance == 2.5
    assert 'distance' not in obj.info

  def test_metric_distance_places_cuboid_half_width_behind_box_centre(self):
    from scene_common.transform import CameraIntrinsics, CameraPose
    when = datetime.datetime.now(datetime.timezone.utc)
    intrinsics = CameraIntrinsics({'fx': 100.0, 'fy': 100.0, 'cx': 100.0, 'cy': 100.0})
    # Camera at origin looking down scene +x; optical z -> +x, optical x -> -y, optical y -> -z.
    pose = CameraPose({'translation': [0.0, 0.0, 1.0],
                       'rotation': [0.5, -0.5, 0.5, -0.5],
                       'scale': [1.0, 1.0, 1.0]}, intrinsics)
    camera = SimpleNamespace(cameraID='cam-1', pose=pose)
    info = _base_info()
    info.pop('bounding_box')
    # 40x60 px box centred on the principal point, 2 m from the sensor plane.
    info['bounding_box_px'] = {'x': 80.0, 'y': 70.0, 'width': 40.0, 'height': 60.0}
    info['distance'] = 2.0

    obj = MovingObject(info, when, camera)
    loc = obj.sceneLoc

    assert obj.size == pytest.approx([0.8, 0.8, 1.2])
    # Box centre at 2 m along the ray, pushed back by half the width (0.4 m),
    # then dropped by half the height so the location is the bottom centre.
    assert loc.x == pytest.approx(2.4)
    assert loc.y == pytest.approx(0.0, abs=1e-9)
    assert loc.z == pytest.approx(1.0 - 0.6)

  @pytest.mark.parametrize("scale", [[2, 2, 2], [2, 3, 4]])
  @pytest.mark.parametrize("yaw", [0, 37])
  @pytest.mark.parametrize("prior", [None, [0.5, 0.5, 1.7]])
  def test_depth_box_world_dimensions_and_offsets(self, scale, yaw, prior):
    from scipy.spatial.transform import Rotation
    from scene_common.transform import CameraIntrinsics, CameraPose
    optical_rotation = Rotation.from_quat([0.5, -0.5, 0.5, -0.5])
    rotation = Rotation.from_euler('z', yaw, degrees=True) * optical_rotation
    pose = CameraPose({'translation': [10, 20, 3], 'rotation': rotation.as_quat().tolist(),
                      'scale': scale},
                     CameraIntrinsics({'fx': 100, 'fy': 100, 'cx': 100, 'cy': 100}))
    camera = SimpleNamespace(cameraID='cam-1', pose=pose)
    obj = MovingObject({
      'id': 'box', 'category': 'person', 'distance': 2,
      'bounding_box_px': {'x': 80, 'y': 70, 'width': 40, 'height': 60},
    }, 1, camera)
    obj.size = prior
    loc = obj.sceneLoc
    expected_size = prior or [0.8 * scale[0], 0.8 * scale[2], 1.2 * scale[1]]
    assert obj.size == pytest.approx(expected_size)
    assert obj.bbMeters.width == pytest.approx(0.8 * scale[0])
    assert obj.bbMeters.height == pytest.approx(1.2 * scale[1])
    camera_center = Point([0.0, 0.0, 2.0])
    assert camera_center.is3D
    center = pose.cameraPointToWorldPoint(camera_center).asNumpyCartesian
    ray = center - np.array([10, 20, 3])
    expected = center + ray / np.linalg.norm(ray) * np.mean(expected_size[:2]) / 2
    expected[2] -= expected_size[2] / 2
    assert loc.asNumpyCartesian == pytest.approx(expected)

  @pytest.mark.parametrize("distance", [None, 2.0])
  def test_three_dimensional_box_is_not_offset(self, distance):
    from scene_common.transform import CameraIntrinsics, CameraPose
    when = datetime.datetime.now(datetime.timezone.utc)
    intrinsics = CameraIntrinsics({'fx': 100.0, 'fy': 100.0, 'cx': 100.0, 'cy': 100.0})
    pose = CameraPose({'translation': [0.0, 0.0, 1.0],
                       'rotation': [0.5, -0.5, 0.5, -0.5],
                       'scale': [1.0, 1.0, 1.0]}, intrinsics)
    camera = SimpleNamespace(cameraID='cam-1', pose=pose)
    info = _base_info()
    info['bounding_box'] = {'x': -0.2, 'y': -0.3, 'z': 2.0, 'width': 0.4, 'height': 0.6}
    if distance is not None:
      info['distance'] = distance

    obj = MovingObject(info, when, camera)
    obj.size = [0.5, 0.5, 1.7]
    loc = obj.sceneLoc

    # Same as main: bottom centre of the box at the box's own depth, no
    # half-extent push and no vertical size offset.
    bottom_centre = Point(0.0, 0.3, 2.0)
    assert obj.camLoc.x == pytest.approx(bottom_centre.x)
    assert obj.camLoc.y == pytest.approx(bottom_centre.y)
    assert obj.camLoc.z == pytest.approx(bottom_centre.z)
    expected = pose.cameraPointToWorldPoint(bottom_centre)
    assert loc.x == pytest.approx(expected.x)
    assert loc.y == pytest.approx(expected.y)
    assert loc.z == pytest.approx(expected.z)

  @pytest.mark.parametrize("distance", [None, -1, 0, "invalid", float("nan"), float("inf")])
  def test_invalid_2d_distance_is_ignored(self, distance):
    from scene_common.transform import CameraIntrinsics, CameraPose
    pose = CameraPose({'translation': [0, 0, 1],
                      'rotation': [0.5, -0.5, 0.5, -0.5], 'scale': [1, 1, 1]},
                     CameraIntrinsics({'fx': 100, 'fy': 100, 'cx': 100, 'cy': 100}))
    camera = SimpleNamespace(cameraID='cam-1', pose=pose)
    info = {**_base_info(), 'distance': distance}
    baseline = MovingObject(_base_info(), 1, camera)
    obj = MovingObject(info, 1, camera)
    assert obj.metric_distance is None
    assert not obj.depth_expanded_box
    assert 'distance' not in obj.info
    assert obj.sceneLoc.asNumpyCartesian == pytest.approx(baseline.sceneLoc.asNumpyCartesian)

  @pytest.mark.parametrize("box_key", ["bounding_box", "bounding_box_px"])
  @pytest.mark.parametrize("distance", [9, -1, "invalid", None])
  def test_native_3d_distance_does_not_change_projected_size(self, box_key, distance):
    from scene_common.transform import CameraIntrinsics, CameraPose
    pose = CameraPose({'translation': [0, 0, 1],
                      'rotation': [0.5, -0.5, 0.5, -0.5], 'scale': [1, 1, 1]},
                     CameraIntrinsics({'fx': 100, 'fy': 100, 'cx': 100, 'cy': 100}))
    camera = SimpleNamespace(cameraID='cam-1', pose=pose)
    info = {**_base_info(), box_key: {
      'x': -0.2, 'y': -0.3, 'z': 2, 'width': 0.4, 'height': 0.6}}
    if box_key == 'bounding_box_px':
      info.pop('bounding_box')
    baseline = MovingObject(info, 1, camera)
    with_distance = MovingObject({**info, 'distance': distance}, 1, camera)
    assert with_distance.sceneLoc.asNumpyCartesian == pytest.approx(baseline.sceneLoc.asNumpyCartesian)
    assert with_distance.size == pytest.approx(baseline.size)
    assert not with_distance.depth_expanded_box
    assert with_distance.metric_distance is None

  def test_metric_distance_keeps_library_size_prior(self):
    from scene_common.transform import CameraIntrinsics, CameraPose
    when = datetime.datetime.now(datetime.timezone.utc)
    intrinsics = CameraIntrinsics({'fx': 100.0, 'fy': 100.0, 'cx': 100.0, 'cy': 100.0})
    pose = CameraPose({'translation': [0.0, 0.0, 1.0],
                       'rotation': [0.5, -0.5, 0.5, -0.5],
                       'scale': [1.0, 1.0, 1.0]}, intrinsics)
    camera = SimpleNamespace(cameraID='cam-1', pose=pose)
    info = _base_info()
    info.pop('bounding_box')
    info['bounding_box_px'] = {'x': 80.0, 'y': 70.0, 'width': 40.0, 'height': 60.0}
    info['distance'] = 2.0

    obj = MovingObject(info, when, camera)
    obj.size = [0.5, 0.5, 1.7]
    loc = obj.sceneLoc

    assert obj.size == [0.5, 0.5, 1.7]
    assert loc.x == pytest.approx(2.25)
    assert loc.z == pytest.approx(1.0 - 0.85)

  def test_init_extracts_reid_and_keeps_metadata(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    metadata = {
      'age': 'adult',
      'reid': {'embedding_vector': [0.1, 0.2], 'model_name': 'reid-v1'}
    }

    obj = MovingObject(_base_info(metadata=metadata), when, _camera())

    assert obj.metadata['age'] == 'adult'
    assert obj.reid['model_name'] == 'reid-v1'
    assert np.allclose(obj.reid['embedding_vector'], np.array([[0.1, 0.2]], dtype=np.float32))
    assert 'metadata' not in obj.info

  def test_init_keeps_reid_provenance_separate_from_the_embedding(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    provenance = {'origin_scene_id': 'scene-child', 'origin_camera_id': 'cam-9',
                  'quality_vetted': True}
    metadata = {
      'reid': {'embedding_vector': [0.1, 0.2], 'model_name': 'reid-v1',
               'provenance': provenance}
    }

    obj = MovingObject(_base_info(metadata=metadata), when, _camera())

    assert obj.reid_provenance == provenance
    assert 'provenance' not in obj.reid

  def test_init_leaves_reid_provenance_unset_for_local_detections(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    metadata = {'reid': {'embedding_vector': [0.1, 0.2], 'model_name': 'reid-v1'}}

    obj = MovingObject(_base_info(metadata=metadata), when, _camera())

    assert obj.reid_provenance is None

  def test_init_decodes_base64_reid_vector_with_runtime_length(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    vector = np.arange(192, dtype=np.float32)
    encoded = base64.b64encode(vector.tobytes()).decode('utf-8')
    metadata = {
      'reid': {
        'embedding_vector': encoded,
        'embedding_dimensions': 192,
        'model_name': 'reid-v2'
      }
    }

    obj = MovingObject(_base_info(metadata=metadata), when, _camera())

    assert obj.reid['model_name'] == 'reid-v2'
    assert obj.reid['embedding_dimensions'] == 192
    assert obj.reid['embedding_vector'].shape == (1, 192)
    assert np.allclose(obj.reid['embedding_vector'], vector.reshape(1, -1))

  def test_dump_and_load_round_trip_reid_with_embedding_dimensions(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    obj = MovingObject(_base_info(metadata={'age': 'adult'}), when, _camera())
    obj.gid = 'gid-1'
    obj.reid = {
      'embedding_vector': np.arange(64, dtype=np.float32).reshape(1, -1),
      'model_name': 'reid-v3'
    }
    obj.location = [Chronoloc(Point(1.0, 2.0, 3.0), when, obj.boundingBox)]
    obj.vectors = [SimpleNamespace(camera=_camera(), point=Point(1.0, 2.0, 3.0), last_seen=when)]

    dumped = obj.dump()

    assert dumped['reid']['embedding_dimensions'] == 64
    assert isinstance(dumped['reid']['embedding_vector'], str)

    loaded = MovingObject(_base_info(object_id='obj-2'), when, _camera())
    loaded.load(dumped, SimpleNamespace(cameras={'cam-1': _camera()}))

    assert loaded.reid['model_name'] == 'reid-v3'
    assert loaded.reid['embedding_dimensions'] == 64
    assert loaded.reid['embedding_vector'].shape == (1, 64)
    assert np.allclose(loaded.reid['embedding_vector'], obj.reid['embedding_vector'])

  def test_set_persistent_attributes_stores_full_and_partial_values(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    obj = MovingObject(_base_info(), when, _camera())
    info = {
      'color': [{'value': 'red', 'model_name': 'palette-v1', 'confidence': 0.88}],
      'license': {'plate': 'ABC123', 'state': 'CA', 'country': 'US'}
    }

    obj.setPersistentAttributes(info, ['color', {'license': 'plate,state'}])

    assert obj.chain_data.persist['color']['value'] == 'red'
    assert obj.chain_data.persist['color']['model_name'] == 'palette-v1'
    assert obj.chain_data.persist['license']['plate'] == 'ABC123'
    assert obj.chain_data.persist['license']['state'] == 'CA'
    assert 'country' not in obj.chain_data.persist['license']

  def test_create_object_persists_metadata_license_plate_not_top_level(self):
    from controller.tracking import Tracking

    when = datetime.datetime.now(datetime.timezone.utc)
    persist = [{'license_plate': 'text'}]

    meta = _base_info(
      object_id='car-meta',
      metadata={'license_plate': {
        'label': 'META456', 'model_name': 'test-ocr', 'confidence': 0.8, 'text': 'META456'}})
    meta['category'] = 'car'
    meta_obj = Tracking.createObject('car', meta, when, _camera(), persist)
    assert meta_obj.chain_data.persist['license_plate'] == {'text': 'META456'}

    top_level = _base_info(object_id='car-top')
    top_level['category'] = 'car'
    top_level['license_plate'] = [
      {'bounding_box_px': {'x': 1, 'y': 2, 'width': 3, 'height': 4},
       'confidence': 0.9, 'text': 'TOP123'}]
    top_obj = Tracking.createObject('car', top_level, when, _camera(), persist)
    assert 'license_plate' not in (top_obj.chain_data.persist or {})

  def test_set_previous_merges_persistent_data_and_carries_chain_fields(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    bounds = Rectangle({'x': 0.0, 'y': 0.0, 'width': 1.0, 'height': 1.0})

    current_obj = MovingObject(_base_info(object_id='obj-current'), when, _camera())
    current_obj.location = [Chronoloc(Point(1.0, 1.0, 0.0), when, bounds)]
    current_obj.chain_data = ChainData(
      regions={},
      publishedLocations=[Point(0.0, 0.0, 0.0)],
      persist={'attr': {'a': None, 'b': 'new'}}
    )

    previous_obj = MovingObject(_base_info(object_id='obj-prev'), when, _camera())
    previous_obj.location = [Chronoloc(Point(2.0, 2.0, 0.0), when, bounds)]
    previous_obj.chain_data = ChainData(
      regions={},
      publishedLocations=[Point(0.0, 0.0, 0.0)],
      persist={'attr': {'a': 'old', 'b': 'old-b'}}
    )
    previous_obj.gid = 'gid-1'
    previous_obj.first_seen = when
    previous_obj.frameCount = 3
    previous_obj.rotation = [0.0, 0.0, 1.0, 0.0]
    current_obj.rotation_from_velocity = True

    current_obj.setPrevious(previous_obj)

    assert current_obj.gid == 'gid-1'
    assert current_obj.frameCount == 4
    assert current_obj.first_seen == when
    assert len(current_obj.location) == 2
    assert current_obj.rotation == previous_obj.rotation
    assert current_obj.rotation is not previous_obj.rotation
    assert current_obj.chain_data.persist['attr']['a'] == 'old'
    assert current_obj.chain_data.persist['attr']['b'] == 'old-b'

  def test_set_previous_preserves_detector_rotation_when_velocity_rotation_enabled(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    bounds = Rectangle({'x': 0.0, 'y': 0.0, 'width': 1.0, 'height': 1.0})
    detector_rotation = [0.0, 0.0, 0.707, 0.707]

    current_obj = MovingObject(
      _base_info(object_id='obj-current', rotation=detector_rotation), when, _camera()
    )
    current_obj.location = [Chronoloc(Point(1.0, 1.0, 0.0), when, bounds)]
    current_obj.rotation = detector_rotation
    current_obj.rotation_from_velocity = True

    previous_obj = MovingObject(_base_info(object_id='obj-prev'), when, _camera())
    previous_obj.location = [Chronoloc(Point(2.0, 2.0, 0.0), when, bounds)]
    previous_obj.setGID('gid-1')
    previous_obj.rotation = [0.0, 0.0, 1.0, 0.0]

    current_obj.setPrevious(previous_obj)

    assert current_obj.rotation_from_velocity
    assert current_obj.has_detection_rotation
    assert current_obj.rotation == detector_rotation

  def test_has_measured_z_from_detection_translation(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    with_translation = MovingObject(
      _base_info(translation=[1.0, 2.0, 0.5]), when, _camera())
    without_translation = MovingObject(_base_info(), when, _camera())

    assert with_translation.has_measured_z
    assert not without_translation.has_measured_z

  def test_has_measured_z_false_for_pixel_bbox_only(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    projected = Rectangle({'x': 1.0, 'y': 2.0, 'width': 0.3, 'height': 0.4})
    intrinsics = SimpleNamespace(
      mapPixelToNormalizedImagePlane=Mock(return_value=projected),
      intrinsics=np.eye(3),
      distortion=np.zeros(5),
    )
    camera = SimpleNamespace(pose=SimpleNamespace(intrinsics=intrinsics))
    info = _base_info()
    info.pop('bounding_box')
    info['bounding_box_px'] = {'x': 10, 'y': 20, 'width': 30, 'height': 40}
    obj = MovingObject(info, when, camera)
    assert not obj.has_measured_z

  def test_has_measured_z_false_with_metric_distance_without_translation(self):
    """Depth expands the box but is not a measured-z translation for association."""
    when = datetime.datetime.now(datetime.timezone.utc)
    projected = Rectangle({'x': 1.0, 'y': 2.0, 'width': 0.3, 'height': 0.4})
    intrinsics = SimpleNamespace(
      mapPixelToNormalizedImagePlane=Mock(return_value=projected),
      intrinsics=np.eye(3),
      distortion=np.zeros(5),
    )
    camera = SimpleNamespace(pose=SimpleNamespace(intrinsics=intrinsics))
    info = _base_info()
    info.pop('bounding_box')
    info['bounding_box_px'] = {'x': 10, 'y': 20, 'width': 30, 'height': 40}
    info['distance'] = 2.5

    obj = MovingObject(info, when, camera)

    assert obj.metric_distance == 2.5
    assert not obj.has_measured_z

  def test_has_measured_z_true_for_planar_world_translation(self):
    """Child-scene / external ground points carry translation; key presence marks measured z today."""
    when = datetime.datetime.now(datetime.timezone.utc)
    ground = MovingObject(_base_info(translation=[3.0, 4.0, 0.0]), when, _camera())
    assert ground.has_measured_z

  def test_infer_rotation_from_velocity_preserves_detector_rotation(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    detector_rotation = [0.0, 0.0, 0.707, 0.707]
    obj = MovingObject(_base_info(rotation=detector_rotation), when, _camera())
    obj.rotation = detector_rotation
    obj.rotation_from_velocity = True
    obj.velocity = Point(SPEED_THRESHOLD_ON + 0.01, 0.0, 0.0)

    with patch('controller.moving_object.rotationToTarget') as mock_rotation_to_target:
      obj.inferRotationFromVelocity()

    mock_rotation_to_target.assert_not_called()
    assert not obj._rotation_from_velocity_active
    assert obj.rotation == detector_rotation

  def test_infer_rotation_from_velocity_applies_quaternion_above_threshold(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    obj = MovingObject(_base_info(), when, _camera())
    obj.rotation_from_velocity = True
    obj.velocity = Point(SPEED_THRESHOLD_ON + 0.01, 0.0, 0.0)

    with patch('controller.moving_object.rotationToTarget') as mock_rotation_to_target:
      mock_rotation_to_target.return_value = SimpleNamespace(
        as_quat=lambda: np.array([0.0, 0.0, 0.0, 1.0])
      )

      obj.inferRotationFromVelocity()

    mock_rotation_to_target.assert_called_once()
    assert obj.rotation == [0.0, 0.0, 0.0, 1.0]

  def test_infer_rotation_from_velocity_skips_when_speed_below_threshold(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    obj = MovingObject(_base_info(), when, _camera())
    obj.rotation_from_velocity = True
    obj.velocity = Point(SPEED_THRESHOLD_OFF / 2.0, 0.0, 0.0)
    original_rotation = list(obj.rotation)

    with patch('controller.moving_object.rotationToTarget') as mock_rotation_to_target:
      obj.inferRotationFromVelocity()

    mock_rotation_to_target.assert_not_called()
    assert obj.rotation == original_rotation

  def test_infer_rotation_from_velocity_hysteresis_stays_off_between_thresholds_when_inactive(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    obj = MovingObject(_base_info(), when, _camera())
    obj.rotation_from_velocity = True
    obj.velocity = Point((SPEED_THRESHOLD_ON + SPEED_THRESHOLD_OFF) / 2.0, 0.0, 0.0)
    original_rotation = list(obj.rotation)

    with patch('controller.moving_object.rotationToTarget') as mock_rotation_to_target:
      obj.inferRotationFromVelocity()

    mock_rotation_to_target.assert_not_called()
    assert obj.rotation == original_rotation
    assert not bool(obj._rotation_from_velocity_active)

  def test_infer_rotation_from_velocity_hysteresis_uses_off_threshold_when_active(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    obj = MovingObject(_base_info(), when, _camera())
    obj.rotation_from_velocity = True

    with patch('controller.moving_object.rotationToTarget') as mock_rotation_to_target:
      mock_rotation_to_target.return_value = SimpleNamespace(
        as_quat=lambda: np.array([0.0, 0.0, 0.0, 1.0])
      )

      obj.velocity = Point(SPEED_THRESHOLD_ON + 0.01, 0.0, 0.0)
      obj.inferRotationFromVelocity()

      obj.velocity = Point((SPEED_THRESHOLD_ON + SPEED_THRESHOLD_OFF) / 2.0, 0.0, 0.0)
      obj.inferRotationFromVelocity()

    assert mock_rotation_to_target.call_count == 2
    assert bool(obj._rotation_from_velocity_active)

  def test_infer_rotation_from_velocity_hysteresis_disables_below_off_threshold(self):
    when = datetime.datetime.now(datetime.timezone.utc)
    obj = MovingObject(_base_info(), when, _camera())
    obj.rotation_from_velocity = True

    with patch('controller.moving_object.rotationToTarget') as mock_rotation_to_target:
      mock_rotation_to_target.return_value = SimpleNamespace(
        as_quat=lambda: np.array([0.0, 0.0, 0.0, 1.0])
      )

      obj.velocity = Point(SPEED_THRESHOLD_ON + 0.01, 0.0, 0.0)
      obj.inferRotationFromVelocity()

      obj.velocity = Point(SPEED_THRESHOLD_OFF / 2.0, 0.0, 0.0)
      obj.inferRotationFromVelocity()

    assert mock_rotation_to_target.call_count == 1
    assert not bool(obj._rotation_from_velocity_active)


class TestDecodeReIDEmbeddingVector:
  """Tests for decodeReIDEmbeddingVector validation and normalization."""

  def test_list_without_dimensions_normalizes_to_2d_array(self):
    result = decodeReIDEmbeddingVector([0.1, 0.2, 0.3])
    assert isinstance(result, np.ndarray)
    assert result.shape == (1, 3)
    assert result.dtype == np.float32

  def test_ndarray_without_dimensions_normalizes_to_2d_array(self):
    vec = np.arange(128, dtype=np.float32)
    result = decodeReIDEmbeddingVector(vec)
    assert result.shape == (1, 128)

  def test_list_with_matching_dimensions_succeeds(self):
    vec = list(range(256))
    result = decodeReIDEmbeddingVector(vec, dimensions=256)
    assert result.shape == (1, 256)

  def test_ndarray_with_matching_dimensions_succeeds(self):
    vec = np.zeros(256, dtype=np.float32)
    result = decodeReIDEmbeddingVector(vec, dimensions=256)
    assert result.shape == (1, 256)

  def test_list_with_mismatched_dimensions_raises(self):
    import pytest
    with pytest.raises(ValueError, match="128 elements, expected 256"):
      decodeReIDEmbeddingVector(list(range(128)), dimensions=256)

  def test_ndarray_with_mismatched_dimensions_raises(self):
    import pytest
    vec = np.zeros(64, dtype=np.float32)
    with pytest.raises(ValueError, match="64 elements, expected 128"):
      decodeReIDEmbeddingVector(vec, dimensions=128)

  def test_2d_ndarray_is_flattened_before_dimension_check(self):
    vec = np.ones((4, 64), dtype=np.float32)
    # 4*64 = 256 elements; should pass with dimensions=256
    result = decodeReIDEmbeddingVector(vec, dimensions=256)
    assert result.shape == (1, 256)

  def test_2d_ndarray_mismatch_after_flatten_raises(self):
    import pytest
    vec = np.ones((2, 64), dtype=np.float32)  # 128 elements
    with pytest.raises(ValueError, match="128 elements, expected 256"):
      decodeReIDEmbeddingVector(vec, dimensions=256)

  def test_invalid_base64_string_raises(self):
    import pytest, binascii
    # Characters outside the base64 alphabet (e.g. '!') are rejected when validate=True
    with pytest.raises(binascii.Error):
      decodeReIDEmbeddingVector("not!valid==base64")

  def test_invalid_base64_propagates_through_decode_reid_vector(self):
    """Verify _decodeReIDVector catches binascii.Error from invalid base64 and sets embedding_vector to None."""
    import datetime
    when = datetime.datetime.now(datetime.timezone.utc)
    from types import SimpleNamespace
    camera = SimpleNamespace(cameraID='cam-1')
    info = {
      'id': 'obj-1',
      'category': 'person',
      'confidence': 0.9,
      'bounding_box': {'x': 0.1, 'y': 0.2, 'width': 0.3, 'height': 0.4},
      'metadata': {
        'reid': {
          'embedding_vector': 'not!valid==base64',
          'model_name': 'test-model',
        }
      }
    }
    obj = MovingObject(info, when, camera)
    assert obj.reid.get('embedding_vector') is None
