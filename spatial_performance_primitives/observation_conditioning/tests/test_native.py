# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The native wrappers (`_native.py`) and the extension API (design §5.6, §5.8, §5.9): inputs,
shapes and dtypes, map views and their lifetime, errors, `patch.object`, the GIL and threads."""

import gc
import sys
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from observation_conditioning import constants  # noqa: E402
from oc_corpus import backends, baseline  # noqa: E402
from oc_corpus.capture import build_reasoner, tensor_mesh  # noqa: E402
from oc_corpus.ocb import read_ocb  # noqa: E402
from oc_corpus.scenarios import FLAGS, UP, MeshBuilder, look_at, observations, pinhole  # noqa: E402

native = backends.native()
cpp = native._cpp
Reference, ReferenceDepthMap = backends.reference()

ARRAYS, META = read_ocb(Path(__file__).resolve().parent / "data" / "mvp-original.ocb")


def scenario(name="occluder_box"):
  return baseline.load_scenario(ARRAYS, META, name)


def fresh(obs):
  return {key: value.copy() for key, value in obs.items()}


def plane_mesh(z=0.0, half=20.0):
  builder = MeshBuilder()
  builder.floor(z=z, half=half)
  return builder.result()


# ---------------------------------------------------------------- tables

def test_compiled_constants_match_constants_py():
  table = {name: value for name, value in vars(constants).items() if name.isupper()}
  assert cpp.CONSTANTS == table
  for name, value in table.items():
    assert type(cpp.CONSTANTS[name]) is type(value), name


def test_decision_flags_match_the_reference():
  from observation_conditioning.amodal_reasoner import DECISION_FLAGS
  assert native.DECISION_FLAGS == DECISION_FLAGS == FLAGS


# ---------------------------------------------------------------- meshes and cameras

def test_mesh_inputs_give_the_same_geometry():
  s = scenario()
  geometries = [native.scene_geometry(tensor_mesh(s.vertices, s.indices)),
                native.scene_geometry((s.vertices.astype(np.float64), s.indices.astype(np.int64)))]
  geometries.append(native.scene_geometry(geometries[0]))
  assert geometries[2] is geometries[0]
  dirs = np.array([[1.0, 0.0, -0.3], [0.0, 0.0, 1.0]], dtype=np.float32)
  origin = s.pose[:3, 3].astype(np.float32)
  first = geometries[0].cast(origin, dirs)
  for geometry in geometries[1:]:
    assert (geometry.num_vertices, geometry.num_triangles) == (len(s.vertices), len(s.indices))
    for a, b in zip(geometry.cast(origin, dirs), first):
      np.testing.assert_array_equal(a, b)


@pytest.mark.parametrize("mesh, error", [
  ([[0, 0, 0]], TypeError),
  ((np.zeros((3, 3)), np.array([[0.0, 1.0, 2.0]])), TypeError),
  ((np.zeros((3, 3)), np.array([[0, 1, -1]])), ValueError),
  ((np.zeros((3, 3)), np.array([[0, 1, 3]])), ValueError),
  ((np.zeros((3, 3)), np.array([[0, 1, 2**32]])), ValueError),
  ((np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)), ValueError),
  ((np.full((3, 3), np.nan), np.array([[0, 1, 2]])), ValueError),
  ((np.zeros((3, 2)), np.array([[0, 1, 2]])), ValueError),
])
def test_invalid_meshes_are_rejected(mesh, error):
  with pytest.raises(error):
    native.scene_geometry(mesh)


def _reasoner(K=None, pose=None, width=96, height=72, up=UP, mesh=None, num_layers=1):
  return native.AmodalReasoner(
    mesh=plane_mesh() if mesh is None else mesh, rwc_z_up=up,
    camera_intrinsics=pinhole(width, height, 80.0) if K is None else K,
    camera_extrinsics=look_at([-6.0, 0.0, 4.0], [2.0, 0.0, 0.5]) if pose is None else pose,
    width=width, height=height, num_layers=num_layers)


def test_a_3x4_intrinsics_with_a_zero_column_is_the_3x3_one():
  k = pinhole(96, 72, 80.0)
  np.testing.assert_array_equal(_reasoner(K=np.hstack((k, np.zeros((3, 1))))).depth_map.t_hit_map,
                                _reasoner(K=k).depth_map.t_hit_map)


@pytest.mark.parametrize("kwargs, match", [
  ({"K": np.hstack((pinhole(96, 72, 80.0), np.ones((3, 1))))}, "zero last column"),
  ({"K": np.eye(2)}, "3x3 or 3x4"),
  ({"K": np.zeros((3, 3))}, "Singular"),
  ({"pose": np.eye(4)[:3]}, "4x4"),
  ({"pose": np.diag([1.0, 1.0, 0.0, 1.0])}, "Singular"),
  ({"pose": np.vstack((np.eye(4)[:3], [0.0, 0.0, 1.0, 1.0]))}, "bottom row"),
  ({"width": 0}, "image size"),
  ({"height": -3}, "image size"),
  ({"up": [0.0, 0.0, 0.0]}, "world_up"),
  ({"up": [0.0, np.nan, 1.0]}, "world_up"),
  ({"up": [0.0, 1.0]}, "3 components"),
  ({"num_layers": 0}, "num_layers"),
])
def test_invalid_cameras_and_options_raise_value_error(kwargs, match):
  with pytest.raises(ValueError, match=match):
    _reasoner(**kwargs)


# ---------------------------------------------------------------- DepthMap

@pytest.mark.parametrize("layers", [1, 3])
def test_depth_map_shapes_dtypes_and_populate(layers):
  s = scenario("peeled_layers")
  depth_map = native.DepthMap(s.K, s.pose, tensor_mesh(s.vertices, s.indices), s.width, s.height,
                              num_layers=layers)
  points = np.array([[2.0, 0.0, 0.5], [2.0, 0.5, 0.0], [-100.0, 0.0, 0.0]])
  layer_shape = () if layers == 1 else (layers,)

  assert depth_map.t_hit_map is None and depth_map.normal_map is None
  t_hit, normals = depth_map.query(points)  # before the bake: misses, as the reference
  assert t_hit.shape == (3, *layer_shape) and normals.shape == (3, *layer_shape, 3)
  assert np.isinf(t_hit).all() and np.isnan(normals).all()

  depth_map.populate()
  t_map, n_map = depth_map.t_hit_map, depth_map.normal_map
  assert t_map.shape == (s.height, s.width, *layer_shape) and t_map.dtype == np.float32
  assert n_map.shape == (s.height, s.width, *layer_shape, 3) and n_map.dtype == np.float32
  assert not t_map.flags.writeable and not n_map.flags.writeable
  with pytest.raises(ValueError, match="read-only"):
    t_map[0, 0] = 1.0
  depth_map.populate()  # baked once
  assert depth_map.t_hit_map is t_map

  t_hit, normals = depth_map.query(points)
  assert t_hit.dtype == normals.dtype == np.float64
  assert t_hit.shape == (3, *layer_shape) and normals.shape == (3, *layer_shape, 3)
  reference = ReferenceDepthMap(s.K, s.pose, tensor_mesh(s.vertices, s.indices), s.width,
                                s.height, num_layers=layers)
  reference.populate()
  for actual, expected in zip(depth_map.query(points), reference.query(points)):
    np.testing.assert_array_equal(actual, expected)


def test_query_rejects_points_that_are_not_rows_of_three():
  depth_map = _reasoner().depth_map
  with pytest.raises(ValueError, match="points: expected shape"):
    depth_map.query(np.zeros((4, 2)))
  unbaked = native.DepthMap(pinhole(8, 8, 8.0), np.eye(4), plane_mesh(), 8, 8)
  with pytest.raises(ValueError, match="world_points"):
    unbaked.query(np.zeros(3))


def test_cast_np_follows_the_reference_before_and_after_populate():
  s = scenario("occluder_box")
  mesh = tensor_mesh(s.vertices, s.indices)
  depth_map = native.DepthMap(s.K, s.pose, mesh, s.width, s.height)
  reference = ReferenceDepthMap(s.K, s.pose, mesh, s.width, s.height)
  rng = np.random.default_rng(0)
  dirs = rng.normal(size=(4, 5, 3)) + [1.0, 0.0, -0.5]
  dirs /= np.linalg.norm(dirs, axis=-1, keepdims=True)
  origins = rng.uniform(-1.0, 1.0, (4, 5, 3)) + s.pose[:3, 3]
  for args in ((dirs,), (dirs, origins), (dirs, origins[0, 0]), (dirs[0], None)):
    for _ in range(2):
      normals, t_hit = depth_map.cast_np(*args)
      expected_normals, expected_t = reference.cast_np(*args)
      assert normals.dtype == t_hit.dtype == np.float32
      np.testing.assert_array_equal(t_hit, expected_t)
      np.testing.assert_array_equal(normals, expected_normals)
      depth_map.populate()
  with pytest.raises(ValueError, match="dir_vecs"):
    depth_map.cast_np(np.zeros((3, 2)))


def test_map_views_keep_the_native_maps_alive():
  s = scenario("occluder_box")
  reasoner = build_reasoner(s, native.AmodalReasoner)
  view = reasoner.depth_map.normal_map
  expected = view.copy()
  del reasoner
  gc.collect()
  # Reuse the freed memory, if it were freed: same-size maps of another scene.
  others = [_reasoner(mesh=plane_mesh(z=float(z))) for z in range(1, 4)]
  np.testing.assert_array_equal(view, expected)
  assert others


def test_the_reasoner_owns_one_depth_map():
  reasoner = _reasoner()
  assert reasoner.depth_map._map is not None
  assert reasoner.depth_map.get_scene() is reasoner.depth_map.scene
  for attribute in ("rwc_z_up", "mesh", "debug", "trace"):
    assert hasattr(reasoner, attribute)


# ---------------------------------------------------------------- generate

def test_generate_returns_float64_arrays_and_leaves_the_input_unchanged():
  s = scenario()
  reasoner = build_reasoner(s, native.AmodalReasoner)
  obs = fresh(s.observations)
  depth, var = reasoner.generate(obs)
  assert depth.dtype == var.dtype == np.float64
  assert depth.shape == var.shape == (len(obs["depth_est"]),)
  for key, value in obs.items():
    np.testing.assert_array_equal(value, s.observations[key])
  empty = {key: value[:0] for key, value in obs.items()}
  for result in reasoner.generate(empty):
    assert result.shape == (0,) and result.dtype == np.float64


def test_generate_converts_other_dtypes_at_the_boundary():
  s = scenario()
  reasoner = build_reasoner(s, native.AmodalReasoner)
  expected = reasoner.generate(fresh(s.observations))
  wide = {key: value.astype(np.float64) for key, value in s.observations.items()}
  wide["mu"] = s.observations["mu"][0]  # one origin, broadcast
  for actual, value in zip(reasoner.generate(wide), expected):
    np.testing.assert_array_equal(actual, value)


@pytest.mark.parametrize("key, value, error", [
  ("ray", np.zeros((2, 3), np.float32), ValueError),
  ("Sigma", np.zeros((9, 3, 2), np.float32), ValueError),
  ("depth_est", np.zeros(3, np.float32), ValueError),
  ("mu", np.zeros((9, 2)), ValueError),
])
def test_generate_rejects_mismatched_shapes(key, value, error):
  s = scenario()
  obs = fresh(s.observations)
  obs[key] = value
  with pytest.raises(error):
    build_reasoner(s, native.AmodalReasoner).generate(obs)


def test_generate_needs_the_reference_keys():
  s = scenario()
  obs = fresh(s.observations)
  del obs["Sigma"]
  with pytest.raises(KeyError):
    build_reasoner(s, native.AmodalReasoner).generate(obs)


@pytest.mark.parametrize("key, index, value", [
  ("depth_est", (0,), np.nan), ("depth_est", (1,), np.inf), ("depth_hi", (2,), np.nan),
  ("Sigma", (0, 1, 1), np.inf), ("ray", (3,), 0.0), ("ray", (4, 0), np.nan),
  ("mu", (5, 2), np.inf),
])
def test_generate_rejects_non_finite_observations(key, index, value):
  """The reference returns NaN there and the Observation Processor raises ValueError."""
  s = scenario()
  reasoner = build_reasoner(s, native.AmodalReasoner)
  obs = fresh(s.observations)
  obs[key][index] = value
  with pytest.raises(ValueError, match="finite"):
    reasoner.generate(obs)


def test_an_infinite_depth_hi_is_valid_input():
  s = scenario()
  obs = fresh(s.observations)
  obs["depth_hi"][:] = np.inf
  depth, var = build_reasoner(s, native.AmodalReasoner).generate(obs)
  assert np.isfinite(depth).all() and np.isfinite(var).all()


def test_debug_trace_has_the_reference_decision_keys_and_beta():
  s = scenario("occluder_face")
  reference = build_reasoner(s, Reference)
  reference.debug = True
  with warnings.catch_warnings(), np.errstate(all="ignore"):
    warnings.simplefilter("ignore")
    reference.generate(fresh(s.observations))
  reasoner = build_reasoner(s, native.AmodalReasoner)
  reasoner.generate(fresh(s.observations))
  assert reasoner.trace == {}
  reasoner.debug = True
  reasoner.generate(fresh(s.observations))
  decisions = reasoner.trace["decisions"]
  assert decisions.keys() == reference.trace["decisions"].keys()
  assert decisions["flags"].dtype == np.uint16
  assert reasoner.trace["beta"].shape == (len(s.observations["depth_est"]),)


def test_patch_object_works_on_the_wrappers():
  s = scenario()
  reasoner = build_reasoner(s, native.AmodalReasoner)
  with patch.object(reasoner, "generate", wraps=reasoner.generate) as generate:
    reasoner.generate(fresh(s.observations))
  generate.assert_called_once()
  with patch.object(native.DepthMap, "cast_np", return_value=("normals", "t_hit")):
    assert reasoner.depth_map.cast_np(np.zeros((1, 3))) == ("normals", "t_hit")


# ---------------------------------------------------------------- extension API

def test_devices():
  assert cpp.Device.default_instance() is cpp.Device.default_instance()
  device = cpp.Device("avx2", build_threads=2)
  assert (device.max_isa, device.build_threads) == ("avx2", 2)
  vertices, indices = plane_mesh()
  assert cpp.SceneGeometry(vertices, indices, device).num_triangles == 2
  with pytest.raises(ValueError, match="max_isa"):
    cpp.Device("avx9000")
  with pytest.raises(ValueError, match="build_threads"):
    cpp.Device(build_threads=-1)


def test_extension_arguments_are_strict():
  vertices, indices = plane_mesh()
  geometry = cpp.SceneGeometry(vertices, indices)
  with pytest.raises(TypeError):
    cpp.SceneGeometry(vertices.astype(np.float64), indices)  # no silent narrowing
  camera = cpp.CameraModel(pinhole(8, 6, 8.0), np.eye(4), 8, 6)
  np.testing.assert_array_equal(camera.K, pinhole(8, 6, 8.0))
  np.testing.assert_array_equal(camera.pose, np.eye(4))
  assert (camera.width, camera.height) == (8, 6)
  with pytest.raises(ValueError, match="K: expected shape \\(3, 3\\)"):
    cpp.CameraModel(np.eye(4), np.eye(4), 8, 6)
  with pytest.raises(ValueError, match="pose_inv"):
    cpp.CameraModel(np.eye(3), np.eye(4), 8, 6, pose_inv=np.eye(3))
  with pytest.raises(ValueError, match="max_map_bytes"):
    cpp.DepthMap(geometry, camera, max_map_bytes=8 * 6 * 16 - 1)
  depth_map = cpp.DepthMap(geometry, camera, num_layers=2, max_threads=1)
  assert (depth_map.width, depth_map.height, depth_map.layers) == (8, 6, 2)
  assert depth_map.camera.width == 8
  with pytest.raises(ValueError, match="origins: expected shape \\(5, 3\\)"):
    depth_map.cast(np.zeros((4, 3), np.float32), np.zeros((5, 3), np.float32))
  with pytest.raises(ValueError, match="null geometry"):
    cpp.DepthMap(None, camera)


def test_condition_options_do_not_change_results():
  s = scenario("random_fuzz")
  geometry = native.scene_geometry((s.vertices, s.indices))
  camera = native.camera_model(s.K, s.pose, s.width, s.height)
  obs = s.observations
  args = (obs["ray"], obs["Sigma"], obs["depth_est"], obs["depth_hi"])
  results = [cpp.AmodalReasoner(geometry, camera, UP, max_threads=threads,
                                parallel_threshold=threshold).condition(*args, origins=obs["mu"])
             for threads, threshold in ((0, 64), (1, 1), (3, 1), (0, 10**6))]
  for depth, var in results[1:]:
    np.testing.assert_array_equal(depth, results[0][0])
    np.testing.assert_array_equal(var, results[0][1])
  reasoner = cpp.AmodalReasoner(geometry, camera, UP)
  np.testing.assert_array_equal(reasoner.world_up, UP)
  without_origins = reasoner.condition(*args)  # camera origin: the corpus mu is that origin
  np.testing.assert_array_equal(without_origins[0], results[0][0])


# ---------------------------------------------------------------- threads and the GIL

def _large_batch(n):
  rng = np.random.default_rng(7)
  centroids = np.column_stack((rng.uniform(-1.0, 7.5, n), rng.uniform(-5.0, 5.0, n),
                               rng.uniform(0.3, 2.2, n)))
  s = scenario("random_fuzz")
  return s, observations(s.pose[:3, 3], centroids, rng=rng, rotate=True)


def test_generate_runs_without_the_gil():
  """Python code keeps running in another thread while one generate() call is in C++."""
  s, obs = _large_batch(200_000)
  reasoner = build_reasoner(s, native.AmodalReasoner)
  span = {}

  def work():
    span["start"] = time.perf_counter()
    reasoner.generate(obs)
    span["end"] = time.perf_counter()

  worker = threading.Thread(target=work)
  ticks = []
  worker.start()
  while worker.is_alive():
    ticks.append(time.perf_counter())
  worker.join()
  duration = span["end"] - span["start"]
  middle = [t for t in ticks if span["start"] + 0.3 * duration < t < span["end"] - 0.3 * duration]
  assert duration > 0.02, "batch too small to observe"
  assert len(middle) > 100


def test_concurrent_generate_calls_are_deterministic():
  s, obs = _large_batch(4_000)
  reasoner = build_reasoner(s, native.AmodalReasoner)
  expected = reasoner.generate(fresh(obs))
  with ThreadPoolExecutor(max_workers=4) as pool:
    results = list(pool.map(lambda _: reasoner.generate(fresh(obs)), range(16)))
  for depth, var in results:
    np.testing.assert_array_equal(depth, expected[0])
    np.testing.assert_array_equal(var, expected[1])
