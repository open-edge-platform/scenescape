# SPDX-FileCopyrightText: 2022 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from robot_vision import tracking
import numpy as np
import unittest
from datetime import datetime, timedelta
import cv2

# The velocity process noise grows with speed and has a floor (see "Kalman filter settings" in
# controller/src/robot_vision/README.md), so a constant-velocity track follows the detection noise more
# closely than with the former isotropic process noise: 3 to 6 times the velocity error. The noise is
# seeded so the checks are deterministic; the worst of these tests is at about a third of the tolerance.
VELOCITY_TOLERANCE = 0.05  # m/s
NOISE_SEED = 1

def create_object_at_location(x : float = 0., y: float= 0., z : float= 0., yaw : float = 0., classification=np.full((1,), 1.0)):
  object_ = tracking.TrackedObject()
  object_.x = x
  object_.y = y
  object_.z = z
  object_.length = 1
  object_.width = 1
  object_.height = 1
  object_.yaw = yaw
  object_.classification = classification

  return object_

class TestTracking(unittest.TestCase):

  def test_constant_velocity_single_object(self):
    """
    Tests simple intersection
    """
    classification_data = tracking.ClassificationData(['Car', 'Bike', 'Pedestrian'])
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.default_process_noise = 0.00001
    tracker_config.default_measurement_noise = 0.001
    tracker_config.motion_models = [tracking.MotionModel.CV]

    tracker = tracking.MultipleObjectTracker(tracker_config)
    initial_timestamp = datetime.now()
    tracker.track([], initial_timestamp) # initialize tracker with zero objects
    step = 0.1 # step time in seconds
    total_time = 10.
    vx = 2.0
    vy = 1.0
    x0 = 0.
    y0 = 0.

    for t in np.arange(step, total_time, step): # initial time is step
      timestamp = initial_timestamp + timedelta(seconds = t)

      x = x0 + vx * t
      y = y0 + vy * t

      object_ = create_object_at_location(x=x, y=y, classification=classification_data.classification('Car', 1.0))
      tracker.track([object_], timestamp)

    tracked_objects = tracker.get_reliable_tracks()

    self.assertEqual(len(tracked_objects), 1)
    tracked_object = tracked_objects[0]
    self.assertAlmostEqual(tracked_object.vx, vx, places=3)
    self.assertAlmostEqual(tracked_object.vy, vy, places=3)



  def test_constant_velocity_single_object_with_noise(self):
    """
    Tests simple intersection
    """
    classification_data = tracking.ClassificationData(['Person', 'Robot', 'Marker', 'Object'])

    tracker_config = tracking.TrackManagerConfig()
    tracker_config.max_number_of_unreliable_frames = 10
    tracker_config.non_measurement_frames_dynamic = 20
    tracker_config.non_measurement_frames_static = 30
    tracker_config.default_process_noise = 1e-5
    tracker_config.default_measurement_noise = 1e-2
    tracker_config.init_state_covariance = 1
    tracker_config.motion_models = [tracking.MotionModel.CV, tracking.MotionModel.CA, tracking.MotionModel.CTRV]
    gating_radius = 1.0 # in meters
    tracker = tracking.MultipleObjectTracker(tracker_config, tracking.DistanceType.MultiClassEuclidean, gating_radius)
    initial_timestamp = datetime.now()
    tracker.track([], initial_timestamp) # initialize tracker with zero objects
    step = 0.1 # step time in seconds
    total_time = 10.
    vx = 2.0
    vy = 1.0
    x0 = 0.
    y0 = 0.

    mean = 0
    std_dev = 0.01
    rng = np.random.default_rng(NOISE_SEED)

    for t in np.arange(step, total_time, step): # initial time is step
      timestamp = initial_timestamp + timedelta(seconds = t)

      noise_x, noise_y = rng.normal(mean, std_dev, 2)

      x = x0 + vx * t + noise_x
      y = y0 + vy * t + noise_y

      object_ = create_object_at_location(x=x, y=y, classification=classification_data.classification('Person', 1.0))
      tracker.track([object_], timestamp)

    tracked_objects = tracker.get_reliable_tracks()

    self.assertEqual(len(tracked_objects), 1)
    tracked_object = tracked_objects[0]
    self.assertAlmostEqual(tracked_object.vx, vx, delta=VELOCITY_TOLERANCE)
    self.assertAlmostEqual(tracked_object.vy, vy, delta=VELOCITY_TOLERANCE)

  def test_constant_velocity_single_object_with_noise_use_track_distance_overload(self):
    """
    Tests simple intersection
    """
    classification_data = tracking.ClassificationData(['Person', 'Robot', 'Marker', 'Object'])

    tracker_config = tracking.TrackManagerConfig()
    tracker_config.max_number_of_unreliable_frames = 10
    tracker_config.non_measurement_frames_dynamic = 20
    tracker_config.non_measurement_frames_static = 30
    tracker_config.default_process_noise = 1e-5
    tracker_config.default_measurement_noise = 1e-3
    tracker_config.init_state_covariance = 1
    tracker_config.motion_models = [tracking.MotionModel.CV, tracking.MotionModel.CA, tracking.MotionModel.CTRV]
    gating_radius = 1.0 # in meters
    tracker = tracking.MultipleObjectTracker(tracker_config)
    initial_timestamp = datetime.now()
    tracker.track([], initial_timestamp) # initialize tracker with zero objects
    step = 0.1 # step time in seconds
    total_time = 10.
    vx = 2.0
    vy = 1.0
    x0 = 0.
    y0 = 0.

    mean = 0
    std_dev = 0.01
    rng = np.random.default_rng(NOISE_SEED)

    for t in np.arange(step, total_time, step): # initial time is step
      timestamp = initial_timestamp + timedelta(seconds = t)

      noise_x, noise_y = rng.normal(mean, std_dev, 2)

      x = x0 + vx * t + noise_x
      y = y0 + vy * t + noise_y

      object_ = create_object_at_location(x=x, y=y, classification=classification_data.classification('Person', 1.0))
      tracker.track([object_], timestamp, tracking.DistanceType.MultiClassEuclidean, gating_radius)

    tracked_objects = tracker.get_reliable_tracks()

    self.assertEqual(len(tracked_objects), 1)
    tracked_object = tracked_objects[0]
    self.assertAlmostEqual(tracked_object.vx, vx, delta=VELOCITY_TOLERANCE)
    self.assertAlmostEqual(tracked_object.vy, vy, delta=VELOCITY_TOLERANCE)

class TestMultiModelKalmanEstimator(unittest.TestCase):
  def test_constant_velocity_single_object_with_noise(self):
    classification_data = tracking.ClassificationData(['Car', 'Bike', 'Pedestrian'])

    initial_timestamp = datetime.now()
    estimator = tracking.MultiModelKalmanEstimator()
    step = 0.1 # step time in seconds
    total_time = 10.
    vx = 2.0
    vy = 1.0
    x0 = 0.
    y0 = 0.

    initial_estimate = create_object_at_location(x=x0, y=y0, classification=classification_data.classification('Car', 1.0))
    estimator.initialize(initial_estimate, initial_timestamp, motion_models=[tracking.MotionModel.CV]) # initialize tracker with zero objects
    mean = 0
    std_dev = 0.01
    rng = np.random.default_rng(NOISE_SEED)
    for t in np.arange(step, total_time, step): # initial time is step
      timestamp = initial_timestamp + timedelta(seconds = t)

      noise_x, noise_y = rng.normal(mean, std_dev, 2)

      x = x0 + vx * t + noise_x
      y = y0 + vy * t + noise_y

      object_ = create_object_at_location(x=x, y=y, classification=classification_data.classification('Car', 1.0))
      estimator.track(object_, timestamp)
    tracked_object = estimator.current_state()
    self.assertAlmostEqual(tracked_object.vx, vx, delta=VELOCITY_TOLERANCE)
    self.assertAlmostEqual(tracked_object.vy, vy, delta=VELOCITY_TOLERANCE)

  def testPredictFunctionDoubleAndTimestamp(self):
    estimator_a = tracking.MultiModelKalmanEstimator()
    estimator_b = tracking.MultiModelKalmanEstimator()

    t = 0.123561 # only valid up to microseconds
    initial_timestamp = datetime.now()
    new_object = create_object_at_location()
    timestamp = initial_timestamp + timedelta(seconds = t)

    estimator_a.initialize(new_object, initial_timestamp)
    estimator_b.initialize(new_object, initial_timestamp)

    estimator_a.predict(timestamp)
    estimator_b.predict(t)

    self.assertEqual(estimator_a.timestamp().timestamp(), estimator_b.timestamp().timestamp())

class TestTrackManager(unittest.TestCase):
  def test_track_manager_with_one_track(self):
    initial_timestamp = datetime.now()
    classification_data = tracking.ClassificationData(['Car', 'Bike', 'Pedestrian'])
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.default_process_noise = 1e-5
    tracker_config.default_measurement_noise = 1e-2
    tracker_config.motion_models = [tracking.MotionModel.CV]

    track_manager = tracking.TrackManager(tracker_config)
    initial_timestamp = datetime.now()

    step = 0.1 # step time in seconds
    total_time = 10.
    vx = 2.0
    vy = 1.0
    x0 = 0.
    y0 = 0.

    object_ = create_object_at_location(x=x0, y=y0, classification=classification_data.classification('Car', 1.0))
    track_id = track_manager.create_track(object_, initial_timestamp)

    mean = 0
    std_dev = 0.01
    rng = np.random.default_rng(NOISE_SEED)

    for t in np.arange(step, total_time, step): # initial time is step
      timestamp = initial_timestamp + timedelta(seconds = t)

      noise_x, noise_y = rng.normal(mean, std_dev, 2)

      x = x0 + vx * t + noise_x
      y = y0 + vy * t + noise_y

      object_ = create_object_at_location(x=x, y=y, classification=classification_data.classification('Car', 1.0))
      track_manager.predict(timestamp)
      track_manager.set_measurement(track_id, object_)
      track_manager.correct()

    tracked_objects = track_manager.get_reliable_tracks()

    self.assertEqual(len(tracked_objects), 1)
    tracked_object = tracked_objects[0]
    self.assertAlmostEqual(tracked_object.vx, vx, delta=VELOCITY_TOLERANCE)
    self.assertAlmostEqual(tracked_object.vy, vy, delta=VELOCITY_TOLERANCE)

    # set track as suspended, reliable tracks should be empty now
    track_manager.suspend_track(tracked_object.id)
    self.assertEqual(len(track_manager.get_reliable_tracks()), 0)

    # the suspended track keeps its state
    suspended_tracks = track_manager.get_suspended_tracks()
    self.assertEqual(len(suspended_tracks), 1)
    suspended_track = suspended_tracks[0]

    self.assertEqual(suspended_track.id, tracked_object.id)
    self.assertAlmostEqual(suspended_track.x, tracked_object.x, places=5)
    self.assertAlmostEqual(suspended_track.y, tracked_object.y, places=5)
    self.assertAlmostEqual(suspended_track.vx, tracked_object.vx, places=5)
    self.assertAlmostEqual(suspended_track.vy, tracked_object.vy, places=5)
    self.assertAlmostEqual(suspended_track.ax, tracked_object.ax, places=5)
    self.assertAlmostEqual(suspended_track.ay, tracked_object.ay, places=5)
    self.assertAlmostEqual(suspended_track.yaw, tracked_object.yaw, places=5)
    self.assertAlmostEqual(suspended_track.width, tracked_object.width, places=5)
    self.assertAlmostEqual(suspended_track.height, tracked_object.height, places=5)
    self.assertAlmostEqual(suspended_track.length, tracked_object.length, places=5)

    track_manager.delete_track(tracked_object.id)

    # track is no longer part of the TrackManager
    self.assertFalse(track_manager.has_id(tracked_object.id))
    self.assertEqual(len(track_manager.get_tracks()), 0)

class TestMatchFunction(unittest.TestCase):
  def test_match_single_objects(self):
    classification_data = tracking.ClassificationData(['Car', 'Bike', 'Pedestrian'])

    track_00 = create_object_at_location(x=0, y=0, classification=classification_data.classification('Car', 0.9))
    track_01 = create_object_at_location(x=10, y=10, classification=classification_data.classification('Car', 0.9))

    # distance greater than 1
    measurement_00 = create_object_at_location(x=-1, y=1, classification=classification_data.classification('Car', 0.9))
    # distance is less than 1
    measurement_01 = create_object_at_location(x=10.5, y=9.5, classification=classification_data.classification('Car', 0.9))
    # invalid measurement
    measurement_02 = create_object_at_location(x=5.0, y=5.0, classification=classification_data.classification('Car', 0.9))

    # test first with a threshold greater than 1.0
    assignments, unassigned_tracks, unanssigend_objects = tracking.match([track_00, track_01], [measurement_00, measurement_01, measurement_02], threshold=10.0)

    # all objects should be assigned
    for k, (track_idx, measurement_idx) in enumerate(assignments):
      self.assertTrue(track_idx == k)
      self.assertTrue(measurement_idx == k)
    self.assertTrue(len(unassigned_tracks) == 0)
    self.assertTrue(len(unanssigend_objects) == 1)

    # test with a threshold less or equal than 1.0
    assignments, unassigned_tracks, unanssigend_objects = tracking.match([track_00, track_01], [measurement_00, measurement_01, measurement_02], threshold=1.0)

    # Only the second object will be matched
    self.assertTrue(assignments[0][0] == 1)
    self.assertTrue(assignments[0][1] == 1)
    self.assertTrue(len(unassigned_tracks) == 1)
    self.assertTrue(len(unanssigend_objects) == 2)

  def test_chi2_threshold(self):
    self.assertAlmostEqual(tracking.chi2_threshold(0.99), 9.21034, places=3)
    self.assertAlmostEqual(tracking.chi2_threshold(0.99, 3), 11.3449, places=3)
    self.assertAlmostEqual(tracking.chi2_threshold(0.95, 3), 7.81473, places=3)

  def test_position_mahalanobis_prefers_motion_axis(self):
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.motion_models = [tracking.MotionModel.CV]
    tracker_config.default_process_noise = 1e-4
    tracker_config.default_measurement_noise = 0.2
    tracker_config.init_state_covariance = 1.0

    manager = tracking.TrackManager(tracker_config)
    seed = create_object_at_location()
    seed.vx = 5.0
    seed.vy = 0.0

    timestamp = datetime.now()
    track_id = manager.create_track(seed, timestamp)

    # predict() drops pending measurements, so measure after it. 2 s of measurements let the
    # isotropic initial velocity variance settle below the along-track process noise.
    for _ in range(20):
      timestamp += timedelta(milliseconds=100)
      manager.predict(timestamp)
      seed.x += 0.5
      manager.set_measurement(track_id, seed)
      manager.correct()
      seed = manager.get_tracks()[0]

    timestamp += timedelta(milliseconds=1000)
    manager.predict(timestamp)
    track = manager.get_tracks()[0]

    cov = np.array(track.measurement_covariance, dtype=float)
    s00 = float(cov[0, 0])
    s11 = float(cov[1, 1])
    self.assertGreater(s00, 1.5 * s11)

    mean = np.array(track.measurement_mean, dtype=float).ravel()
    pred_x = float(mean[0])
    pred_y = float(mean[1])
    chi2_gate = tracking.chi2_threshold(0.99, 3)

    ahead = create_object_at_location(x=pred_x + 2.0, y=pred_y)
    lateral = create_object_at_location(x=pred_x, y=pred_y + 2.0)

    def assigned_measurements(measurements, threshold):
      assignments, _, _ = tracking.match(
        [track], measurements, tracking.DistanceType.PositionMahalanobis, threshold, 10.0)
      return [measurement for _, measurement in assignments]

    # Equal Euclidean distance, both inside a wide gate: the matcher takes the along-track
    # detection, the lower cost.
    self.assertEqual(assigned_measurements([lateral, ahead], 100.0), [1])
    # At chi2(0.99, 2) the along-track detection is inside the gate and the lateral one outside.
    self.assertEqual(assigned_measurements([ahead], chi2_gate), [0])
    self.assertEqual(assigned_measurements([lateral], chi2_gate), [])

  def test_constructor_max_radius_applies_to_convenience_track(self):
    """The track() overloads without a distance type use the constructor's max_radius_m."""
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.motion_models = [tracking.MotionModel.CV]
    first = create_object_at_location(x=0.0, y=0.0)
    second = create_object_at_location(x=1.5, y=0.0)
    start = datetime.now()
    for max_radius_m, expected_tracks in [(float('inf'), 1), (1.0, 2)]:
      with self.subTest(max_radius_m=max_radius_m):
        tracker = tracking.MultipleObjectTracker(
          tracker_config, tracking.DistanceType.Euclidean, 5.0, max_radius_m=max_radius_m)
        tracker.track([first], start)
        tracker.track([second], start + timedelta(seconds=0.1))
        self.assertEqual(len(tracker.get_tracks()), expected_tracks)

  def test_position_mahalanobis_fuses_multi_camera_detections(self):
    """Cross-camera birth clustering must fuse in meters under PositionMahalanobis.

    Raw detections lack track predictedMeasurementCov; Mahalanobis on detection-
    detection matching would treat them as near-delta and fail to merge the same
    object seen ~1.3 m apart by two cameras (duplicate frozen tracks).

    Birth clustering uses a fixed ~2 m Euclidean radius (legacy scale), not the
    Mahalanobis max_radius_m ceiling, so a 10 m association ceiling does not
    over-merge nearby people at birth.
    """
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.motion_models = [tracking.MotionModel.CV]
    tracker_config.default_process_noise = 1e-4
    tracker_config.default_measurement_noise = 0.2
    tracker_config.init_state_covariance = 1.0

    chi2_gate = tracking.chi2_threshold(0.99, 3)
    tracker = tracking.MultipleObjectTracker(
      tracker_config, tracking.DistanceType.PositionMahalanobis, chi2_gate)
    tracker.update_tracker_params(10)

    cam0 = create_object_at_location(x=7.11, y=7.67)
    cam0.length = cam0.width = cam0.height = 0.5
    cam1 = create_object_at_location(x=7.91, y=6.69)
    cam1.length = cam1.width = cam1.height = 0.5

    tracker.track(
      [[cam0], [cam1]],
      datetime.now(),
      tracking.DistanceType.PositionMahalanobis,
      chi2_gate,
      0.5,
      10.0,
    )
    self.assertEqual(
      len(tracker.get_tracks()),
      1,
      'cross-camera detections of one object must birth a single track',
    )
    track = tracker.get_tracks()[0]
    self.assertAlmostEqual(track.x, 0.5 * (cam0.x + cam1.x), places=5)
    self.assertAlmostEqual(track.y, 0.5 * (cam0.y + cam1.y), places=5)

    # Beyond the fixed birth radius (~2 m) must not fuse even when max_radius_m
    # is a wide Mahalanobis ceiling (10 m).
    tracker2 = tracking.MultipleObjectTracker(
      tracker_config, tracking.DistanceType.PositionMahalanobis, chi2_gate)
    tracker2.update_tracker_params(10)
    beyond_birth = create_object_at_location(x=7.11 + 3.0, y=7.67)
    beyond_birth.length = beyond_birth.width = beyond_birth.height = 0.5
    tracker2.track(
      [[cam0], [beyond_birth]],
      datetime.now(),
      tracking.DistanceType.PositionMahalanobis,
      chi2_gate,
      0.5,
      10.0,
    )
    self.assertEqual(
      len(tracker2.get_tracks()),
      2,
      'birth clustering must stay at ~2 m, not follow max_radius_m=10',
    )
    self.assertEqual(tracking.DEFAULT_BIRTH_CLUSTER_RADIUS_M, 2.0)

    # A wider birth_cluster_radius_m fuses them.
    tracker3 = tracking.MultipleObjectTracker(
      tracker_config, tracking.DistanceType.PositionMahalanobis, chi2_gate)
    tracker3.update_tracker_params(10)
    tracker3.track(
      [[cam0], [beyond_birth]],
      datetime.now(),
      tracking.DistanceType.PositionMahalanobis,
      chi2_gate,
      0.5,
      10.0,
      birth_cluster_radius_m=3.5,
    )
    self.assertEqual(len(tracker3.get_tracks()), 1)

  def test_multi_camera_detections_fuse_into_one_track(self):
    """Cross-camera birth clustering must fuse one object into a single track with averaged geometry."""
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.motion_models = [tracking.MotionModel.CV]
    tracker_config.default_process_noise = 1e-4
    tracker_config.default_measurement_noise = 0.2
    tracker_config.init_state_covariance = 1.0

    tracker = tracking.MultipleObjectTracker(
      tracker_config, tracking.DistanceType.Euclidean, 2.0)
    tracker.update_tracker_params(10)

    cam0 = create_object_at_location(x=7.11, y=7.67)
    cam0.length = cam0.width = cam0.height = 0.5
    cam1 = create_object_at_location(x=7.91, y=6.69)
    cam1.length = cam1.width = cam1.height = 0.5

    tracker.track(
      [[cam0], [cam1]],
      datetime.now(),
      tracking.DistanceType.Euclidean,
      2.0,
      0.5,
    )
    self.assertEqual(
      len(tracker.get_tracks()),
      1,
      'cross-camera detections of one object must birth a single track',
    )
    track = tracker.get_tracks()[0]
    self.assertAlmostEqual(track.x, 0.5 * (cam0.x + cam1.x), places=5)
    self.assertAlmostEqual(track.y, 0.5 * (cam0.y + cam1.y), places=5)

  def test_multi_camera_track_update_averages_world_position(self):
    """Track updates must average geometry across cameras, not last-camera wins."""
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.motion_models = [tracking.MotionModel.CV]
    tracker_config.default_process_noise = 1e-4
    tracker_config.default_measurement_noise = 0.2
    tracker_config.init_state_covariance = 1.0
    tracker_config.max_number_of_unreliable_frames = 0

    tracker = tracking.MultipleObjectTracker(
      tracker_config, tracking.DistanceType.Euclidean, 5.0)
    tracker.update_tracker_params(10)

    cam0 = create_object_at_location(x=7.11, y=7.67)
    cam0.length = cam0.width = cam0.height = 0.5
    cam1 = create_object_at_location(x=7.91, y=6.69)
    cam1.length = cam1.width = cam1.height = 0.5
    mid_x = 0.5 * (cam0.x + cam1.x)
    mid_y = 0.5 * (cam0.y + cam1.y)

    ts = datetime.now()
    tracker.track([[cam0], [cam1]], ts, tracking.DistanceType.Euclidean, 5.0, 0.5, 10.0)
    ts += timedelta(milliseconds=100)
    tracker.track([[cam0], [cam1]], ts, tracking.DistanceType.Euclidean, 5.0, 0.5, 10.0)

    track = tracker.get_tracks()[0]
    self.assertAlmostEqual(track.x, mid_x, delta=0.15)
    self.assertAlmostEqual(track.y, mid_y, delta=0.15)

class TestMeasurementNoiseCovariance(unittest.TestCase):
  """Per-detection measurement noise R exposed as TrackedObject.measurement_noise_covariance."""

  @staticmethod
  def _diagonal_noise(var_x, var_y, rest=0.2):
    noise = np.eye(7) * rest
    noise[0, 0] = var_x
    noise[1, 1] = var_y
    return noise

  def test_defaults_to_none_and_round_trips(self):
    object_ = tracking.TrackedObject()
    self.assertIsNone(object_.measurement_noise_covariance)

    noise = self._diagonal_noise(0.5, 2.0)
    noise[0, 1] = 0.2
    noise[1, 0] = 0.1  # slightly asymmetric input is stored symmetrized
    object_.measurement_noise_covariance = noise

    stored = object_.measurement_noise_covariance
    expected = 0.5 * (noise + noise.T)
    np.testing.assert_allclose(stored, expected)
    stored[0, 0] = 99.0  # the getter returns a copy
    np.testing.assert_allclose(object_.measurement_noise_covariance, expected)

    object_.measurement_noise_covariance = None
    self.assertIsNone(object_.measurement_noise_covariance)

  def test_rejects_invalid_matrices(self):
    object_ = tracking.TrackedObject()
    valid = np.eye(7)
    object_.measurement_noise_covariance = valid
    with self.assertRaisesRegex(ValueError, 'finite'):
      object_.measurement_noise_covariance = np.full((7, 7), np.nan)
    with self.assertRaisesRegex(ValueError, 'positive definite'):
      object_.measurement_noise_covariance = -np.eye(7)
    with self.assertRaisesRegex(ValueError, 'positive definite'):
      object_.measurement_noise_covariance = np.zeros((7, 7))
    with self.assertRaisesRegex(ValueError, '7x7'):
      object_.measurement_noise_covariance = np.eye(3)
    # A rejected assignment leaves the previous R in place.
    np.testing.assert_allclose(object_.measurement_noise_covariance, valid)

  def test_multi_camera_birth_fuses_by_measurement_noise(self):
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.motion_models = [tracking.MotionModel.CV]
    tracker_config.default_process_noise = 1e-4
    tracker_config.default_measurement_noise = 0.2
    tracker_config.max_number_of_unreliable_frames = 0
    tracker = tracking.MultipleObjectTracker(
      tracker_config, tracking.DistanceType.Euclidean, 2.0)

    # cam0 is sharp along x and blurry along y, cam1 the opposite.
    cam0 = create_object_at_location(x=7.11, y=7.67)
    cam0.measurement_noise_covariance = self._diagonal_noise(0.01, 4.0)
    cam1 = create_object_at_location(x=7.91, y=6.69)
    cam1.measurement_noise_covariance = self._diagonal_noise(4.0, 0.01)

    tracker.track([[cam0], [cam1]], datetime.now(), tracking.DistanceType.Euclidean, 2.0, 0.5, 10.0)

    tracks = tracker.get_tracks()
    self.assertEqual(len(tracks), 1)
    self.assertAlmostEqual(tracks[0].x, (7.11 / 0.01 + 7.91 / 4.0) / (1 / 0.01 + 1 / 4.0), places=9)
    self.assertAlmostEqual(tracks[0].y, (7.67 / 4.0 + 6.69 / 0.01) / (1 / 4.0 + 1 / 0.01), places=9)
    self.assertIsNone(tracks[0].measurement_noise_covariance)

class TestClassification(unittest.TestCase):
  def test_classification_functions(self):
    classification_data = tracking.ClassificationData(['Car', 'Bike', 'Pedestrian'])

    self.assertEqual(classification_data.get_class(classification_data.classification('Car')), 'Car')
    self.assertEqual(classification_data.get_class(classification_data.classification('Bike')), 'Bike')
    self.assertEqual(classification_data.get_class(classification_data.classification('Pedestrian')), 'Pedestrian')

    self.assertAlmostEqual(tracking.classification.similarity([1,0,0], [1,0,0]), 1.0)
    self.assertAlmostEqual(tracking.classification.similarity([1,0,0], [0,0,1]), 0.0)

    car_measurement = np.array([0.8,0.1,0.1])
    bike_measurement = np.array([0.1,0.8,0.1])
    pedestrian_measurement = np.array([0.1,0.1,0.8])

    self.assertEqual(classification_data.get_class(car_measurement), "Car")
    self.assertEqual(classification_data.get_class(bike_measurement), "Bike")
    self.assertEqual(classification_data.get_class(pedestrian_measurement), "Pedestrian")

    classification = classification_data.classification('Car', 0.8)
    self.assertAlmostEqual(classification[0], 0.8)
    self.assertAlmostEqual(classification[1], 0.1)
    self.assertAlmostEqual(classification[2], 0.1)

class TestComputePixelsToMeterPlane(unittest.TestCase):
  @staticmethod
  def reference_computePixelsToMeterPlane(x: float, y: float, width: float, height: float,
                              cameraintrinsicsmatrix: np.ndarray, distortionmatrix: np.ndarray) -> tuple[float, float, float, float]:
    """
    ! Convert pixel coordinates to undistorted normalized image coordinates using camera intrinsics and distortion matrices.
      Compute the undistorted coordinates for the given pixel point and its opposite corner.

    @param   x                        X-coordinate of the top-left corner of the pixel region (in pixels).
    @param   y                        Y-coordinate of the top-left corner of the pixel region (in pixels).
    @param   width                    Width of the pixel region (in pixels).
    @param   height                   Height of the pixel region (in pixels).
    @param   cameraintrinsicsmatrix   Camera intrinsics matrix as a numpy array.
    @param   distortionmatrix         Distortion coefficients matrix as a numpy array.

    @return  Tuple containing:
         - X-coordinate of the undistorted point (in normalized image coordinates).
         - Y-coordinate of the undistorted point (in normalized image coordinates).
         - Width of the undistorted region (in normalized image coordinates).
         - Height of the undistorted region (in normalized image coordinates).
    """
    pxpoint = np.array([x, y], dtype='float64').reshape(-1, 1, 2)
    pt = cv2.undistortPoints(pxpoint, cameraintrinsicsmatrix, distortionmatrix)
    oppositepxpoint = np.array([x + width, y + height], dtype='float64').reshape(-1, 1, 2)
    opppt = cv2.undistortPoints(oppositepxpoint, cameraintrinsicsmatrix, distortionmatrix)
    return pt[0][0][0], pt[0][0][1], opppt[0][0][0] - pt[0][0][0], opppt[0][0][1] - pt[0][0][1]

  def test_reference_vs_cpp_implementation(self):
    """
    Test that the reference Python implementation and the C++ implementation
    produce the same results for pixel to meter plane conversion.
    """
    # Test camera intrinsics matrix (3x3)
    intrinsics = np.array([[800.0, 0.0, 320.0],
                          [0.0, 800.0, 240.0],
                          [0.0, 0.0, 1.0]], dtype=np.float64)

    # Test distortion coefficients (k1, k2, p1, p2, k3)
    distortion = np.array([0.1, -0.2, 0.01, -0.005, 0.05], dtype=np.float64)

    # Test cases with different pixel coordinates and bounding box sizes
    test_cases = [
      # (x, y, width, height)
      (100, 150, 50, 100),
      (0, 0, 1, 1),
      (320, 240, 100, 80),  # Center of image
      (50.5, 75.3, 25.7, 30.2),  # Fractional coordinates
      (600, 400, 20, 40),
      (10, 10, 200, 300),
      (250, 300, 80, 60)
    ]

    for x, y, width, height in test_cases:
      with self.subTest(x=x, y=y, width=width, height=height):
        # Get results from reference Python implementation
        ref_result = self.reference_computePixelsToMeterPlane(
          x, y, width, height, intrinsics, distortion
        )

        # Get results from C++ implementation
        cpp_result = tracking.compute_pixels_to_meter_plane(
          x, y, width, height, intrinsics, distortion
        )

        # Compare results with small tolerance for floating point precision
        tolerance = 1e-6
        self.assertAlmostEqual(ref_result[0], cpp_result[0], delta=tolerance,
                              msg=f"X coordinate mismatch for ({x}, {y}, {width}, {height})")
        self.assertAlmostEqual(ref_result[1], cpp_result[1], delta=tolerance,
                              msg=f"Y coordinate mismatch for ({x}, {y}, {width}, {height})")
        self.assertAlmostEqual(ref_result[2], cpp_result[2], delta=tolerance,
                              msg=f"Width mismatch for ({x}, {y}, {width}, {height})")
        self.assertAlmostEqual(ref_result[3], cpp_result[3], delta=tolerance,
                              msg=f"Height mismatch for ({x}, {y}, {width}, {height})")

  def test_non_contiguous_inputs_match_contiguous(self):
    """Transposed, sliced and Fortran-ordered inputs must give the same result as C-contiguous ones."""
    intrinsics = np.array([[800.0, 0.0, 320.0],
                           [0.0, 810.0, 240.0],
                           [0.0, 0.0, 1.0]], dtype=np.float64)
    distortion = np.array([0.1, -0.2, 0.01, -0.005, 0.05], dtype=np.float64)
    expected = tracking.compute_pixels_to_meter_plane(100, 150, 50, 100, intrinsics, distortion)

    padded = np.zeros((3, 6))
    padded[:, ::2] = intrinsics
    wide = np.zeros(10)
    wide[::2] = distortion
    variants = {
      "transposed": (np.ascontiguousarray(intrinsics.T).T, distortion),
      "fortran": (np.asfortranarray(intrinsics), distortion),
      "strided": (padded[:, ::2], wide[::2]),
      "float32": (intrinsics.astype(np.float32), distortion.astype(np.float32)),
    }
    for name, (k, d) in variants.items():
      with self.subTest(variant=name):
        self.assertFalse(k.flags.c_contiguous and name != "float32")
        result = tracking.compute_pixels_to_meter_plane(100, 150, 50, 100, k, d)
        batch = tracking.compute_pixels_to_meter_plane_batch([(100, 150, 50, 100)], k, d)
        np.testing.assert_allclose(result, expected, atol=1e-9)
        np.testing.assert_allclose(batch[0], expected, atol=1e-9)

  def test_batch_vs_single_implementation(self):
    """
    Test that the batch processing function produces the same results as
    calling the single function multiple times.
    """
    # Test camera intrinsics matrix (3x3)
    intrinsics = np.array([[800.0, 0.0, 320.0],
                          [0.0, 800.0, 240.0],
                          [0.0, 0.0, 1.0]], dtype=np.float64)

    # Test distortion coefficients (k1, k2, p1, p2, k3)
    distortion = np.array([0.1, -0.2, 0.01, -0.005, 0.05], dtype=np.float64)

    # Test cases with different pixel coordinates and bounding box sizes
    test_bboxes = [
      (100, 150, 50, 100),
      (0, 0, 1, 1),
      (320, 240, 100, 80),  # Center of image
      (50.5, 75.3, 25.7, 30.2),  # Fractional coordinates
      (600, 400, 20, 40),
      (10, 10, 200, 300),
      (250, 300, 80, 60)
    ]

    # Get results from single function calls
    single_results = []
    for x, y, width, height in test_bboxes:
      result = tracking.compute_pixels_to_meter_plane(
        x, y, width, height, intrinsics, distortion
      )
      single_results.append(result)

    # Get results from batch function
    batch_results = tracking.compute_pixels_to_meter_plane_batch(
      test_bboxes, intrinsics, distortion
    )

    # Compare results
    self.assertEqual(len(single_results), len(batch_results),
                     "Batch and single results should have same length")

    tolerance = 1e-6
    for i, (single_result, batch_result) in enumerate(zip(single_results, batch_results)):
      x, y, width, height = test_bboxes[i]
      with self.subTest(bbox_index=i, bbox=(x, y, width, height)):
        self.assertAlmostEqual(single_result[0], batch_result[0], delta=tolerance,
                              msg=f"X coordinate mismatch for bbox {i}: ({x}, {y}, {width}, {height})")
        self.assertAlmostEqual(single_result[1], batch_result[1], delta=tolerance,
                              msg=f"Y coordinate mismatch for bbox {i}: ({x}, {y}, {width}, {height})")
        self.assertAlmostEqual(single_result[2], batch_result[2], delta=tolerance,
                              msg=f"Width mismatch for bbox {i}: ({x}, {y}, {width}, {height})")
        self.assertAlmostEqual(single_result[3], batch_result[3], delta=tolerance,
                              msg=f"Height mismatch for bbox {i}: ({x}, {y}, {width}, {height})")

  def test_batch_empty_list(self):
    """
    Test that the batch function handles empty input correctly.
    """
    # Test camera intrinsics matrix (3x3)
    intrinsics = np.array([[800.0, 0.0, 320.0],
                          [0.0, 800.0, 240.0],
                          [0.0, 0.0, 1.0]], dtype=np.float64)

    # Test distortion coefficients (k1, k2, p1, p2, k3)
    distortion = np.array([0.1, -0.2, 0.01, -0.005, 0.05], dtype=np.float64)

    # Test with empty list
    empty_bboxes = []
    results = tracking.compute_pixels_to_meter_plane_batch(
      empty_bboxes, intrinsics, distortion
    )

    self.assertEqual(len(results), 0, "Empty input should return empty results")
    self.assertIsInstance(results, list, "Result should be a list")


class TestNonPlanarTracking(unittest.TestCase):
  """Tracking beyond the ground plane: filter must follow measured z and yaw."""

  def _tracker_config(self):
    tracker_config = tracking.TrackManagerConfig()
    tracker_config.max_number_of_unreliable_frames = 0
    tracker_config.non_measurement_frames_dynamic = 20
    tracker_config.non_measurement_frames_static = 30
    tracker_config.default_process_noise = 1e-5
    tracker_config.default_measurement_noise = 1e-3
    tracker_config.init_state_covariance = 1.0
    tracker_config.motion_models = [tracking.MotionModel.CV]
    return tracker_config

  def test_mot_follows_climbing_z_and_yaw(self):
    """Positive: MOT track state tracks a staircase-like (x, y, z, yaw) path."""
    classification_data = tracking.ClassificationData(['Person'])
    tracker = tracking.MultipleObjectTracker(
      self._tracker_config(), tracking.DistanceType.Euclidean, 2.0)
    initial_timestamp = datetime.now()
    tracker.track([], initial_timestamp)

    step = 0.1
    total_time = 5.0
    vx, vy, vz = 0.4, 0.2, 0.4
    x0 = y0 = z0 = 0.0
    # Align measured yaw with velocity heading so orientation gating accepts it.
    yaw = float(np.arctan2(vy, vx))

    for t in np.arange(step, total_time, step):
      timestamp = initial_timestamp + timedelta(seconds=t)
      x = x0 + vx * t
      y = y0 + vy * t
      z = z0 + vz * t
      obj = create_object_at_location(
        x=x, y=y, z=z, yaw=yaw,
        classification=classification_data.classification('Person', 1.0))
      obj.z_measured = True
      # Orienting measurement so UKF correct applies yaw (not zero innovation).
      # Assign the full dict — pybind setitem on the returned map is not sticky.
      obj.attributes = {'has_orientation': 'true'}
      tracker.track([obj], timestamp)

    tracks = tracker.get_reliable_tracks()
    self.assertEqual(len(tracks), 1)
    tracked = tracks[0]
    expected_t = total_time - step
    expected_z = z0 + vz * expected_t
    self.assertAlmostEqual(tracked.x, x0 + vx * expected_t, delta=0.15)
    self.assertAlmostEqual(tracked.y, y0 + vy * expected_t, delta=0.15)
    self.assertAlmostEqual(tracked.z, expected_z, delta=0.2)
    self.assertAlmostEqual(tracked.vz, vz, delta=0.15)
    self.assertAlmostEqual(tracked.yaw, yaw, delta=0.2)

  def test_estimator_updates_z_from_measurements(self):
    """Positive: UKF correct pulls state z toward changing measurements."""
    classification_data = tracking.ClassificationData(['Person'])
    estimator = tracking.MultiModelKalmanEstimator()
    initial_timestamp = datetime.now()
    seed = create_object_at_location(
      x=0.0, y=0.0, z=0.0,
      classification=classification_data.classification('Person', 1.0))
    estimator.initialize(
      seed, initial_timestamp, process_noise=1e-5, measurement_noise=1e-3,
      motion_models=[tracking.MotionModel.CV])

    step = 0.1
    vz = 0.5
    for t in np.arange(step, 4.0, step):
      timestamp = initial_timestamp + timedelta(seconds=t)
      measurement = create_object_at_location(
        x=t, y=0.0, z=vz * t,
        classification=classification_data.classification('Person', 1.0))
      measurement.z_measured = True
      estimator.track(measurement, timestamp)

    state = estimator.current_state()
    expected_z = vz * (4.0 - step)
    self.assertAlmostEqual(state.z, expected_z, delta=0.2)
    self.assertAlmostEqual(state.vz, vz, delta=0.15)

  def test_predict_integrates_vz_without_measurement(self):
    """Coasting predict integrates z via vz (and holds yaw when w=0)."""
    classification_data = tracking.ClassificationData(['Person'])
    estimator = tracking.MultiModelKalmanEstimator()
    initial_timestamp = datetime.now()
    seed = create_object_at_location(
      x=0.0, y=0.0, z=2.5, yaw=0.3,
      classification=classification_data.classification('Person', 1.0))
    seed.vz = 0.5
    estimator.initialize(
      seed, initial_timestamp, process_noise=1e-5, measurement_noise=1e-3,
      motion_models=[tracking.MotionModel.CV])

    coast_dt = 2.0
    coast_time = initial_timestamp + timedelta(seconds=coast_dt)
    estimator.predict(coast_time)
    state = estimator.current_state()
    self.assertAlmostEqual(state.z, 2.5 + 0.5 * coast_dt, delta=0.05)
    self.assertAlmostEqual(state.vz, 0.5, delta=0.05)
    self.assertAlmostEqual(state.yaw, 0.3, places=3)

  def test_constant_z_does_not_drift_up(self):
    """Negative: planar measurements with fixed z stay near that height with |vz|≈0."""
    classification_data = tracking.ClassificationData(['Person'])
    tracker = tracking.MultipleObjectTracker(
      self._tracker_config(), tracking.DistanceType.Euclidean, 2.0)
    initial_timestamp = datetime.now()
    tracker.track([], initial_timestamp)

    step = 0.1
    fixed_z = 0.0
    for t in np.arange(step, 5.0, step):
      timestamp = initial_timestamp + timedelta(seconds=t)
      obj = create_object_at_location(
        x=t, y=0.1 * t, z=fixed_z,
        classification=classification_data.classification('Person', 1.0))
      tracker.track([obj], timestamp)

    tracks = tracker.get_reliable_tracks()
    self.assertEqual(len(tracks), 1)
    self.assertAlmostEqual(tracks[0].z, fixed_z, delta=0.05)
    self.assertAlmostEqual(tracks[0].vz, 0.0, delta=0.05)

  def test_euclidean_association_separates_stacked_floors(self):
    """Same XY at different Z must not match within a 2 m Euclidean gate once both sides measured z."""
    track = create_object_at_location(x=1.0, y=2.0, z=0.0)
    same_floor = create_object_at_location(x=1.0, y=2.0, z=0.1)
    upper_floor = create_object_at_location(x=1.0, y=2.0, z=3.0)
    for obj in (track, same_floor, upper_floor):
      obj.z_measured = True

    assignments, _, _ = tracking.match(
      [track], [same_floor, upper_floor],
      tracking.DistanceType.Euclidean, 2.0, 2.0)
    self.assertEqual(len(assignments), 1)
    self.assertEqual(assignments[0], (0, 0))

    assignments, _, _ = tracking.match(
      [track], [upper_floor],
      tracking.DistanceType.Euclidean, 2.0, 2.0)
    self.assertEqual(len(assignments), 0)

  def test_euclidean_association_ignores_z_without_measured_z(self):
    """A planar detection (ground point, no measured z) matches on x and y whatever its z."""
    track = create_object_at_location(x=1.0, y=2.0, z=0.0)
    upper_floor = create_object_at_location(x=1.0, y=2.0, z=3.0)
    measured_upper_floor = create_object_at_location(x=1.0, y=2.0, z=3.0)
    measured_upper_floor.z_measured = True

    for detection in (upper_floor, measured_upper_floor):
      assignments, _, _ = tracking.match(
        [track], [detection], tracking.DistanceType.Euclidean, 2.0, 2.0)
      self.assertEqual(assignments, [(0, 0)])

  def test_mot_coasts_climbing_z_without_measurements(self):
    """After a climb, empty frames continue z via estimated vz."""
    classification_data = tracking.ClassificationData(['Person'])
    tracker = tracking.MultipleObjectTracker(
      self._tracker_config(), tracking.DistanceType.Euclidean, 2.0)
    initial_timestamp = datetime.now()
    tracker.track([], initial_timestamp)

    step = 0.1
    vz = 0.4
    last_t = step
    for t in np.arange(step, 3.0, step):
      last_t = float(t)
      timestamp = initial_timestamp + timedelta(seconds=last_t)
      obj = create_object_at_location(
        x=0.4 * last_t, y=0.0, z=vz * last_t,
        classification=classification_data.classification('Person', 1.0))
      obj.z_measured = True
      tracker.track([obj], timestamp)

    tracks = tracker.get_reliable_tracks()
    self.assertEqual(len(tracks), 1)
    z_at_coast = tracks[0].z
    vz_at_coast = tracks[0].vz
    self.assertAlmostEqual(vz_at_coast, vz, delta=0.15)

    coast_s = 1.5
    coast_time = initial_timestamp + timedelta(seconds=last_t + coast_s)
    tracker.track([], coast_time)
    tracks = tracker.get_reliable_tracks()
    self.assertEqual(len(tracks), 1)
    self.assertAlmostEqual(tracks[0].z, z_at_coast + vz_at_coast * coast_s, delta=0.25)
    self.assertAlmostEqual(tracks[0].vz, vz_at_coast, delta=0.15)

  def test_is_dynamic_includes_vertical_velocity(self):
    obj = create_object_at_location()
    obj.vx = obj.vy = obj.vz = 0.0
    obj.z_measured = False
    self.assertFalse(obj.isDynamic())
    obj.vz = 1.1
    self.assertFalse(obj.isDynamic())
    obj.z_measured = True
    self.assertTrue(obj.isDynamic())
    obj.vx = 0.5
    obj.vz = 0.5
    self.assertFalse(obj.isDynamic())
    obj.z_measured = False
    obj.vx = 1.1
    obj.vz = 0.0
    self.assertTrue(obj.isDynamic())

  def test_planar_correct_after_measured_does_not_pull_z(self):
    """Planar UKF updates omit z only after the track has sticky measured z."""
    planar = create_object_at_location(x=1.0, y=2.0, z=0.0)
    measured = create_object_at_location(x=1.0, y=2.0, z=1.2)
    measured.z_measured = True

    estimator = tracking.MultiModelKalmanEstimator()
    timestamp = datetime.now()
    estimator.initialize(
      measured, timestamp, process_noise=1e-5, measurement_noise=1e-3,
      motion_models=[tracking.MotionModel.CV])
    self.assertTrue(estimator.current_state().z_measured)
    self.assertAlmostEqual(estimator.current_state().z, 1.2, places=6)

    for frame in range(5):
      timestamp = timestamp + timedelta(milliseconds=100)
      estimator.predict(timestamp)
      planar.x = 1.0 + 0.1 * (frame + 1)
      estimator.correct(planar)
      state = estimator.current_state()
      self.assertTrue(state.z_measured)
      self.assertAlmostEqual(state.z, 1.2, delta=0.2)
      self.assertAlmostEqual(state.vz, 0.0, delta=0.15)

  def test_sticky_measured_z_keeps_height_through_planar_handover(self):
    classification_data = tracking.ClassificationData(['Person'])
    tracker = tracking.MultipleObjectTracker(
      self._tracker_config(), tracking.DistanceType.Euclidean, 2.0)
    initial_timestamp = datetime.now()
    tracker.track([], initial_timestamp)

    step = 0.1
    vz = 0.5
    climb_s = 3.0
    planar_frames = 10
    last_t = step
    for t in np.arange(step, climb_s, step):
      last_t = float(t)
      timestamp = initial_timestamp + timedelta(seconds=last_t)
      obj = create_object_at_location(
        x=1.4 * last_t, y=0.0, z=vz * last_t,
        classification=classification_data.classification('Person', 1.0))
      obj.z_measured = True
      tracker.track([obj], timestamp)

    tracks = tracker.get_reliable_tracks()
    self.assertEqual(len(tracks), 1)
    self.assertTrue(tracks[0].z_measured)
    z_at_handover = tracks[0].z
    vz_at_handover = tracks[0].vz
    self.assertGreater(z_at_handover, 1.0)
    track_id = tracks[0].id

    for frame in range(planar_frames):
      t = climb_s + step * (frame + 1)
      timestamp = initial_timestamp + timedelta(seconds=t)
      planar = create_object_at_location(
        x=1.4 * t, y=0.0, z=0.0,
        classification=classification_data.classification('Person', 1.0))
      planar.z_measured = False
      tracker.track([planar], timestamp)

    tracks = tracker.get_reliable_tracks()
    self.assertEqual(len(tracks), 1)
    self.assertEqual(tracks[0].id, track_id)
    self.assertTrue(tracks[0].z_measured)
    # Planar corrects omit z, so height coasts with vz instead of falling to the ground point.
    self.assertAlmostEqual(
      tracks[0].z, z_at_handover + vz_at_handover * planar_frames * step, delta=0.45)
    self.assertGreater(tracks[0].z, 1.0)

  def test_vertical_speed_alone_uses_dynamic_coast_timeout(self):
    def run_coast(climbing):
      config = self._tracker_config()
      config.non_measurement_frames_dynamic = 3
      config.non_measurement_frames_static = 20
      tracker = tracking.MultipleObjectTracker(config, tracking.DistanceType.Euclidean, 2.0)
      timestamp = datetime.now()
      tracker.track([], timestamp)
      step = 0.1
      for t in np.arange(step, 2.0, step):
        timestamp = timestamp + timedelta(seconds=step)
        obj = create_object_at_location(
          x=0.0, y=0.0, z=(1.2 * float(t) if climbing else 0.0))
        obj.z_measured = climbing
        tracker.track([obj], timestamp)
      self.assertEqual(len(tracker.get_tracks()), 1)
      if climbing:
        self.assertTrue(tracker.get_tracks()[0].isDynamic())
      else:
        self.assertFalse(tracker.get_tracks()[0].isDynamic())
      for _ in range(5):
        timestamp = timestamp + timedelta(milliseconds=100)
        tracker.track([], timestamp)
      return len(tracker.get_tracks())

    self.assertEqual(run_coast(True), 0)
    self.assertEqual(run_coast(False), 1)
