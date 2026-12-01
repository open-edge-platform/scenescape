#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import os
import queue
import tempfile
import struct
import threading
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import orjson
import pytest

import robot_vision as rv
from controller.child_scene_controller import ChildSceneController
from controller.external_source import IdentityClaimRegistry
from controller.scene_controller import (FAILURE_RATE_LIMIT_WINDOW_S, RateLimiter,
                                         SceneController)
from scene_common.mqtt import PubSub


CONTROLLER_CONFIG_DIR = Path(__file__).resolve().parents[3] / 'controller' / 'config'
LEGACY_ASSOCIATION = {'method': 'euclidean', 'gate_probability': 0.99, 'max_radius_m': None}


def _set_failure_log_limiter(controller):
  """SceneController.__new__ skips __init__, so install the failure log limiter."""
  controller._failure_log_limiter = RateLimiter(FAILURE_RATE_LIMIT_WINDOW_S)
  return controller


class TestSceneControllerInitialization:
  """Constructor setup that must happen before the MQTT loop starts."""

  def test_connects_pubsub_to_configured_broker(self):
    with (
      patch('controller.scene_controller.PubSub') as pubsub_class,
      patch('controller.scene_controller.SchemaValidation'),
      patch('controller.scene_controller.CacheManager'),
      patch('controller.scene_controller.ExternalSourcePoseCache'),
      patch('controller.scene_controller.IdentityClaimRegistry'),
      patch('controller.scene_controller.threading.Thread'),
    ):
      SceneController(
        False, False, 30, 'broker.example', None, 'https://manager/api',
        None, None, None, 'ntp.example', None, 'schema.json', 'regulated', None)

    pubsub_class.return_value.connect.assert_called_once_with()


class TestSceneControllerExtractTrackerConfigAssociation:
  """Association block parsing from tracker-config.json."""

  @pytest.mark.parametrize('config_file, expected', [
    ('tracker-config.json', LEGACY_ASSOCIATION),
    ('tracker-config-immediate.json', LEGACY_ASSOCIATION),
    ('tracker-config-persist-attr.json', LEGACY_ASSOCIATION),
    ('tracker-config-mahalanobis.json',
     {'method': 'position_mahalanobis', 'gate_probability': 0.99, 'max_radius_m': 10.0}),
  ])
  def test_shipped_configs_select_the_association(self, config_file, expected):
    # The shipped configs keep the legacy Euclidean association on the objects' tracking_radius;
    # tracker-config-mahalanobis.json is the probabilistic alternative.
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}

    scene_controller.extractTrackerConfigData(str(CONTROLLER_CONFIG_DIR / config_file))

    assert scene_controller.tracker_config_data['association'] == expected

  @pytest.mark.parametrize('association', [
    {'method': 'bogus', 'gate_probability': 0.95, 'max_radius_m': 7.0},
    {'method': 'euclidian', 'max_radius_m': 3.0},
    {'method': [], 'max_radius_m': 3.0},
    {'method': {}},
    'euclidean',
    ['euclidean', 3.0],
  ])
  def test_extract_association_malformed_block_uses_default_block(self, tmp_path, association):
    # A malformed block (unknown method, not an object) is dropped as a whole: its other fields were meant for
    # another method, and keeping them mixes two configs.
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}
    config_path = tmp_path / 'tracker-config.json'
    config_path.write_text(json.dumps({
      'max_unreliable_time_s': 1.0,
      'non_measurement_time_dynamic_s': 0.8,
      'non_measurement_time_static_s': 1.6,
      'time_chunking_enabled': True,
      'time_chunking_rate_fps': 10,
      'association': association,
    }))

    with patch('controller.scene_controller.log') as log:
      scene_controller.extractTrackerConfigData(str(config_path))

    assert scene_controller.tracker_config_data['association'] == {
      'method': 'position_mahalanobis',
      'gate_probability': 0.99,
      'max_radius_m': 10.0,
    }
    log.error.assert_called_once()

  def test_extract_association_position_mahalanobis(self, tmp_path):
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}
    config_path = tmp_path / 'tracker-config.json'
    config_path.write_text(json.dumps({
      'max_unreliable_time_s': 1.0,
      'non_measurement_time_dynamic_s': 0.8,
      'non_measurement_time_static_s': 1.6,
      'association': {
        'method': 'position_mahalanobis',
        'gate_probability': 0.99,
        'max_radius_m': 10.0,
      },
    }))

    scene_controller.extractTrackerConfigData(str(config_path))

    association = scene_controller.tracker_config_data['association']
    assert association['method'] == 'position_mahalanobis'
    assert association['max_radius_m'] == pytest.approx(10.0)

  @pytest.mark.parametrize('max_radius_m, warnings', [(2.0, 1), (10.0, 0)])
  def test_extract_association_warns_once_on_tight_mahalanobis_ceiling(self, tmp_path, max_radius_m, warnings):
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}
    config_path = tmp_path / 'tracker-config.json'
    config_path.write_text(json.dumps({
      'max_unreliable_time_s': 1.0,
      'non_measurement_time_dynamic_s': 0.8,
      'non_measurement_time_static_s': 1.6,
      'association': {'method': 'position_mahalanobis', 'max_radius_m': max_radius_m},
    }))

    with patch('controller.ilabs_tracking.log') as log:
      scene_controller.extractTrackerConfigData(str(config_path))

    assert log.warning.call_count == warnings

  def test_extract_association_euclidean_without_max_radius_gates_on_tracking_radius(self, tmp_path):
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}
    config_path = tmp_path / 'tracker-config.json'
    config_path.write_text(json.dumps({
      'max_unreliable_time_s': 1.0,
      'non_measurement_time_dynamic_s': 0.8,
      'non_measurement_time_static_s': 1.6,
      'association': {'method': 'euclidean'},
    }))

    scene_controller.extractTrackerConfigData(str(config_path))

    association = scene_controller.tracker_config_data['association']
    assert association['method'] == 'euclidean'
    # The tracker gates on the objects' tracking_radius, as before the association block.
    assert association['max_radius_m'] is None


PRODUCTION_FILTER = {
  'process_noise': rv.tracking.PRODUCTION_PROCESS_NOISE,
  'base_measurement_noise': rv.tracking.PRODUCTION_MEASUREMENT_NOISE,
  'init_state_covariance': rv.tracking.PRODUCTION_INIT_STATE_COVARIANCE,
}


def _extract_tracker_config(tmp_path, extra):
  scene_controller = SceneController.__new__(SceneController)
  scene_controller.tracker_config_data = {}
  config_path = tmp_path / 'tracker-config.json'
  config_path.write_text(json.dumps({
    'max_unreliable_time_s': 1.0,
    'non_measurement_time_dynamic_s': 0.8,
    'non_measurement_time_static_s': 1.6,
    **extra,
  }))
  scene_controller.extractTrackerConfigData(str(config_path))
  return scene_controller.tracker_config_data


class TestSceneControllerExtractTrackerConfigFilter:
  """Top-level ``filter`` block (q, r, P0) of tracker-config.json."""

  @pytest.mark.parametrize('config_file', [
    'tracker-config.json', 'tracker-config-persist-attr.json',
  ])
  def test_shipped_configs_keep_the_production_constants(self, config_file):
    # The shipped configs have no filter block, so the constants are used as they are (bit for bit).
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}
    scene_controller.extractTrackerConfigData(str(CONTROLLER_CONFIG_DIR / config_file))
    filter_config = scene_controller.tracker_config_data['filter']
    assert filter_config == PRODUCTION_FILTER
    for key, constant in PRODUCTION_FILTER.items():
      assert struct.pack('<d', filter_config[key]) == struct.pack('<d', constant)

  def test_extract_filter_values(self, tmp_path):
    data = _extract_tracker_config(tmp_path, {
      'filter': {'process_noise': 2e-4, 'base_measurement_noise': 0.5, 'init_state_covariance': 16.0}})
    assert data['filter'] == {'process_noise': 2e-4, 'base_measurement_noise': 0.5, 'init_state_covariance': 16.0}

  def test_extract_filter_partial_block_fills_the_rest(self, tmp_path):
    data = _extract_tracker_config(tmp_path, {'filter': {'base_measurement_noise': 0.5}})
    assert data['filter'] == {**PRODUCTION_FILTER, 'base_measurement_noise': 0.5}

  @pytest.mark.parametrize('block', ['filter', [0.1], 3])
  def test_extract_filter_block_that_is_not_an_object_uses_defaults(self, tmp_path, block):
    with patch('controller.ilabs_tracking.log') as log:
      data = _extract_tracker_config(tmp_path, {'filter': block})
    assert data['filter'] == PRODUCTION_FILTER
    log.error.assert_called_once()

  @pytest.mark.parametrize('field', ['process_noise', 'base_measurement_noise', 'init_state_covariance'])
  @pytest.mark.parametrize('value', [0, -1.0, 'x', True, None, [], {}])
  def test_extract_filter_invalid_field_uses_its_default(self, tmp_path, field, value):
    block = {'process_noise': 2e-4, 'base_measurement_noise': 0.5, 'init_state_covariance': 16.0, field: value}
    with patch('controller.ilabs_tracking.log'):
      data = _extract_tracker_config(tmp_path, {'filter': block})
    expected = {'process_noise': 2e-4, 'base_measurement_noise': 0.5, 'init_state_covariance': 16.0}
    expected[field] = PRODUCTION_FILTER[field]
    assert data['filter'] == expected

  def test_extract_association_birth_cluster_radius(self, tmp_path):
    data = _extract_tracker_config(tmp_path, {
      'association': {'method': 'euclidean', 'birth_cluster_radius_m': 3.5}})
    assert data['association']['birth_cluster_radius_m'] == 3.5
    assert data['association']['max_radius_m'] is None


class TestSceneControllerExtractTrackerRate:
  """Unit tests for SceneController._extractTrackerRate."""

  def test_extract_tracker_rate_returns_default_when_missing(self):
    """Returns default fps when parameter is not present in config."""
    scene_controller = SceneController.__new__(SceneController)

    tracker_config = {}
    default_rate = 15

    result = scene_controller._extractTrackerRate(
      tracker_config,
      'effective_object_update_rate',
      default_rate,
    )

    assert result == default_rate

  @pytest.mark.parametrize(
    'raw_rate,expected_rate',
    [
      (30, 30),
      ('24', 24),
    ],
  )
  def test_extract_tracker_rate_returns_valid_integer_rates(self, raw_rate, expected_rate):
    """Returns parsed integer when config contains a valid rate."""
    scene_controller = SceneController.__new__(SceneController)
    tracker_config = {'effective_object_update_rate': raw_rate}

    result = scene_controller._extractTrackerRate(
      tracker_config,
      'effective_object_update_rate',
      15,
    )

    assert result == expected_rate

  def test_extract_tracker_rate_accepts_min_and_max_boundaries(self):
    """Accepts values equal to provided min/max boundaries."""
    scene_controller = SceneController.__new__(SceneController)

    min_config = {'effective_object_update_rate': 10}
    max_config = {'effective_object_update_rate': 30}

    min_result = scene_controller._extractTrackerRate(
      min_config,
      'effective_object_update_rate',
      15,
      min_rate=10,
    )
    max_result = scene_controller._extractTrackerRate(
      max_config,
      'effective_object_update_rate',
      15,
      max_rate=30,
    )

    assert min_result == 10
    assert max_result == 30

  @pytest.mark.parametrize(
    'raw_rate,min_rate,max_rate',
    [
      (0, None, None),
      ('abc', None, None),
      (5, 10, None),
      (45, None, 30),
    ],
  )
  def test_extract_tracker_rate_raises_for_invalid_values(
    self,
    raw_rate,
    min_rate,
    max_rate,
  ):
    """Raises ValueError for malformed or out-of-range rates."""
    scene_controller = SceneController.__new__(SceneController)
    tracker_config = {'effective_object_update_rate': raw_rate}

    with pytest.raises(ValueError, match='Invalid value for effective_object_update_rate'):
      scene_controller._extractTrackerRate(
        tracker_config,
        'effective_object_update_rate',
        30,
        min_rate=min_rate,
        max_rate=max_rate,
      )


class _BoolRaises:
  """Helper that raises during bool conversion to exercise exception path."""

  def __bool__(self):
    raise TypeError('cannot convert to bool')


class TestSceneControllerExtractTimeChunkingEnabled:
  """Unit tests for SceneController._extractTimeChunkingEnabled."""

  def test_extract_time_chunking_enabled_defaults_to_true_when_missing(self):
    """Sets time chunking to True when key is missing."""
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}

    scene_controller._extractTimeChunkingEnabled({})

    assert scene_controller.tracker_config_data['time_chunking_enabled'] is True

  @pytest.mark.parametrize(
    'raw_value,expected_value',
    [
      (True, True),
      (False, False),
      (1, True),
      (0, False),
    ],
  )
  def test_extract_time_chunking_enabled_sets_boolean_value(self, raw_value, expected_value):
    """Stores bool-converted value when key is present."""
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}

    scene_controller._extractTimeChunkingEnabled({'time_chunking_enabled': raw_value})

    assert scene_controller.tracker_config_data['time_chunking_enabled'] is expected_value

  def test_extract_time_chunking_enabled_raises_for_unboolable_value(self):
    """Raises ValueError when bool conversion fails."""
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.tracker_config_data = {}

    with pytest.raises(ValueError, match='Invalid value for time_chunking_enabled'):
      scene_controller._extractTimeChunkingEnabled({'time_chunking_enabled': _BoolRaises()})


class TestSceneControllerExtractReidConfigData:
  """Regression tests: extractReidConfigData must read and store all reid config fields."""

  def test_extracts_all_known_reid_config_fields(self):
    """All reid config keys are loaded into scene_controller.reid_config_data."""
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.reid_config_data = {}

    reid_config = {
      'feature_accumulation_threshold': 8,
      'similarity_metric': 'L2',
      'similarity_threshold': 55,
      'stale_feature_timeout_secs': 7.5,
      'stale_feature_check_interval_secs': 2.0,
      'minimum_bbox_area': 5000,
      'feature_slice_size': 10,
    }
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
      json.dump(reid_config, f)
      tmp_path = f.name

    try:
      scene_controller.extractReidConfigData(tmp_path)
    finally:
      os.unlink(tmp_path)

    assert scene_controller.reid_config_data == reid_config

  def test_extract_reid_config_data_raises_for_missing_file(self):
    """Missing REID config file propagates FileNotFoundError."""
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.reid_config_data = {}

    with pytest.raises(FileNotFoundError):
      scene_controller.extractReidConfigData('definitely-missing-reid-config.json')


class TestSceneControllerExtractPoseAdjustmentConfigData:
  """Regression tests for pose-adjustment config file loading."""

  def test_extracts_pose_adjustment_routes(self):
    """Pose adjustment route config file is loaded into scene_controller.pose_adjustment_config_data."""
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.pose_adjustment_config_data = {}

    pose_adjustment_config = {
      'person': ['pedestrian', 'human'],
    }
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
      json.dump(pose_adjustment_config, f)
      tmp_path = f.name

    try:
      scene_controller.extractPoseAdjustmentConfigData(tmp_path)
    finally:
      os.unlink(tmp_path)

    assert scene_controller.pose_adjustment_config_data == pose_adjustment_config

  def test_extract_pose_adjustment_config_data_raises_for_missing_file(self):
    """Missing pose-adjustment config file propagates FileNotFoundError."""
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.pose_adjustment_config_data = {}

    with pytest.raises(FileNotFoundError):
      scene_controller.extractPoseAdjustmentConfigData(
        'definitely-missing-pose-adjustment-config.json'
      )


class TestSceneDeserializeReidConfigPropagation:
  """Regression tests: Scene.deserialize must propagate reid_config_data to the tracker."""

  @patch('controller.scene.IntelLabsTracking')
  def test_deserialize_without_reid_config_key_gives_empty_dict(
    self, mock_tracking
  ):
    """Scene.deserialize with no reid_config_data key results in empty dict on the scene."""
    mock_tracker_instance = MagicMock()
    mock_tracking.return_value = mock_tracker_instance

    from controller.scene import Scene
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      scene_data = {
        'uid': 'test-uid-1',
        'name': 'test_scene',
        'map': None,
      }
      scene = Scene.deserialize(scene_data)

    assert scene.reid_config_data == {}

  @patch('controller.scene.TimeChunkedIntelLabsTracking')
  def test_deserialize_with_reid_config_stores_config_on_scene(
    self, mock_tracking
  ):
    """Scene deserialized with reid_config_data stores it on the scene object."""
    mock_tracking.return_value = MagicMock()

    from controller.scene import Scene
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      reid_config = {'feature_accumulation_threshold': 8, 'similarity_threshold': 55}
      scene_data = {
        'uid': 'test-uid-2',
        'name': 'test_scene',
        'map': None,
        'reid_config_data': reid_config,
        'tracker_config': [1.0, 2.0, 3.0, 15, True, 15, 5.0],
      }
      scene = Scene.deserialize(scene_data)

    assert scene.reid_config_data == reid_config

  @patch('controller.scene.IntelLabsTracking')
  def test_deserialize_with_pose_adjustment_config_stores_routing_on_scene(
    self, mock_tracking
  ):
    """Scene deserialized with pose adjustment config applies configured label routes."""
    mock_tracking.return_value = MagicMock()

    from controller.scene import Scene
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      scene_data = {
        'uid': 'test-uid-3',
        'name': 'test_scene',
        'map': None,
        'pose_adjustment_config_data': {
          'person': ['pedestrian', 'human'],
        },
      }
      scene = Scene.deserialize(scene_data)

    assert scene.pose_adjustment_config_data == scene_data['pose_adjustment_config_data']
    assert scene.pose_adjustment._resolved_detection_types['pedestrian'] == 'person'


class TestSceneDeserializeAssociationConfigPropagation:
  """Regression: association_config from scene data must reach the live tracker."""

  @patch('controller.scene.TimeChunkedIntelLabsTracking')
  def test_deserialize_applies_association_config_to_tracker(self, mock_tracking):
    """Deserialize with association_config updates scene and tracker association."""
    mock_tracker = MagicMock()
    mock_tracking.return_value = mock_tracker

    from controller.scene import Scene
    association = {
      'method': 'position_mahalanobis',
      'gate_probability': 0.95,
      'max_radius_m': 10.0,
    }
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      scene_data = {
        'uid': 'test-uid-assoc-1',
        'name': 'test_scene',
        'map': None,
        'tracker_config': [1.0, 0.8, 1.6, 15, True, 15, 5.0],
        'association_config': association,
      }
      scene = Scene.deserialize(scene_data)

    assert scene.association_config['method'] == 'position_mahalanobis'
    assert scene.association_config['gate_probability'] == pytest.approx(0.95)
    assert scene.association_config['max_radius_m'] == pytest.approx(10.0)
    mock_tracker.applyAssociationConfig.assert_called()
    applied = mock_tracker.applyAssociationConfig.call_args.args[0]
    assert applied['method'] == 'position_mahalanobis'

  @patch('controller.scene.TimeChunkedIntelLabsTracking')
  def test_update_scene_pushes_association_without_recreating_tracker(self, mock_tracking):
    """Hydrate/updateScene applies association even when timing params are unchanged."""
    mock_tracker = MagicMock()
    mock_tracking.return_value = mock_tracker

    from controller.scene import Scene
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      scene = Scene.deserialize({
        'uid': 'test-uid-assoc-2',
        'name': 'test_scene',
        'map': None,
        'tracker_config': [1.0, 0.8, 1.6, 15, True, 15, 5.0],
      })
      mock_tracker.applyAssociationConfig.reset_mock()
      scene.updateScene({
        'uid': 'test-uid-assoc-2',
        'name': 'test_scene',
        'map': None,
        'tracker_config': [1.0, 0.8, 1.6, 15, True, 15, 5.0],
        'association_config': {
          'method': 'position_mahalanobis',
          'gate_probability': 0.99,
          'max_radius_m': 8.0,
        },
      })

    assert scene.association_config['method'] == 'position_mahalanobis'
    mock_tracker.applyAssociationConfig.assert_called()


class TestSceneFilterConfigPropagation:
  """filter_config from scene data is read at construction and reaches every tracker the scene builds."""

  FILTER = {'process_noise': 2e-4, 'base_measurement_noise': 0.5, 'init_state_covariance': 16.0}

  @patch('controller.scene.TimeChunkedIntelLabsTracking')
  def test_deserialize_passes_filter_config_to_the_tracker(self, mock_tracking):
    from controller.scene import Scene
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      scene = Scene.deserialize({
        'uid': 'test-uid-filter-1', 'name': 'test_scene', 'map': None,
        'tracker_config': [1.0, 0.8, 1.6, 15, True, 15, 5.0],
        'filter_config': self.FILTER,
      })

    assert scene.filter_config == self.FILTER
    assert mock_tracking.call_args.kwargs['filter_config'] == self.FILTER

  @patch('controller.scene.TimeChunkedIntelLabsTracking')
  def test_without_filter_config_the_tracker_gets_the_production_constants(self, mock_tracking):
    from controller.scene import Scene
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      scene = Scene.deserialize({
        'uid': 'test-uid-filter-2', 'name': 'test_scene', 'map': None,
        'tracker_config': [1.0, 0.8, 1.6, 15, True, 15, 5.0],
      })

    assert scene.filter_config == PRODUCTION_FILTER
    assert mock_tracking.call_args.kwargs['filter_config'] == PRODUCTION_FILTER

  @patch('controller.scene.TimeChunkedIntelLabsTracking')
  def test_new_timing_parameters_rebuild_the_tracker_with_the_same_filter(self, mock_tracking):
    from controller.scene import Scene
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      scene = Scene.deserialize({
        'uid': 'test-uid-filter-3', 'name': 'test_scene', 'map': None,
        'tracker_config': [1.0, 0.8, 1.6, 15, True, 15, 5.0],
        'filter_config': self.FILTER,
      })
      scene.updateTracker(2.0, 0.8, 1.6)

    assert mock_tracking.call_count == 2
    assert mock_tracking.call_args.kwargs['filter_config'] == self.FILTER

  @patch('controller.scene.TimeChunkedIntelLabsTracking')
  def test_update_scene_does_not_change_the_filter(self, mock_tracking):
    # Startup-only: a later scene update with another block neither rebuilds the tracker nor changes the filter.
    from controller.scene import Scene
    with patch.object(Scene, 'available_trackers', {'intel_labs': mock_tracking,
                                                    'time_chunked_intel_labs': mock_tracking}):
      scene = Scene.deserialize({
        'uid': 'test-uid-filter-4', 'name': 'test_scene', 'map': None,
        'tracker_config': [1.0, 0.8, 1.6, 15, True, 15, 5.0],
        'filter_config': self.FILTER,
      })
      scene.updateScene({
        'uid': 'test-uid-filter-4', 'name': 'test_scene', 'map': None,
        'tracker_config': [1.0, 0.8, 1.6, 15, True, 15, 5.0],
        'filter_config': {'process_noise': 9e-4},
      })

    assert mock_tracking.call_count == 1
    assert scene.filter_config == self.FILTER


class TestSceneControllerPublishers:
  """Unit tests for SceneController publish* methods."""

  def _build_controller(self, visibility_topic='unregulated'):
    controller = SceneController.__new__(SceneController)
    controller.pubsub = MagicMock()
    controller.visibility_topic = visibility_topic
    controller._moving_object_queue = queue.Queue()
    controller._moving_object_stop = threading.Event()
    return controller

  def test_publish_scene_detections_publishes_and_invokes_external_builder(self):
    """Scene publish emits DATA_SCENE and triggers external publish path."""
    scene_controller = self._build_controller('unregulated')
    scene_controller.publishExternalDetections = MagicMock()
    scene = SimpleNamespace(uid='scene-1', name='Test Scene')
    jdata = {'timestamp': '2026-01-01T00:00:01Z', 'debug_hmo_start_time': 10.0}
    objects = [SimpleNamespace(gid='obj-1')]

    with patch('controller.scene_controller.buildDetectionsList', return_value=[{'id': 'o1'}]), \
         patch('controller.scene_controller.get_epoch_time', return_value=15.0):
      scene_controller.publishSceneDetections(scene, objects, 'person', jdata)

    assert scene_controller.pubsub.publish.call_count == 1
    scene_controller.publishExternalDetections.assert_called_once_with(scene, 'person', objects, jdata)
    assert jdata['debug_hmo_processing_time'] == 5.0

  def test_publish_scene_detections_publishes_empty_objects_every_time(self):
    """Empty objects lists free-run; no detections is still publishable state."""
    scene_controller = self._build_controller('unregulated')
    scene_controller.publishExternalDetections = MagicMock()
    scene = SimpleNamespace(uid='scene-1', name='Test Scene')
    jdata = {'timestamp': '2026-01-01T00:00:01Z'}

    with patch('controller.scene_controller.buildDetectionsList', return_value=[]):
      scene_controller.publishSceneDetections(scene, [], 'person', jdata)
      scene_controller.publishSceneDetections(scene, [], 'person', jdata)

    assert scene_controller.pubsub.publish.call_count == 2
    for call in scene_controller.pubsub.publish.call_args_list:
      payload = orjson.loads(call.args[1])
      assert payload['objects'] == []
    assert scene_controller.publishExternalDetections.call_count == 2

  def test_publish_detections_attaches_source_camera_id(self):
    scene_controller = self._build_controller('regulated')
    scene_controller.publishExternalDetections = MagicMock()
    scene = SimpleNamespace(uid='scene-1', name='Test Scene')
    extrinsics = {'translation': [1.0, 2.0, 3.0], 'rotation': [0.0, 0.0, 0.0]}
    jdata = {'timestamp': '2026-01-01T00:00:01Z', 'extrinsics': extrinsics}

    with patch('controller.scene_controller.metrics'), \
         patch('controller.scene_controller.buildDetectionsList', return_value=[]):
      scene_controller.publishDetections(scene, [], 1.0, 'person', jdata, 'handheld-01')

    payload = orjson.loads(scene_controller.pubsub.publish.call_args.args[1])
    assert payload['camera_id'] == 'handheld-01'
    # The per-message pose rides through untouched for analytics.
    assert payload['extrinsics'] == extrinsics
    scene_controller.publishExternalDetections.assert_called_once()

  def test_publish_external_detections_publishes_with_sensor_enriched_objects(self):
    """Hierarchy publish strips the dynamic external-source envelope."""
    scene_controller = self._build_controller('unregulated')
    scene = SimpleNamespace(
      uid='scene-1',
      parent=None,
      external_update_rate=2,
      last_published_detection=defaultdict(lambda: None),
      reid_config_data={'minimum_bbox_area': 5000},
    )
    jdata_base = {
      'timestamp': '2026-01-01T00:00:01Z',
      'objects': ['unchanged'],
      'track': False,
      'source_id': 'px4-sih-drone-1',
      'pose': {'reference_frame': 'wgs84'},
    }

    scene_controller.shouldPublish = MagicMock(return_value=True)
    with patch('controller.scene_controller.get_epoch_time', side_effect=[100.0, 101.0]), \
         patch('controller.scene_controller.buildDetectionsList', return_value=[{'id': 'o1'}]) as mock_build:
      scene_controller.publishExternalDetections(scene, 'person', [object()], jdata_base)

    assert scene_controller.pubsub.publish.call_count == 1
    assert scene.last_published_detection['person'] == 101.0
    assert jdata_base['objects'] == ['unchanged']
    assert jdata_base['source_id'] == 'px4-sih-drone-1'
    published_payload = orjson.loads(scene_controller.pubsub.publish.call_args[0][1])
    assert 'source_id' not in published_payload
    assert 'pose' not in published_payload
    assert 'track' not in published_payload
    # Confirm reid provenance stamping is actually wired through to buildDetectionsList
    _, call_kwargs = mock_build.call_args
    assert call_kwargs['attach_reid_provenance'] is True
    assert call_kwargs['minimum_bbox_area'] == 5000
    assert call_kwargs['will_enroll_reid'] is False
    assert call_kwargs['withhold_reid'] is False
    assert call_kwargs['reid_enrolled_fn'] is None

  def test_publish_external_detections_publishes_for_root_scene(self):
    """Root/remote-child scenes still publish; own-echo filtering is on receive."""
    scene_controller = self._build_controller('unregulated')
    scene = SimpleNamespace(
      uid='scene-1',
      parent=None,
      external_update_rate=2,
      last_published_detection=defaultdict(lambda: None),
      reid_config_data={'minimum_bbox_area': 5000},
    )
    jdata_base = {'timestamp': '2026-01-01T00:00:01Z', 'objects': ['unchanged']}
    scene_controller.shouldPublish = MagicMock(return_value=True)

    with patch('controller.scene_controller.get_epoch_time', side_effect=[100.0, 101.0]), \
         patch('controller.scene_controller.buildDetectionsList', return_value=[{'id': 'o1'}]):
      scene_controller.publishExternalDetections(scene, 'person', [object()], jdata_base)

    scene_controller.pubsub.publish.assert_called_once()
    scene_controller.shouldPublish.assert_called_once()

  def test_service_ownership_snapshot_controls_hierarchy_provenance(self):
    scene_controller = self._build_controller('unregulated')
    scene_controller.reid_ownership_mode = 'service'
    scene_controller._reid_ownership_lock = threading.Lock()
    scene_controller._reid_ownership_snapshots = {
      ('scene-1', 'person'): {
        'scene_id': 'scene-1',
        'category': 'person',
        'timestamp': time.time(),
        'unique_id_count': 2,
        'write_mode': 'will_enroll',
        'tracks': {'gid-1': {
          'gid': 'service-gid', 'reid_state': 'matched',
          'similarity': 0.95, 'enrolled': True,
        }},
      },
    }
    scene_controller.shouldPublish = MagicMock(return_value=True)
    scene = SimpleNamespace(
      uid='scene-1', parent='parent-1', external_update_rate=2,
      last_published_detection=defaultdict(lambda: None),
      reid_config_data={'minimum_bbox_area': 5000})
    obj = SimpleNamespace(gid='gid-1')

    with patch('controller.scene_controller.get_epoch_time', side_effect=[100.0, 101.0]), \
         patch('controller.scene_controller.buildDetectionsList',
               return_value=[{'id': 'gid-1'}]) as build_detections:
      scene_controller.publishExternalDetections(
        scene, 'person', [obj], {'timestamp': '2026-01-01T00:00:01Z'})

    kwargs = build_detections.call_args.kwargs
    assert kwargs['will_enroll_reid'] is True
    assert kwargs['withhold_reid'] is False
    assert kwargs['reid_enrolled_fn'](obj) is True
    published = orjson.loads(scene_controller.pubsub.publish.call_args.args[1])
    assert published['objects'][0]['id'] == 'service-gid'
    assert published['objects'][0]['reid_state'] == 'matched'
    assert published['objects'][0]['previous_ids_chain'][0]['id'] == 'gid-1'
    assert published['unique_detection_count'] == 2

  def test_service_mode_withholds_until_fresh_ownership_snapshot(self):
    scene_controller = self._build_controller('unregulated')
    scene_controller.reid_ownership_mode = 'service'
    scene_controller._reid_ownership_lock = threading.Lock()
    scene_controller._reid_ownership_snapshots = {}
    scene_controller.shouldPublish = MagicMock(return_value=True)
    scene = SimpleNamespace(
      uid='scene-1', parent='parent-1', external_update_rate=2,
      last_published_detection=defaultdict(lambda: None),
      reid_config_data={'minimum_bbox_area': 5000})

    with patch('controller.scene_controller.get_epoch_time', side_effect=[100.0, 101.0]), \
         patch('controller.scene_controller.buildDetectionsList',
               return_value=[]) as build_detections:
      scene_controller.publishExternalDetections(
        scene, 'person', [], {'timestamp': '2026-01-01T00:00:01Z'})

    kwargs = build_detections.call_args.kwargs
    assert kwargs['will_enroll_reid'] is False
    assert kwargs['withhold_reid'] is True
    assert kwargs['reid_enrolled_fn'] is None

  def test_reid_ownership_handler_ignores_stale_snapshot(self):
    scene_controller = self._build_controller()
    scene_controller._reid_ownership_lock = threading.Lock()
    scene_controller._reid_ownership_snapshots = {}
    message = SimpleNamespace(payload=orjson.dumps({
      'scene_id': 'scene-1', 'category': 'person', 'timestamp': 0,
      'write_mode': 'will_enroll', 'tracks': {},
    }))

    scene_controller.handleReidOwnershipMessage(None, None, message)

    assert scene_controller._reid_ownership_snapshots == {}

  def test_reid_ownership_handler_caches_valid_snapshot(self):
    scene_controller = self._build_controller()
    scene_controller._reid_ownership_lock = threading.Lock()
    scene_controller._reid_ownership_snapshots = {}
    snapshot = {
      'scene_id': 'scene-1', 'category': 'person', 'timestamp': time.time(),
      'unique_id_count': 3, 'write_mode': 'will_enroll',
      'tracks': {'gid-1': {
        'gid': 'global-1', 'reid_state': 'matched',
        'similarity': 0.95, 'enrolled': True,
      }},
    }
    message = SimpleNamespace(payload=orjson.dumps(snapshot))

    scene_controller.handleReidOwnershipMessage(None, None, message)

    assert scene_controller._serviceReidOwnershipSnapshot('scene-1', 'person') == snapshot

  def _publish_external_with_reid_manager(self, uuid_manager, write_intent=True, category='person'):
    """Publish external detections for a scene whose CATEGORY SUBTRACKER owns uuid_manager.

    Every Tracking instance -- top-level and per-category -- builds its own
    separate UUIDManager (see Tracking.__init__/_createTrackers), and the
    real reid work only ever runs on the per-category subtracker's instance.
    The top-level tracker gets its own distinct, idle MagicMock UUIDManager
    here so any regression that resolves the wrong instance fails loudly
    rather than by coincidence passing against a single shared mock.
    """
    scene_controller = self._build_controller('unregulated')
    scene_controller.shouldPublish = MagicMock(return_value=True)
    scene = SimpleNamespace(
      uid='scene-1',
      parent='parent-1',
      external_update_rate=2,
      last_published_detection=defaultdict(lambda: None),
      reid_config_data={'minimum_bbox_area': 5000},
      tracker=SimpleNamespace(
        uuid_manager=MagicMock(),
        trackers={category: SimpleNamespace(uuid_manager=uuid_manager)},
      ),
    )
    jdata_base = {'timestamp': '2026-01-01T00:00:01Z', 'objects': []}
    with patch.object(scene_controller, '_sceneHasReidWriteIntent', return_value=write_intent), \
         patch('controller.scene_controller.get_epoch_time', side_effect=[100.0, 101.0]), \
         patch('controller.scene_controller.buildDetectionsList',
               return_value=[{'id': 'o1'}]) as mock_build:
      scene_controller.publishExternalDetections(scene, category, [object()], jdata_base)
    return mock_build.call_args.kwargs

  def test_publish_external_wires_will_enroll_when_policy_confirms(self):
    """Confirmed healthy writes must stamp will_enroll on hierarchy output."""
    database = SimpleNamespace(_schema_ready=True)
    uuid_manager = SimpleNamespace(
      reid_enabled=True, reid_database=database, reid_write_healthy=True,
      reid_write_confirmed=True, reid_empty_batch_before_confirm=False)
    kwargs = self._publish_external_with_reid_manager(uuid_manager)
    assert kwargs['will_enroll_reid'] is True
    assert kwargs['withhold_reid'] is False
    assert kwargs['reid_enrolled_fn'] is not None

  def test_publish_external_wires_withhold_before_confirmed_write(self):
    """Schema-ready but unconfirmed writes must withhold local hierarchy reid."""
    database = SimpleNamespace(_schema_ready=True)
    uuid_manager = SimpleNamespace(
      reid_enabled=True, reid_database=database, reid_write_healthy=True,
      reid_write_confirmed=False, reid_empty_batch_before_confirm=False)
    kwargs = self._publish_external_with_reid_manager(uuid_manager)
    assert kwargs['will_enroll_reid'] is False
    assert kwargs['withhold_reid'] is True
    assert kwargs['reid_enrolled_fn'] is None

  def test_publish_external_wires_passthrough_when_writes_unhealthy(self):
    """Unhealthy writes before confirm forward without will_enroll so parents may sole-enroll."""
    database = SimpleNamespace(_schema_ready=True)
    uuid_manager = SimpleNamespace(
      reid_enabled=True, reid_database=database, reid_write_healthy=False,
      reid_write_confirmed=False, reid_empty_batch_before_confirm=False)
    kwargs = self._publish_external_with_reid_manager(uuid_manager)
    assert kwargs['will_enroll_reid'] is False
    assert kwargs['withhold_reid'] is False
    assert kwargs['reid_enrolled_fn'] is None

  def test_publish_external_wires_will_enroll_when_confirmed_even_if_unhealthy(self):
    """After a confirmed write, keep will_enroll mode so parents do not dual-enroll."""
    database = SimpleNamespace(_schema_ready=True)
    uuid_manager = SimpleNamespace(
      reid_enabled=True, reid_database=database, reid_write_healthy=False,
      reid_write_confirmed=True, reid_empty_batch_before_confirm=False)
    kwargs = self._publish_external_with_reid_manager(uuid_manager)
    assert kwargs['will_enroll_reid'] is True
    assert kwargs['withhold_reid'] is False
    assert kwargs['reid_enrolled_fn'] is not None

  def test_publish_external_wires_passthrough_on_empty_batch_before_confirm(self):
    """Empty batches before confirm must not withhold forever on the wire."""
    database = SimpleNamespace(_schema_ready=True)
    uuid_manager = SimpleNamespace(
      reid_enabled=True, reid_database=database, reid_write_healthy=True,
      reid_write_confirmed=False, reid_empty_batch_before_confirm=True)
    kwargs = self._publish_external_with_reid_manager(uuid_manager)
    assert kwargs['will_enroll_reid'] is False
    assert kwargs['withhold_reid'] is False
    assert kwargs['reid_enrolled_fn'] is None

  @staticmethod
  def _scene_with_category_uuid_manager(uuid_manager, category='person'):
    """Build a scene with a real category subtracker plus a separate, idle
    top-level tracker UUIDManager, mirroring Tracking.__init__/_createTrackers.
    """
    return SimpleNamespace(tracker=SimpleNamespace(
      uuid_manager=MagicMock(),
      trackers={category: SimpleNamespace(uuid_manager=uuid_manager)}))

  def test_hierarchy_reid_policy_will_enroll_when_confirmed_even_if_reid_disabled(self):
    """Confirmed writes keep will_enroll mode after slow-query reid disable."""
    scene_controller = SceneController.__new__(SceneController)
    database = SimpleNamespace(_schema_ready=True)
    uuid_manager = SimpleNamespace(
      reid_enabled=False, reid_database=database, reid_write_healthy=True,
      reid_write_confirmed=True, reid_empty_batch_before_confirm=False)
    scene = self._scene_with_category_uuid_manager(uuid_manager)

    with patch.object(scene_controller, '_sceneHasReidWriteIntent', return_value=True):
      assert scene_controller._hierarchyReidPublishPolicy(scene, 'person') == 'will_enroll'

  def test_hierarchy_reid_policy_withholds_when_write_intent_before_schema(self):
    """TLS ReID certs without a ready schema withhold embeddings instead of racing."""
    scene_controller = SceneController.__new__(SceneController)
    database = SimpleNamespace(_schema_ready=False)
    uuid_manager = SimpleNamespace(
      reid_enabled=True, reid_database=database, reid_write_healthy=True)
    scene = self._scene_with_category_uuid_manager(uuid_manager)

    with patch('controller.scene_controller.get_reid_use_tls', return_value=True), \
         patch('controller.scene_controller.get_reid_client_cert', return_value='/tmp/reid.crt'), \
         patch('controller.scene_controller.get_reid_client_key', return_value='/tmp/reid.key'), \
         patch('controller.scene_controller.os.path.exists', return_value=True):
      assert scene_controller._hierarchyReidPublishPolicy(scene, 'person') == 'withhold'

  def test_hierarchy_reid_policy_passthrough_without_write_intent(self):
    """Children without ReID client material keep parent-only passthrough enrollment."""
    scene_controller = SceneController.__new__(SceneController)
    database = SimpleNamespace(_schema_ready=False)
    uuid_manager = SimpleNamespace(reid_enabled=True, reid_database=database)
    scene = self._scene_with_category_uuid_manager(uuid_manager)

    with patch('controller.scene_controller.get_reid_use_tls', return_value=True), \
         patch('controller.scene_controller.get_reid_client_cert', return_value='/missing/reid.crt'), \
         patch('controller.scene_controller.get_reid_client_key', return_value='/missing/reid.key'), \
         patch('controller.scene_controller.os.path.exists', return_value=False):
      assert scene_controller._hierarchyReidPublishPolicy(scene, 'person') == 'passthrough'

  def test_hierarchy_reid_policy_withholds_non_tls_until_schema_ready(self):
    """REID_USE_TLS=false implies write intent even with default endpoint env."""
    scene_controller = SceneController.__new__(SceneController)
    database = SimpleNamespace(_schema_ready=False)
    uuid_manager = SimpleNamespace(
      reid_enabled=True, reid_database=database, reid_write_healthy=True)
    scene = self._scene_with_category_uuid_manager(uuid_manager)

    with patch('controller.scene_controller.get_reid_use_tls', return_value=False):
      assert scene_controller._hierarchyReidPublishPolicy(scene, 'person') == 'withhold'

  def test_hierarchy_reid_policy_requires_write_intent_even_when_schema_ready(self):
    """Schema alone without write intent stays passthrough (no false will_enroll)."""
    scene_controller = SceneController.__new__(SceneController)
    database = SimpleNamespace(_schema_ready=True)
    uuid_manager = SimpleNamespace(
      reid_enabled=True, reid_database=database, reid_write_healthy=True)
    scene = self._scene_with_category_uuid_manager(uuid_manager)

    with patch.object(scene_controller, '_sceneHasReidWriteIntent', return_value=False):
      assert scene_controller._hierarchyReidPublishPolicy(scene, 'person') == 'passthrough'

  def test_track_has_reid_enrollment_for_pending_vectors_or_database_id(self):
    """Enrollment advertising covers pending writes, gathering, and rematched database ids."""
    scene_controller = SceneController.__new__(SceneController)
    uuid_manager = SimpleNamespace(
      features_for_database={},
      enrollment_features={},
      local_enrollment_features={},
      quality_features={},
      active_query={},
      active_ids={},
      active_ids_lock=MagicMock())
    uuid_manager.active_ids_lock.__enter__ = MagicMock(return_value=None)
    uuid_manager.active_ids_lock.__exit__ = MagicMock(return_value=False)
    scene = self._scene_with_category_uuid_manager(uuid_manager)
    obj = SimpleNamespace(rv_id='track-1', category='person')

    assert scene_controller._trackHasReidEnrollment(scene, obj) is False

    uuid_manager.features_for_database['track-1'] = {'reid_vectors': [[0.1]]}
    assert scene_controller._trackHasReidEnrollment(scene, obj) is True

    uuid_manager.features_for_database.clear()
    uuid_manager.quality_features['track-1'] = [[0.1]]
    assert scene_controller._trackHasReidEnrollment(scene, obj) is True

    uuid_manager.quality_features.clear()
    uuid_manager.active_ids['track-1'] = ['db-uuid', 0.9]
    assert scene_controller._trackHasReidEnrollment(scene, obj) is True

  @patch('controller.scene_controller.metrics')
  def test_publish_detections_initializes_scene_state_and_calls_all_publish_paths(
    self, mock_metrics
  ):
    """publishDetections initializes state and calls the scene publisher."""
    scene_controller = self._build_controller()
    scene_controller.publishSceneDetections = MagicMock()

    scene = SimpleNamespace(uid='scene-1', name='Test Scene')
    objects = [object()]
    jdata = {'timestamp': '2026-01-01T00:00:01Z'}

    scene_controller.publishDetections(scene, objects, 10.0, 'person', jdata, 'cam-1')

    assert hasattr(scene, 'last_published_detection')
    scene_controller.publishSceneDetections.assert_called_once_with(scene, objects, 'person', jdata)
    mock_metrics.record_object_count.assert_called_once()


class TestHierarchyReidPublishPolicyResolvesCorrectUUIDManager:
  """Regression test (see bug: _hierarchyReidPublishPolicy/_trackHasReidEnrollment
  read the idle top-level scene.tracker.uuid_manager instead of the per-category
  subtracker's UUIDManager that actually runs queries and confirms writes --
  see Tracking.__init__ / _createTrackers, where every Tracking instance,
  top-level and per-category, builds its own separate UUIDManager).
  """

  def _build_controller(self):
    return SceneController.__new__(SceneController)

  def test_will_enroll_reflects_category_subtracker_write_confirmed(self):
    """A confirmed write on the category subtracker's UUIDManager must be
    visible to policy -- not masked by the top-level tracker's own idle
    UUIDManager, which never confirms anything."""
    scene_controller = self._build_controller()

    top_level_um = MagicMock()
    top_level_um.reid_write_confirmed = False  # idle, never does real work

    person_um = MagicMock()
    person_um.reid_write_confirmed = True  # this is the one that actually wrote

    scene = SimpleNamespace(
      tracker=SimpleNamespace(
        uuid_manager=top_level_um,
        trackers={'person': SimpleNamespace(uuid_manager=person_um)},
      )
    )

    with patch.object(scene_controller, '_sceneHasReidWriteIntent', return_value=True):
      policy = scene_controller._hierarchyReidPublishPolicy(scene, 'person')

    assert policy == 'will_enroll', (
      "Policy must resolve the 'person' subtracker's UUIDManager "
      "(reid_write_confirmed=True), not the idle top-level tracker's own "
      "UUIDManager (reid_write_confirmed=False)."
    )

  def test_withholds_when_top_level_um_is_confirmed_but_category_is_not(self):
    """Inverse case: if a bug resolved the top-level UUIDManager instead,
    this would incorrectly return 'will_enroll'. Guards against reintroducing
    the wrong-instance bug in either direction."""
    scene_controller = self._build_controller()

    top_level_um = MagicMock()
    top_level_um.reid_write_confirmed = True  # would be wrong if read

    person_um = MagicMock()
    person_um.reid_write_confirmed = False
    person_um.reid_enabled = True
    person_um.reid_write_healthy = True
    person_um.reid_empty_batch_before_confirm = False
    person_um.reid_database = SimpleNamespace(_schema_ready=True)

    scene = SimpleNamespace(
      tracker=SimpleNamespace(
        uuid_manager=top_level_um,
        trackers={'person': SimpleNamespace(uuid_manager=person_um)},
      )
    )

    with patch.object(scene_controller, '_sceneHasReidWriteIntent', return_value=True):
      policy = scene_controller._hierarchyReidPublishPolicy(scene, 'person')

    assert policy != 'will_enroll', (
      "Must not report will_enroll based on the top-level tracker's "
      "UUIDManager state; the 'person' subtracker has not confirmed a write."
    )

  def test_track_has_reid_enrollment_uses_category_subtracker(self):
    """_trackHasReidEnrollment must check the object's own category's
    subtracker, not the top-level tracker's UUIDManager."""
    scene_controller = self._build_controller()

    top_level_um = MagicMock()
    top_level_um.features_for_database = {}
    top_level_um.enrollment_features = {}
    top_level_um.local_enrollment_features = {}
    top_level_um.quality_features = {}
    top_level_um.active_query = {}
    top_level_um.active_ids = {}
    top_level_um.active_ids_lock = threading.Lock()

    person_um = MagicMock()
    person_um.features_for_database = {}
    person_um.enrollment_features = {}
    person_um.local_enrollment_features = {}
    person_um.quality_features = {42: [[0.1, 0.2]]}  # this track IS accumulating
    person_um.active_query = {}
    person_um.active_ids = {}
    person_um.active_ids_lock = threading.Lock()

    scene = SimpleNamespace(
      tracker=SimpleNamespace(
        uuid_manager=top_level_um,
        trackers={'person': SimpleNamespace(uuid_manager=person_um)},
      )
    )
    aobj = SimpleNamespace(rv_id=42, category='person')

    assert scene_controller._trackHasReidEnrollment(scene, aobj) is True


class TestParseTrustedSources:
  """Unit tests for the trusted-positioning-source allowlist parser."""

  def test_empty_or_none_value_trusts_nothing(self):
    """Fails closed: unset/empty config trusts no source."""
    from controller.scene_controller import _parseTrustedSources

    assert _parseTrustedSources(None) == frozenset()
    assert _parseTrustedSources('') == frozenset()

  def test_parses_comma_separated_ids_and_trims_whitespace(self):
    from controller.scene_controller import _parseTrustedSources

    result = _parseTrustedSources(' positioning-svc-1 , positioning-svc-2,,')

    assert result == frozenset({'positioning-svc-1', 'positioning-svc-2'})


class TestSceneControllerHandleExternalSourceObject:
  """Unit tests for SceneController._handleExternalSourceObject."""

  def _build_controller(self):
    controller = SceneController.__new__(SceneController)
    controller.external_source_pose_cache = MagicMock()
    controller.identity_claim_registry = IdentityClaimRegistry()
    controller.trusted_positioning_sources = frozenset({'positioning-svc-1'})
    return controller

  @staticmethod
  def _build_scene(camera_pose=None):
    """Scene stub that records createMovingObjectsForSceneData / finishProcessing."""
    def create_moving(jdata, source, pose, detection_type, when=None):
      objects = list(jdata.get('objects', []))
      if source.retrack:
        return objects, []
      return [], objects

    return SimpleNamespace(
      uid='scene-1',
      createMovingObjectsForSceneData=MagicMock(side_effect=create_moving),
      finishProcessing=MagicMock(),
      processSceneData=MagicMock(),
      _camera_pose=camera_pose,
    )

  @staticmethod
  def _resolved_jdata(call_args):
    return call_args.args[2]

  def test_ingests_objects_when_pose_resolves(self):
    """Omitted track tracks detections; platform still merges as trusted id."""
    scene_controller = self._build_controller()
    fake_camera_pose = MagicMock()
    source_state = SimpleNamespace(cameras=None)
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      fake_camera_pose, source_state, None)
    scene = self._build_scene(fake_camera_pose)
    jdata = {
      'source_id': 'drone-1',
      'objects': [{'id': 'agent-track-1', 'category': 'vehicle', 'translation': [1.0, 2.0, 0.0]}],
    }

    result = scene_controller._handleExternalSourceObject(scene, jdata, 'vehicle', 42.0)

    assert result is True
    resolve_args = scene_controller.external_source_pose_cache.resolveMessage.call_args
    assert resolve_args.args[:2] == (scene, 'drone-1')
    assert resolve_args.kwargs == {'trusted_scene_pose': False}
    resolved = self._resolved_jdata(resolve_args)
    assert resolved['source_id'] == 'drone-1'
    assert any(obj['id'] == 'drone-1' for obj in resolved['objects'])
    assert jdata['objects'][0]['id'] == 'agent-track-1'

    create_calls = scene.createMovingObjectsForSceneData.call_args_list
    assert len(create_calls) == 2
    platform_jdata, platform_source, pose, dtype = create_calls[0].args[:4]
    assert platform_source.retrack is False
    assert platform_jdata['objects'] == [{
      'id': 'drone-1',
      'category': 'vehicle',
      'translation': [0.0, 0.0, 0.0],
      'rotation': [0.0, 0.0, 0.0, 1.0],
      'source_id': 'drone-1',
    }]
    assert pose is fake_camera_pose
    assert dtype == 'vehicle'
    assert create_calls[0].kwargs == {'when': 42.0}

    tracked_jdata, tracked_source, _, _ = create_calls[1].args[:4]
    assert tracked_source.retrack is True
    assert tracked_jdata['objects'] == [{
      'id': 'tracked:drone-1:vehicle:agent-track-1',
      'category': 'vehicle',
      'translation': [1.0, 2.0, 0.0],
      'source_id': 'drone-1',
    }]

    moving, already = scene.finishProcessing.call_args.args[2:]
    assert [obj['id'] for obj in moving] == ['tracked:drone-1:vehicle:agent-track-1']
    assert [obj['id'] for obj in already] == ['drone-1']
    scene.processSceneData.assert_not_called()

  def test_trusted_scene_pose_flag_is_passed_through(self):
    """Only allowlisted source_ids are marked trusted for scene-frame poses."""
    scene_controller = self._build_controller()
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(), SimpleNamespace(cameras=None), None)
    scene = self._build_scene()
    jdata = {'source_id': 'positioning-svc-1', 'objects': []}

    scene_controller._handleExternalSourceObject(scene, jdata, 'vehicle', 42.0)

    resolve_args = scene_controller.external_source_pose_cache.resolveMessage.call_args
    assert resolve_args.args[:2] == (scene, 'positioning-svc-1')
    assert resolve_args.kwargs == {'trusted_scene_pose': True}

  def test_pose_only_message_emits_platform_object(self):
    """Pose-only (empty objects) still materializes the platform on object output."""
    scene_controller = self._build_controller()
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(), SimpleNamespace(cameras=None), None)
    scene = self._build_scene()
    jdata = {'source_id': 'drone-1', 'objects': []}

    scene_controller._handleExternalSourceObject(scene, jdata, 'person', 42.0)

    scene.createMovingObjectsForSceneData.assert_called_once()
    platform_jdata, platform_source, _, _ = scene.createMovingObjectsForSceneData.call_args.args[:4]
    assert platform_source.retrack is False
    assert platform_jdata['objects'] == [{
      'id': 'drone-1',
      'category': 'person',
      'translation': [0.0, 0.0, 0.0],
      'rotation': [0.0, 0.0, 0.0, 1.0],
      'source_id': 'drone-1',
    }]
    moving, already = scene.finishProcessing.call_args.args[2:]
    assert moving == []
    assert [obj['id'] for obj in already] == ['drone-1']

  def test_adapter_provided_platform_is_not_duplicated(self):
    """Adapters that already publish id==source_id do not get a second platform."""
    scene_controller = self._build_controller()
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(), SimpleNamespace(cameras=None), None)
    scene = self._build_scene()
    jdata = {
      'source_id': 'drone-1',
      'track': False,
      'objects': [{
        'id': 'drone-1',
        'category': 'vehicle',
        'translation': [0.0, 0.0, 0.0],
        'size': [1.2, 0.8, 0.4],
      }],
    }

    scene_controller._handleExternalSourceObject(scene, jdata, 'vehicle', 42.0)

    scene.createMovingObjectsForSceneData.assert_called_once()
    objects = scene.createMovingObjectsForSceneData.call_args.args[0]['objects']
    assert len(objects) == 1
    assert objects[0]['id'] == 'drone-1'
    assert objects[0]['size'] == [1.2, 0.8, 0.4]

  def test_cached_cameras_attach_to_platform_object(self):
    """Known camera config is projected onto the platform for object-graph frustums."""
    scene_controller = self._build_controller()
    cameras = [{
      'id': 'front',
      'mount': {'translation': [0.1, 0.0, 0.0], 'rotation': [0.0, 0.0, 0.0, 1.0]},
      'intrinsics': {'fx': 900.0, 'fy': 900.0, 'cx': 640.0, 'cy': 360.0},
    }]
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(), SimpleNamespace(cameras=cameras, intrinsics=None, distortion=None), None)
    scene = self._build_scene()
    jdata = {'source_id': 'drone-1', 'objects': []}

    scene_controller._handleExternalSourceObject(scene, jdata, 'vehicle', 42.0)

    platform = scene.createMovingObjectsForSceneData.call_args.args[0]['objects'][0]
    assert platform['id'] == 'drone-1'
    assert platform['cameras'] == cameras
    assert 'objects' not in platform['cameras'][0]

  def test_legacy_intrinsics_become_default_platform_camera(self):
    """Single-view cached intrinsics map to an identity-mount platform camera."""
    scene_controller = self._build_controller()
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(),
      SimpleNamespace(
        cameras=None,
        intrinsics={'fx': 800.0, 'fy': 810.0, 'cx': 600.0, 'cy': 350.0},
        distortion={'k1': -0.1},
      ),
      None)
    scene = self._build_scene()

    scene_controller._handleExternalSourceObject(
      scene, {'source_id': 'drone-1', 'objects': []}, 'vehicle', 42.0)

    platform = scene.createMovingObjectsForSceneData.call_args.args[0]['objects'][0]
    assert platform['cameras'] == [{
      'id': 'default',
      'mount': {
        'translation': [0.0, 0.0, 0.0],
        'rotation': [0.0, 0.0, 0.0, 1.0],
      },
      'intrinsics': {'fx': 800.0, 'fy': 810.0, 'cx': 600.0, 'cy': 350.0},
      'distortion': {'k1': -0.1},
    }]

  def test_legacy_intrinsics_attach_after_resolution_on_same_message(self):
    """First legacy top-level intrinsics appear on this message's platform."""
    scene_controller = self._build_controller()
    pose_state = SimpleNamespace(cameras=None, intrinsics=None, distortion=None)
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(), pose_state, None)

    def resolve_intrinsics(_scene_uid, _source_id, intrinsics, distortion, _when):
      pose_state.intrinsics = dict(intrinsics)
      pose_state.distortion = None if distortion is None else dict(distortion)
      return MagicMock(), None

    scene_controller.external_source_pose_cache.resolveIntrinsics.side_effect = (
      resolve_intrinsics)
    scene = self._build_scene()
    jdata = {
      'source_id': 'drone-1',
      'intrinsics': {'fx': 800.0, 'fy': 810.0, 'cx': 600.0, 'cy': 350.0},
      'objects': [],
    }

    scene_controller._handleExternalSourceObject(scene, jdata, 'vehicle', 42.0)

    platform = scene.createMovingObjectsForSceneData.call_args.args[0]['objects'][0]
    assert platform['cameras'] == [{
      'id': 'default',
      'mount': {
        'translation': [0.0, 0.0, 0.0],
        'rotation': [0.0, 0.0, 0.0, 1.0],
      },
      'intrinsics': {'fx': 800.0, 'fy': 810.0, 'cx': 600.0, 'cy': 350.0},
    }]

  def test_skips_ingestion_without_crashing_when_pose_unavailable(self):
    """When no transform can be resolved, ingestion is skipped but not treated as failure."""
    scene_controller = self._build_controller()
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      None, None, 'no_pose_available')
    scene = self._build_scene()
    jdata = {'source_id': 'drone-1', 'objects': []}

    result = scene_controller._handleExternalSourceObject(scene, jdata, 'vehicle', 42.0)

    assert result is True
    scene.createMovingObjectsForSceneData.assert_not_called()
    scene.finishProcessing.assert_not_called()

  def test_omitted_track_uses_tracking_without_identity_claim_on_detections(self):
    """Tracking is the default for detections; only the platform claims its id."""
    scene_controller = self._build_controller()
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(), SimpleNamespace(cameras=None), None)
    scene = self._build_scene()
    jdata = {'source_id': 'never-before-seen-source', 'objects': [
      {'id': 'tag-1', 'category': 'person', 'translation': [1.0, 2.0, 0.0]},
    ]}

    scene_controller._handleExternalSourceObject(scene, jdata, 'person', 42.0)

    create_calls = scene.createMovingObjectsForSceneData.call_args_list
    assert create_calls[0].args[1].retrack is False
    assert create_calls[1].args[1].retrack is True
    assert create_calls[1].args[0]['objects'][0]['id'] == (
      'tracked:never-before-seen-source:person:tag-1')
    claimed_ids = {
      claim_id
      for (_, _, claim_id) in scene_controller.identity_claim_registry._claims
    }
    assert claimed_ids == {'never-before-seen-source'}

  def test_colliding_id_from_different_source_is_dropped(self):
    """If a different source_id is already using the same id in the same scene and
    category, the newly arriving, colliding object is dropped rather than merged
    into an unrelated track; non-colliding objects in the same message still pass."""
    scene_controller = self._build_controller()
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(), SimpleNamespace(cameras=None), None)
    scene = self._build_scene()

    first_jdata = {'source_id': 'source-a', 'track': False, 'objects': [
      {'id': 'tag-1', 'category': 'person', 'translation': [0.0, 0.0, 0.0]},
    ]}
    scene_controller._handleExternalSourceObject(scene, first_jdata, 'person', 10.0)

    second_jdata = {'source_id': 'source-b', 'track': False, 'objects': [
      {'id': 'tag-1', 'category': 'person', 'translation': [1.0, 1.0, 0.0]},
      {'id': 'tag-2', 'category': 'person', 'translation': [2.0, 2.0, 0.0]},
    ]}
    scene_controller._handleExternalSourceObject(scene, second_jdata, 'person', 11.0)

    # Last message: platform source-b + non-colliding tag-2 (tag-1 dropped).
    last_finish = scene.finishProcessing.call_args_list[-1]
    _, already = last_finish.args[2:]
    assert sorted(obj['id'] for obj in already) == ['source-b', 'tag-2']

  def test_same_source_reclaiming_its_own_id_is_not_a_collision(self):
    """A source repeatedly reporting the same id for the same object is not a
    collision; the object is accepted on every message."""
    scene_controller = self._build_controller()
    scene_controller.external_source_pose_cache.resolveMessage.return_value = (
      MagicMock(), SimpleNamespace(cameras=None), None)
    scene = self._build_scene()
    jdata_1 = {'source_id': 'uwb-hub-1', 'track': False, 'objects': [
      {'id': 'tag-aa:bb:cc', 'category': 'person', 'translation': [1.0, 2.0, 0.0]},
    ]}
    jdata_2 = {'source_id': 'uwb-hub-1', 'track': False, 'objects': [
      {'id': 'tag-aa:bb:cc', 'category': 'person', 'translation': [1.1, 2.1, 0.0]},
    ]}

    scene_controller._handleExternalSourceObject(scene, jdata_1, 'person', 10.0)
    scene_controller._handleExternalSourceObject(scene, jdata_2, 'person', 11.0)

    _, already = scene.finishProcessing.call_args.args[2:]
    assert sorted(obj['id'] for obj in already) == ['tag-aa:bb:cc', 'uwb-hub-1']
    last_create = scene.createMovingObjectsForSceneData.call_args_list[-1]
    assert last_create.args[1].uid == 'uwb-hub-1'


class TestParseExternalSourceBindings:
  """Unit tests for CONTROLLER_EXTERNAL_SOURCE_BINDINGS parsing."""

  def test_parses_publisher_to_scene_pairs(self):
    from controller.scene_controller import _parseExternalSourceBindings
    result = _parseExternalSourceBindings(
      'drone-1:scene-a,drone-1:scene-b,pos-1:scene-a')
    assert result['drone-1'] == frozenset({'scene-a', 'scene-b'})
    assert result['pos-1'] == frozenset({'scene-a'})

  def test_empty_is_no_bindings(self):
    from controller.scene_controller import _parseExternalSourceBindings
    assert _parseExternalSourceBindings(None) == {}
    assert _parseExternalSourceBindings('') == {}


class TestScenesForExternalPublisher:
  """Unit tests for SceneController._scenesForExternalPublisher."""

  def _build_controller(self, bindings=None):
    controller = SceneController.__new__(SceneController)
    controller.external_source_bindings = bindings or {}
    controller.external_source_pose_cache = MagicMock()
    controller.cache_manager = MagicMock()
    return controller

  def test_manual_binding_wins(self):
    scene = SimpleNamespace(uid='scene-a', trs_xyz_to_lla=None)
    controller = self._build_controller({'drone-1': frozenset({'scene-a'})})
    controller.cache_manager.sceneWithID.return_value = scene

    scenes = controller._scenesForExternalPublisher(
      'drone-1', {'pose': {'reference_frame': 'scene'}}, 1.0)

    assert scenes == [scene]

  def test_wgs84_auto_attaches_geo_scenes(self):
    geo = SimpleNamespace(uid='geo', trs_xyz_to_lla=object())
    plain = SimpleNamespace(uid='plain', trs_xyz_to_lla=None)
    controller = self._build_controller()
    controller.cache_manager.allScenes.return_value = [geo, plain]

    scenes = controller._scenesForExternalPublisher(
      'drone-1', {'pose': {'reference_frame': 'wgs84'}}, 1.0)

    assert scenes == [geo]

  def test_scene_frame_without_binding_is_empty(self):
    controller = self._build_controller()
    scenes = controller._scenesForExternalPublisher(
      'pos-1', {'pose': {'reference_frame': 'scene', 'translation': [0, 0, 0]}}, 1.0)
    assert scenes == []


class TestSceneControllerHandleChildSceneObject:
  """Unit tests for SceneController._handleChildSceneObject."""

  def _build_controller(self):
    controller = SceneController.__new__(SceneController)
    controller.cache_manager = MagicMock()
    return _set_failure_log_limiter(controller)

  def test_root_scene_hierarchy_echo_is_ignored(self):
    """Hierarchy publishes from a root scene (no parent) return (None, None), not failure."""
    scene_controller = self._build_controller()
    root = SimpleNamespace(uid='root-1', parent=None)
    scene_controller.cache_manager.sceneWithID.return_value = root
    # Local roots must not consult remote-child parent recovery.
    scene_controller._parentUidForRemoteChild = MagicMock()

    success, scene = scene_controller._handleChildSceneObject(
      'root-1', {'objects': []}, 'person', 42.0)

    assert success is None
    assert scene is None
    assert root.parent is None
    scene_controller.cache_manager.sceneWithRemoteChildID.assert_not_called()
    scene_controller._parentUidForRemoteChild.assert_not_called()

  def test_child_scene_forwards_to_parent(self):
    """Configured child scenes still transform into the parent scene."""
    scene_controller = self._build_controller()
    child = SimpleNamespace(uid='child-1', parent='parent-1', cameraPose=MagicMock())
    parent = SimpleNamespace(uid='parent-1', processSceneData=MagicMock(return_value=True))
    scene_controller.cache_manager.sceneWithID.side_effect = lambda uid: {
      'child-1': child, 'parent-1': parent,
    }.get(uid)

    success, scene = scene_controller._handleChildSceneObject(
      'child-1', {'objects': [{'id': 'o1'}]}, 'person', 42.0)

    assert success is True
    assert scene is parent
    parent.processSceneData.assert_called_once()

  def test_unknown_sender_is_dropped(self):
    """Unknown hierarchy senders are dropped (None, None) without raising."""
    scene_controller = self._build_controller()
    scene_controller.cache_manager.sceneWithID.return_value = None
    scene_controller.cache_manager.sceneWithRemoteChildID.return_value = None

    success, scene = scene_controller._handleChildSceneObject(
      'missing', {'objects': []}, 'person', 42.0)

    assert success is None
    assert scene is None
    scene_controller.cache_manager.invalidate.assert_not_called()

  def test_missing_parent_scene_is_dropped(self):
    """A child whose parent scene is not cached is dropped (None, None)."""
    scene_controller = self._build_controller()
    child = SimpleNamespace(uid='child-1', parent='gone', name='Child', cameraPose=MagicMock())
    scene_controller.cache_manager.sceneWithID.side_effect = lambda uid: {
      'child-1': child,
    }.get(uid)

    success, scene = scene_controller._handleChildSceneObject(
      'child-1', {'objects': []}, 'person', 42.0)

    assert success is None
    assert scene is None
    scene_controller.cache_manager.invalidate.assert_not_called()


class TestScenesForExternalPublisherAdditional:
  """Extra binding / fan-out cases for publisher-centric attach."""

  def _build_controller(self, bindings=None):
    controller = SceneController.__new__(SceneController)
    controller.external_source_bindings = bindings or {}
    controller.external_source_pose_cache = MagicMock()
    controller.cache_manager = MagicMock()
    return controller

  def test_wgs84_fans_out_to_all_geo_scenes(self):
    geo1 = SimpleNamespace(uid='g1', trs_xyz_to_lla=object())
    geo2 = SimpleNamespace(uid='g2', trs_xyz_to_lla=object())
    plain = SimpleNamespace(uid='plain', trs_xyz_to_lla=None)
    controller = self._build_controller()
    controller.cache_manager.allScenes.return_value = [geo1, plain, geo2]

    scenes = controller._scenesForExternalPublisher(
      'drone-1', {'pose': {'reference_frame': 'wgs84'}}, 1.0)

    assert scenes == [geo1, geo2]

  def test_pose_omit_uses_live_cache_scenes(self):
    scene = SimpleNamespace(uid='cached-scene')
    controller = self._build_controller()
    controller.external_source_pose_cache.scenesWithLiveCache.return_value = [
      'cached-scene']
    controller.cache_manager.sceneWithID.return_value = scene

    scenes = controller._scenesForExternalPublisher('drone-1', {}, 10.0)

    assert scenes == [scene]
    controller.external_source_pose_cache.scenesWithLiveCache.assert_called_once_with(
      'drone-1', 10.0)


class TestTrustedScenePoseWithManualBinding:
  """Manual binding + trusted positioning source enables scene-frame ingest."""

  def test_bound_trusted_source_reaches_object_ingest(self):
    controller = SceneController.__new__(SceneController)
    controller.external_source_bindings = {'pos-1': frozenset({'scene-a'})}
    controller.trusted_positioning_sources = frozenset({'pos-1'})
    controller.identity_claim_registry = IdentityClaimRegistry()
    fake_pose = MagicMock()
    controller.external_source_pose_cache = MagicMock()
    controller.external_source_pose_cache.resolveMessage.return_value = (
      fake_pose, SimpleNamespace(cameras=None), None)

    def create_moving(jdata, source, pose, detection_type, when=None):
      objects = list(jdata.get('objects', []))
      if source.retrack:
        return objects, []
      return [], objects

    scene = SimpleNamespace(
      uid='scene-a',
      createMovingObjectsForSceneData=MagicMock(side_effect=create_moving),
      finishProcessing=MagicMock(),
    )
    controller.cache_manager = MagicMock()
    controller.cache_manager.sceneWithID.return_value = scene

    jdata = {
      'source_id': 'pos-1',
      'pose': {
        'reference_frame': 'scene',
        'translation': [1.0, 2.0, 0.0],
        'rotation': [0, 0, 0, 1],
      },
      'objects': [{'id': 't1', 'category': 'person', 'translation': [0, 0, 0]}],
    }
    scenes = controller._scenesForExternalPublisher('pos-1', jdata, 5.0)
    assert scenes == [scene]

    assert controller._handleExternalSourceObject(scene, jdata, 'person', 5.0) is True
    resolve_args = controller.external_source_pose_cache.resolveMessage.call_args
    assert resolve_args.args[:2] == (scene, 'pos-1')
    assert resolve_args.kwargs == {'trusted_scene_pose': True}
    assert scene.createMovingObjectsForSceneData.call_count == 2
    scene.finishProcessing.assert_called_once()


class TestHandleMovingObjectExternal:
  """DATA_EXTERNAL wiring in handleMovingObjectMessage (helpers tested elsewhere)."""

  def _build_controller(self):
    controller = SceneController.__new__(SceneController)
    controller.schema_val = MagicMock()
    controller.schema_val.validateMessage.return_value = True
    controller.ntp_server = 'ntp'
    controller.ntp_client = MagicMock()
    controller.last_time_sync = None
    controller.time_offset = 0
    controller.max_lag = 3600
    controller.rewrite_all_time = False
    controller.rewrite_bad_time = False
    controller.cache_manager = MagicMock()
    controller.cache_manager.sceneWithID.return_value = None
    controller.external_source_bindings = {}
    controller._handleExternalSourceObject = MagicMock(return_value=True)
    controller._scenesForExternalPublisher = MagicMock(return_value=[MagicMock()])
    controller.publishDetections = MagicMock()
    controller._moving_object_queue = queue.Queue()
    controller._moving_object_stop = threading.Event()
    return _set_failure_log_limiter(controller)

  def _external_message(self, scene_id, payload):
    message = MagicMock()
    message.topic = PubSub.formatTopic(
      PubSub.DATA_EXTERNAL, scene_id=scene_id, thing_type='person')
    message.payload = json.dumps(payload).encode('utf-8')
    return message

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_source_id_topic_mismatch_is_dropped(
    self, _mock_epoch, _mock_adjust, _mock_metrics
  ):
    controller = self._build_controller()
    message = self._external_message('drone-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'source_id': 'other-drone',
      'objects': [],
    })

    controller._processMovingObjectMessage(None, None, message)

    controller._scenesForExternalPublisher.assert_not_called()
    controller._handleExternalSourceObject.assert_not_called()
    controller.cache_manager.invalidate.assert_not_called()

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_matching_source_id_ingests_and_publishes(
    self, _mock_epoch, _mock_adjust, _mock_metrics
  ):
    controller = self._build_controller()
    scene = MagicMock()
    scene.uid = 'scene-a'
    scene.name = 'Scene A'
    scene.tracker.getUniqueIDCount.return_value = 1
    scene.tracker.currentObjects.return_value = ['obj']
    controller._scenesForExternalPublisher.return_value = [scene]
    message = self._external_message('drone-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'source_id': 'drone-1',
      'objects': [{'id': 't1'}],
    })

    controller._processMovingObjectMessage(None, None, message)

    controller._scenesForExternalPublisher.assert_called_once()
    controller._handleExternalSourceObject.assert_called_once()
    controller.publishDetections.assert_called_once()
    controller.cache_manager.invalidate.assert_not_called()

  @pytest.mark.parametrize('camera_observation', [False, True])
  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_drone_topic_publishes_person_observations(
    self, _mock_epoch, _mock_adjust, _mock_metrics, camera_observation
  ):
    controller = self._build_controller()
    scene = controller._scenesForExternalPublisher.return_value[0]
    scene.tracker.currentObjects.side_effect = lambda category: [category]
    observation = {'id': 'person-1', 'category': 'person', 'translation': [1, 2, 0]}
    payload = {
      'timestamp': '2026-01-01T00:00:00Z',
      'source_id': 'drone-1',
      'objects': [] if camera_observation else [observation],
    }
    if camera_observation:
      payload['cameras'] = [{'id': 'front', 'objects': [observation]}]
    message = self._external_message('drone-1', payload)
    message.topic = PubSub.formatTopic(
      PubSub.DATA_EXTERNAL, scene_id='drone-1', thing_type='drone')

    controller._processMovingObjectMessage(None, None, message)

    assert [call.args[3] for call in controller.publishDetections.call_args_list] == [
      'drone', 'person']
    assert [call.args[1] for call in controller.publishDetections.call_args_list] == [
      ['drone'], ['person']]

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_local_child_message_with_source_id_uses_hierarchy_path(
    self, _mock_epoch, _mock_adjust, _mock_metrics
  ):
    controller = self._build_controller()
    child_sender = MagicMock()
    child_sender.uid = 'child-1'
    scene = MagicMock()
    scene.uid = 'scene-a'
    scene.name = 'Scene A'
    scene.tracker.getUniqueIDCount.return_value = 1
    scene.tracker.currentObjects.return_value = ['obj']
    controller.cache_manager.sceneWithID.return_value = child_sender
    controller._handleChildSceneObject = MagicMock(return_value=(True, scene))
    controller._scenesForExternalPublisher.reset_mock()
    controller._handleExternalSourceObject.reset_mock()
    message = self._external_message('child-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'source_id': 'robot-01',
      'objects': [{'id': 't1'}],
    })

    controller.handleMovingObjectMessage(None, None, message)
    callback, callback_args, _ = controller._moving_object_queue.get_nowait()
    callback(*callback_args)

    controller._handleChildSceneObject.assert_called_once()
    args = controller._handleChildSceneObject.call_args.args

    assert args[0] == 'child-1'
    assert args[1]['source_id'] == 'robot-01'
    assert args[1]['objects'] == [{'id': 't1'}]
    assert args[1]['debug_hmo_start_time'] == 100.0
    assert args[2:] == ('person', 100.0)

    controller._scenesForExternalPublisher.assert_not_called()
    controller._handleExternalSourceObject.assert_not_called()
    controller.publishDetections.assert_called_once()

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_no_scene_binding_returns_without_invalidate(
    self, _mock_epoch, _mock_adjust, _mock_metrics
  ):
    controller = self._build_controller()
    controller._scenesForExternalPublisher.return_value = []
    message = self._external_message('drone-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'source_id': 'drone-1',
      'objects': [],
    })

    controller._processMovingObjectMessage(None, None, message)

    controller._handleExternalSourceObject.assert_not_called()
    controller.publishDetections.assert_not_called()
    controller.cache_manager.invalidate.assert_not_called()

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_ingest_failure_does_not_invalidate_cache(
    self, _mock_epoch, _mock_adjust, _mock_metrics
  ):
    controller = self._build_controller()
    scene = MagicMock()
    scene.name = 'Scene A'
    controller._scenesForExternalPublisher.return_value = [scene]
    controller._handleExternalSourceObject.return_value = False
    message = self._external_message('drone-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'source_id': 'drone-1',
      'objects': [],
    })

    controller._processMovingObjectMessage(None, None, message)

    controller.cache_manager.invalidate.assert_not_called()
    controller.publishDetections.assert_not_called()

  def _unknown_hierarchy_publisher(self):
    """Controller where the hierarchy path fails: publisher is neither a scene nor a remote child."""
    controller = self._build_controller()
    controller.cache_manager.sceneWithID.return_value = None
    controller.cache_manager.sceneWithRemoteChildID.return_value = None
    return controller

  def _send_hierarchy_messages(self, controller, publisher_id, count):
    message = self._external_message(publisher_id, {
      'timestamp': '2026-01-01T00:00:00Z',
      'objects': [],
    })
    for _ in range(count):
      controller._processMovingObjectMessage(None, None, message)

  @patch('controller.scene_controller.log')
  @patch('controller.scene_controller.time')
  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_unknown_hierarchy_publisher_never_invalidates(
    self, _mock_epoch, _mock_adjust, _mock_metrics, mock_time, mock_log
  ):
    controller = self._unknown_hierarchy_publisher()

    for window in range(3):
      mock_time.monotonic.return_value = 1000.0 + window * FAILURE_RATE_LIMIT_WINDOW_S
      self._send_hierarchy_messages(controller, 'does-not-exist', 20)

    controller.cache_manager.invalidate.assert_not_called()
    controller.publishDetections.assert_not_called()
    assert mock_log.error.call_count == 3

  @patch('controller.scene_controller.log')
  @patch('controller.scene_controller.time')
  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_throttled_failure_log_reports_suppressed_count(
    self, _mock_epoch, _mock_adjust, _mock_metrics, mock_time, mock_log
  ):
    controller = self._unknown_hierarchy_publisher()

    mock_time.monotonic.return_value = 1000.0
    self._send_hierarchy_messages(controller, 'does-not-exist', 20)
    mock_time.monotonic.return_value = 1000.0 + FAILURE_RATE_LIMIT_WINDOW_S
    self._send_hierarchy_messages(controller, 'does-not-exist', 1)

    messages = [c.args[0] for c in mock_log.error.call_args_list]
    assert messages == [
      "UNKNOWN SENDER: does-not-exist",
      "UNKNOWN SENDER: does-not-exist (+19 suppressed)",
    ]

  @patch('controller.scene_controller.log')
  @patch('controller.scene_controller.time')
  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_processing_failures_log_once_per_window_without_invalidating(
    self, _mock_epoch, _mock_adjust, _mock_metrics, mock_time, mock_log
  ):
    controller = self._build_controller()
    parent_scene = MagicMock()
    parent_scene.name = 'Parent'
    controller._handleChildSceneObject = MagicMock(return_value=(False, parent_scene))

    mock_time.monotonic.return_value = 1000.0
    self._send_hierarchy_messages(controller, 'child-1', 20)
    mock_time.monotonic.return_value = 1000.0 + FAILURE_RATE_LIMIT_WINDOW_S - 0.1
    self._send_hierarchy_messages(controller, 'child-1', 20)

    assert mock_log.error.call_count == 1
    controller.publishDetections.assert_not_called()

    mock_time.monotonic.return_value = 1000.0 + FAILURE_RATE_LIMIT_WINDOW_S
    self._send_hierarchy_messages(controller, 'child-1', 1)

    assert mock_log.error.call_count == 2
    controller.cache_manager.invalidate.assert_not_called()

  @patch('controller.scene_controller.log')
  @patch('controller.scene_controller.time')
  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_failing_publishers_are_logged_separately(
    self, _mock_epoch, _mock_adjust, _mock_metrics, mock_time, mock_log
  ):
    controller = self._build_controller()
    parent_scene = MagicMock()
    parent_scene.name = 'Parent'
    controller._handleChildSceneObject = MagicMock(return_value=(False, parent_scene))
    mock_time.monotonic.return_value = 1000.0

    self._send_hierarchy_messages(controller, 'child-a', 5)
    self._send_hierarchy_messages(controller, 'child-b', 5)

    assert mock_log.error.call_count == 2
    controller.cache_manager.invalidate.assert_not_called()

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_hierarchy_root_echo_none_is_ignored(
    self, _mock_epoch, _mock_adjust, _mock_metrics
  ):
    """Hierarchy messages (no source_id) that return (None, None) must not invalidate."""
    controller = self._build_controller()
    # Not a local no-parent scene, so the cheap early reject does not fire and
    # the ignore sentinel from _handleChildSceneObject still applies.
    controller.cache_manager.sceneWithID.return_value = None
    controller._handleChildSceneObject = MagicMock(return_value=(None, None))
    message = self._external_message('root-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'objects': [],
    })

    controller._processMovingObjectMessage(None, None, message)

    controller._handleChildSceneObject.assert_called_once()
    controller._scenesForExternalPublisher.assert_not_called()
    controller.cache_manager.invalidate.assert_not_called()
    controller.publishDetections.assert_not_called()

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_own_hierarchy_echo_rejected_before_heavy_work(
    self, mock_epoch, mock_adjust, _mock_metrics
  ):
    """Local scene with no parent: drop own external echo before NTP/schema."""
    controller = self._build_controller()
    controller.cache_manager.sceneWithID.return_value = SimpleNamespace(
      uid='root-1', parent=None)
    controller._handleChildSceneObject = MagicMock()
    message = self._external_message('root-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'objects': [],
    })

    controller._processMovingObjectMessage(None, None, message)

    controller.cache_manager.sceneWithID.assert_called_once_with('root-1')
    controller._handleChildSceneObject.assert_not_called()
    controller.schema_val.validateMessage.assert_not_called()
    mock_adjust.assert_not_called()
    mock_epoch.assert_not_called()
    controller._scenesForExternalPublisher.assert_not_called()
    controller.publishDetections.assert_not_called()
    controller.cache_manager.invalidate.assert_not_called()

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_local_child_hierarchy_echo_still_ingested(
    self, _mock_epoch, mock_adjust, _mock_metrics
  ):
    """Local child with a parent must still reach _handleChildSceneObject."""
    controller = self._build_controller()
    controller.cache_manager.sceneWithID.return_value = SimpleNamespace(
      uid='child-1', parent='parent-1')
    parent_scene = MagicMock()
    parent_scene.uid = 'parent-1'
    parent_scene.name = 'Parent'
    parent_scene.tracker.getUniqueIDCount.return_value = 0
    parent_scene.tracker.currentObjects.return_value = []
    controller._handleChildSceneObject = MagicMock(return_value=(True, parent_scene))
    message = self._external_message('child-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'objects': [],
    })

    controller._processMovingObjectMessage(None, None, message)

    controller._handleChildSceneObject.assert_called_once()
    mock_adjust.assert_called_once()
    controller.publishDetections.assert_called_once()

  @patch('controller.scene_controller.metrics')
  @patch('controller.scene_controller.adjust_time', return_value=(0.0, None))
  @patch('controller.scene_controller.get_epoch_time', return_value=100.0)
  def test_remote_child_hierarchy_ingest_succeeds_when_not_local(
    self, _mock_epoch, mock_adjust, _mock_metrics
  ):
    """Parent-side remote ingest: sceneWithID(child) is None so early reject
    must not fire; successful _handleChildSceneObject still publishes."""
    controller = self._build_controller()
    # Remote child is not a local scene on the parent controller.
    controller.cache_manager.sceneWithID.return_value = None
    parent_scene = MagicMock()
    parent_scene.uid = 'parent-1'
    parent_scene.name = 'Parent'
    parent_scene.tracker.getUniqueIDCount.return_value = 0
    parent_scene.tracker.currentObjects.return_value = []
    controller._handleChildSceneObject = MagicMock(return_value=(True, parent_scene))
    message = self._external_message('remote-child-1', {
      'timestamp': '2026-01-01T00:00:00Z',
      'objects': [],
    })

    controller._processMovingObjectMessage(None, None, message)

    controller.cache_manager.sceneWithID.assert_called_with('remote-child-1')
    controller._handleChildSceneObject.assert_called_once()
    mock_adjust.assert_called_once()
    controller.publishDetections.assert_called_once()
    controller.cache_manager.invalidate.assert_not_called()


class TestRateLimiter:
  """Per-key, windowed rate limiting used for failure-driven invalidation and logs."""

  @staticmethod
  def _at(mock_time, now):
    mock_time.monotonic.return_value = now

  @patch('controller.scene_controller.time')
  def test_allows_first_call_then_blocks_within_window(self, mock_time):
    limiter = RateLimiter(10)

    self._at(mock_time, 100.0)
    assert limiter.allow() == (True, 0)
    self._at(mock_time, 109.9)
    assert limiter.allow() == (False, 0)

  @patch('controller.scene_controller.time')
  def test_allows_again_once_window_elapsed(self, mock_time):
    limiter = RateLimiter(10)

    self._at(mock_time, 100.0)
    assert limiter.allow()[0] is True
    self._at(mock_time, 110.0)
    assert limiter.allow()[0] is True
    self._at(mock_time, 115.0)
    assert limiter.allow()[0] is False

  @patch('controller.scene_controller.time')
  def test_reports_calls_suppressed_since_last_allowed(self, mock_time):
    limiter = RateLimiter(10)

    self._at(mock_time, 100.0)
    limiter.allow('a')
    for _ in range(7):
      limiter.allow('a')
    self._at(mock_time, 110.0)
    assert limiter.allow('a') == (True, 7)
    self._at(mock_time, 120.0)
    assert limiter.allow('a') == (True, 0)

  @patch('controller.scene_controller.time')
  def test_keys_are_limited_independently(self, mock_time):
    limiter = RateLimiter(10)
    self._at(mock_time, 100.0)

    assert limiter.allow('a')[0] is True
    assert limiter.allow('b')[0] is True
    assert limiter.allow('a')[0] is False
    assert limiter.allow('b')[0] is False

  @patch('controller.scene_controller.time')
  def test_full_table_rejects_new_keys_and_keeps_active_cooldowns(self, mock_time):
    limiter = RateLimiter(10, max_keys=3)
    self._at(mock_time, 100.0)

    for key in range(3):
      assert limiter.allow(key)[0] is True
    # Cycling through more keys than fit must not evict live cooldowns.
    for _ in range(2):
      for key in range(50):
        assert limiter.allow(key)[0] is False

    assert len(limiter._entries) == 3
    self._at(mock_time, 109.9)
    for key in range(3):
      assert limiter.allow(key)[0] is False

    self._at(mock_time, 110.0)
    assert limiter.allow(0)[0] is True
    assert limiter.allow(3)[0] is True

  @patch('controller.scene_controller.time')
  def test_expired_keys_are_pruned_to_admit_new_keys(self, mock_time):
    limiter = RateLimiter(10, max_keys=2)
    self._at(mock_time, 100.0)
    limiter.allow('old')
    self._at(mock_time, 105.0)
    limiter.allow('recent')

    self._at(mock_time, 111.0)
    assert limiter.allow('new')[0] is True

    assert limiter.allow('recent')[0] is False
    assert set(limiter._entries) == {'recent', 'new'}


class TestSceneControllerShutdown:
  """Controller owns pose/identity sweep threads; shutdown must stop both."""

  def test_shutdown_stops_external_source_background_sweeps(self):
    controller = SceneController.__new__(SceneController)
    controller.external_source_pose_cache = MagicMock()
    controller.identity_claim_registry = MagicMock()
    controller._moving_object_stop = MagicMock()

    controller.shutdown()
    controller.shutdown()  # idempotent

    assert controller.external_source_pose_cache.stopBackgroundSweep.call_count == 2
    assert controller.identity_claim_registry.stopBackgroundSweep.call_count == 2


class TestUpdateSubscriptionsExternalWildcard:
  """Publisher-centric interim subscribe uses one external wildcard."""

  def test_subscribes_external_wildcard_once(self):
    controller = SceneController.__new__(SceneController)
    controller.cache_manager = MagicMock()
    scene = SimpleNamespace(uid='scene-1', cameras={}, sensors={})
    controller.cache_manager.allScenes.return_value = [scene]
    controller.pubsub = MagicMock()
    controller.subscribed = set()
    controller.subscribed_children = {}
    controller.root_cert = None

    controller.updateSubscriptions()

    expected = PubSub.formatTopic(
      PubSub.DATA_EXTERNAL, scene_id='+', thing_type='+')
    topics = {topic for topic, _cb in controller.subscribed}
    assert expected in topics
    # No per-scene inbox subscribe.
    assert PubSub.formatTopic(
      PubSub.DATA_EXTERNAL, scene_id='scene-1', thing_type='+') not in topics

  def test_service_mode_subscribes_to_ownership_wildcard(self):
    controller = SceneController.__new__(SceneController)
    controller.cache_manager = MagicMock()
    controller.cache_manager.allScenes.return_value = [
      SimpleNamespace(uid='scene-1', cameras={}, sensors={})]

    controller.pubsub = MagicMock()
    controller.subscribed = set()
    controller.subscribed_children = {}
    controller.root_cert = None
    controller.reid_ownership_mode = 'service'

    controller.updateSubscriptions()

    expected = PubSub.formatTopic(
      PubSub.DATA_REID_OWNERSHIP, scene_id='+', thing_type='+')
    assert expected in {topic for topic, _callback in controller.subscribed}

  def test_applies_local_child_transform(self):
    """Local ChildScene link transform must refresh child cameraPose on all axes."""
    from scene_common.transform import CameraPose

    controller = SceneController.__new__(SceneController)
    controller.cache_manager = MagicMock()
    parent = SimpleNamespace(
      uid='parent-1', cameras={}, sensors={}, children=['child'])
    child = SimpleNamespace(
      uid='child-1', cameras={}, sensors={}, retrack=True,
      cameraPose=CameraPose(
        {'translation': [0.0, 0.0, 0.0], 'rotation': [0.0, 0.0, 0.0],
         'scale': [1.0, 1.0, 1.0]}, None))
    controller.cache_manager.allScenes.return_value = [parent]
    controller.cache_manager.sceneWithID.side_effect = (
      lambda uid: child if uid == 'child-1' else None)
    # Distinct per-axis values so X/Y/Z are each verified on cameraPose.
    link_translation = [1.5, 2.5, 3.5]
    controller.cache_manager.data_source.getChildScenes.return_value = {
      'results': [{
        'child_type': 'local',
        'child': 'child-1',
        'retrack': False,
        'transform': {
          'translation': link_translation,
          'rotation': [0.0, 0.0, 0.0],
          'scale': [1.0, 1.0, 1.0],
        },
      }],
    }
    controller.pubsub = MagicMock()
    controller.subscribed = set()
    controller.subscribed_children = {}
    controller.root_cert = None

    controller.updateSubscriptions()

    assert child.retrack is False
    assert child.cameraPose is not None
    np.testing.assert_allclose(
      child.cameraPose.translation.asCartesianVector, link_translation, atol=1e-6)

  def test_local_child_without_transform_keeps_existing_pose(self):
    """Negative: missing transform in getChildScenes must not clear cameraPose."""
    from scene_common.transform import CameraPose

    controller = SceneController.__new__(SceneController)
    controller.cache_manager = MagicMock()
    parent = SimpleNamespace(
      uid='parent-1', cameras={}, sensors={}, children=['child'])
    existing_translation = [1.0, 2.0, 3.0]
    existing = CameraPose(
      {'translation': existing_translation, 'rotation': [0.0, 0.0, 0.0],
       'scale': [1.0, 1.0, 1.0]}, None)
    child = SimpleNamespace(
      uid='child-1', cameras={}, sensors={}, retrack=True, cameraPose=existing)
    controller.cache_manager.allScenes.return_value = [parent]
    controller.cache_manager.sceneWithID.side_effect = (
      lambda uid: child if uid == 'child-1' else None)
    controller.cache_manager.data_source.getChildScenes.return_value = {
      'results': [{
        'child_type': 'local',
        'child': 'child-1',
        'retrack': True,
      }],
    }
    controller.pubsub = MagicMock()
    controller.subscribed = set()
    controller.subscribed_children = {}
    controller.root_cert = None

    controller.updateSubscriptions()

    assert child.cameraPose is existing
    np.testing.assert_allclose(
      child.cameraPose.translation.asCartesianVector, existing_translation, atol=1e-6)


class TestSceneControllerRemoteChildParent:
  """Unit tests for remote-child parent injection and recovery (NEX-T21933)."""

  TEST_NAME = "NEX-T21933"

  def test_with_remote_child_parent_injects_when_missing(self):
    """Omits or null parent are filled from the enclosing scene uid."""
    info = {'remote_child_id': 'child-1', 'child_type': 'remote'}
    assert SceneController._withRemoteChildParent(info, 'parent-uid')['parent'] == 'parent-uid'
    assert SceneController._withRemoteChildParent(
      {'remote_child_id': 'child-1', 'parent': None}, 'parent-uid')['parent'] == 'parent-uid'

  def test_with_remote_child_parent_preserves_existing_parent(self):
    """Existing parent values are left unchanged."""
    info = {'remote_child_id': 'child-1', 'parent': 'already-set'}
    assert SceneController._withRemoteChildParent(info, 'other')['parent'] == 'already-set'

  def test_parent_uid_for_remote_child_finds_link(self):
    """Positive: scan of child-scene links returns the enclosing parent uid."""
    scene_controller = SceneController.__new__(SceneController)
    parent = SimpleNamespace(uid='parent-1')
    other = SimpleNamespace(uid='other-1')
    scene_controller.cache_manager = MagicMock()
    scene_controller.cache_manager.allScenes.return_value = [other, parent]
    scene_controller.cache_manager.data_source.getChildScenes.side_effect = (
      lambda uid: {
        'other-1': {'results': []},
        'parent-1': {'results': [
          {'remote_child_id': 'remote-abc', 'child_type': 'remote'},
        ]},
      }[uid]
    )

    assert scene_controller._parentUidForRemoteChild('remote-abc') == 'parent-1'

  def test_parent_uid_for_remote_child_returns_none_when_unlinked(self):
    """Negative: unknown remote_child_id yields None."""
    scene_controller = SceneController.__new__(SceneController)
    scene_controller.cache_manager = MagicMock()
    scene_controller.cache_manager.allScenes.return_value = [
      SimpleNamespace(uid='parent-1')]
    scene_controller.cache_manager.data_source.getChildScenes.return_value = {
      'results': [{'remote_child_id': 'someone-else', 'child_type': 'remote'}],
    }

    assert scene_controller._parentUidForRemoteChild('missing') is None

  def test_handle_child_scene_object_recovers_missing_parent(self):
    """Positive: DATA_EXTERNAL path recovers parent onto the cached remote scene."""
    scene_controller = SceneController.__new__(SceneController)
    parent_scene = MagicMock()
    parent_scene.processSceneData.return_value = True
    remote_sender = SimpleNamespace(
      parent=None, name='remote', cameraPose=object())

    scene_controller.cache_manager = MagicMock()
    scene_controller.cache_manager.sceneWithID.side_effect = (
      lambda uid: None if uid == 'remote-1' else parent_scene)
    scene_controller.cache_manager.sceneWithRemoteChildID.return_value = remote_sender
    scene_controller._parentUidForRemoteChild = MagicMock(return_value='parent-1')

    success, scene = scene_controller._handleChildSceneObject(
      'remote-1', {'objects': {}}, 'person', 1.0)

    assert success is True
    assert scene is parent_scene
    assert remote_sender.parent == 'parent-1'
    parent_scene.processSceneData.assert_called_once()

  def test_handle_child_scene_object_fails_when_parent_unrecoverable(self):
    """Negative: dropped (None, None) when no parent link can be recovered."""
    scene_controller = _set_failure_log_limiter(SceneController.__new__(SceneController))
    remote_sender = SimpleNamespace(
      parent=None, name='remote', cameraPose=object())

    scene_controller.cache_manager = MagicMock()
    scene_controller.cache_manager.sceneWithID.return_value = None
    scene_controller.cache_manager.sceneWithRemoteChildID.return_value = remote_sender
    scene_controller._parentUidForRemoteChild = MagicMock(return_value=None)

    success, scene = scene_controller._handleChildSceneObject(
      'remote-1', {'objects': {}}, 'person', 1.0)

    assert success is None
    assert scene is None
    assert remote_sender.parent is None
    scene_controller.cache_manager.invalidate.assert_not_called()

class TestChildSceneControllerCatalogs:
  """Catalog callback wiring for remote children (NEX-T21933)."""

  @staticmethod
  def _build_child():
    child = ChildSceneController.__new__(ChildSceneController)
    child.child_id = 'remote-child-1'
    child.child_name = 'Remote Child'
    child.child_link_uid = 'child-link-1'
    child.child_event_topic = 'event-topic'
    child.child_scene_topic = 'scene-topic'
    child.child_ownership_topic = PubSub.formatTopic(
      PubSub.DATA_REID_OWNERSHIP, scene_id=child.child_id, thing_type='+')
    child.client = MagicMock()
    child.parent_controller = MagicMock()
    child.parent_controller.cache_manager.data_source.updateChildScene.return_value = (
      SimpleNamespace(status_code=200, errors=[]))
    child._catalog_cache = {
      'tripwires': {'last_json': None, 'field': 'cached_tripwires', 'type_name': 'Tripwires'},
      'rois': {'last_json': None, 'field': 'cached_rois', 'type_name': 'Rois'},
      'sensors': {'last_json': None, 'field': 'cached_sensors', 'type_name': 'Sensors'},
    }
    return child

  @pytest.mark.parametrize(
    'catalog_type,field_name',
    [
      ('tripwires', 'cached_tripwires'),
      ('rois', 'cached_rois'),
      ('sensors', 'cached_sensors'),
    ],
  )
  def test_enqueue_catalog_uses_catalog_type_when_persisting(self, catalog_type, field_name):
    """Valid catalogs are persisted to their corresponding child-scene field."""
    child = self._build_child()
    catalog = [{'id': f'{catalog_type}-1'}]
    message = SimpleNamespace(topic='catalog-topic', payload=json.dumps(catalog).encode('utf-8'))

    child.enqueueCatalog(None, None, message, catalog_type)

    callback, queued_message = child.parent_controller.enqueueRemoteCallback.call_args.args
    assert queued_message is message
    callback(None, None, message)
    child.parent_controller.cache_manager.data_source.updateChildScene.assert_called_once_with(
      'child-link-1', {field_name: catalog})

  def test_subscriptions_bind_each_catalog_type(self):
    """Each MQTT callback retains its own catalog type instead of the final loop value."""
    child = self._build_child()

    child.onChildConnect(None, None, None, 0)

    callbacks = {
      call.args[0]: call.args[1]
      for call in child.client.addCallback.call_args_list
      if call.kwargs.get('qos') == 1
    }
    expected_topics = {
      PubSub.formatTopic(PubSub.DATA_CHILD_TRIPWIRES, scene_id=child.child_id): 'tripwires',
      PubSub.formatTopic(PubSub.DATA_CHILD_ROIS, scene_id=child.child_id): 'rois',
      PubSub.formatTopic(PubSub.DATA_CHILD_SENSORS, scene_id=child.child_id): 'sensors',
    }

    assert expected_topics.keys() <= callbacks.keys()
    for topic, catalog_type in expected_topics.items():
      child.parent_controller.enqueueRemoteCallback.reset_mock()
      callbacks[topic](None, None, MagicMock())
      callback = child.parent_controller.enqueueRemoteCallback.call_args.args[0]
      assert callback.keywords == {'catalog_type': catalog_type}

  def test_remote_ownership_snapshot_is_subscribed_and_relayed(self):
    child = self._build_child()

    child.onChildConnect(None, None, None, 0)
    child.client.addCallback.assert_any_call(
      child.child_ownership_topic, child.enqueueRemoteOwnershipSnapshot, qos=1)

    message = SimpleNamespace(topic=child.child_ownership_topic, payload=b'{}')
    child.enqueueRemoteOwnershipSnapshot(None, None, message)

    child.parent_controller.enqueueRemoteCallback.assert_called_once_with(
      child.parent_controller.handleReidOwnershipMessage, message)

  def test_invalid_catalog_payload_is_not_persisted(self):
    """Invalid catalog JSON is rejected without writing stale child data."""
    child = self._build_child()
    message = SimpleNamespace(topic='catalog-topic', payload=b'not-json')

    child.handleCatalog(None, None, message, 'tripwires')

    child.parent_controller.cache_manager.data_source.updateChildScene.assert_not_called()
