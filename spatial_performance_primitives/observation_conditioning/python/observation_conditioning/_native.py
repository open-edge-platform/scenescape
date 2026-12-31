# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Native backend: the MVP API on the C++ library (design §5.6).

`AmodalReasoner` and `DepthMap` keep the reference classes' constructor signatures, attributes,
shapes and dtypes, so the Observation Processor and its tests use them unchanged. They are plain
Python classes around the `_observation_conditioning_cpp` objects, so `unittest.mock.patch.object`
works on their methods. Only NumPy is needed: neither Open3D nor SciPy is imported.

Differences from the reference, by design:

- Inputs are converted at the boundary: rays, `Sigma`, `depth_est` and `depth_hi` to float32 (as
  `fg` produces them), `mu` to float64.
- Invalid input raises instead of producing NaN: `ValueError` for non-finite observations, a
  singular or non-affine camera, a zero `rwc_z_up` or a bad mesh.
- The camera is fixed at construction; the attributes are kept for reading.
- With `debug = True`, `trace` holds the per-object decisions (`trace["decisions"]`, the
  reference's keys) and the truncation bound `trace["beta"]`, not the reference's geometry dumps.
"""

import numpy as np

from . import _observation_conditioning_cpp as _cpp
from .constants import DEFAULT_NUM_LAYERS

DECISION_FLAGS = dict(_cpp.DECISION_FLAGS)
SceneGeometry = _cpp.SceneGeometry


def scene_geometry(mesh):
  """SceneGeometry of an Open3D tensor mesh, a `(vertices, indices)` pair or a SceneGeometry."""
  if isinstance(mesh, SceneGeometry):
    return mesh
  if isinstance(mesh, tuple) and len(mesh) == 2:
    vertices, indices = mesh
  else:
    try:
      vertices, indices = mesh.vertex.positions.numpy(), mesh.triangle.indices.numpy()
    except AttributeError as exc:
      raise TypeError("mesh must be an Open3D tensor TriangleMesh, (vertices, indices) or a "
                      "SceneGeometry") from exc
  indices = np.asarray(indices)
  if indices.dtype.kind not in "iu":
    raise TypeError(f"triangle indices must be integers, got {indices.dtype}")
  if indices.size and (indices.min() < 0 or indices.max() > np.iinfo(np.uint32).max):
    raise ValueError("triangle index out of range")
  return SceneGeometry(np.asarray(vertices, dtype=np.float32), indices.astype(np.uint32))


def camera_model(camera_intrinsics, camera_extrinsics, width, height):
  """CameraModel with NumPy's inverses, the ones the reference uses (design §5.5)."""
  intrinsics = np.asarray(camera_intrinsics)
  if intrinsics.shape == (3, 4):
    if np.any(intrinsics[:, 3] != 0):
      raise ValueError("a 3x4 camera_intrinsics needs a zero last column")
    intrinsics = intrinsics[:, :3]
  if intrinsics.shape != (3, 3):
    raise ValueError(f"camera_intrinsics must be 3x3 or 3x4, got {intrinsics.shape}")
  extrinsics = np.asarray(camera_extrinsics, dtype=np.float64)
  if extrinsics.shape != (4, 4):
    raise ValueError(f"camera_extrinsics must be 4x4, got {extrinsics.shape}")
  if width <= 0 or height <= 0:
    raise ValueError(f"image size must be positive, got {width}x{height}")
  # The reference inverts K in its own dtype (populate) and the float64 pose (query).
  return _cpp.CameraModel(
    np.asarray(intrinsics, dtype=np.float64), extrinsics, width, height,
    K_inv=np.asarray(np.linalg.inv(intrinsics), dtype=np.float64),
    pose_inv=np.linalg.inv(extrinsics))


class DepthMap:
  """Native `DepthMap`: the BVH is built at construction and the maps are baked by populate()."""

  def __init__(self, camera_intrinsics: np.ndarray, camera_extrinsics: np.ndarray, mesh,
               width: int, height: int, num_layers: int = 1):
    self.camera_intrinsics = camera_intrinsics
    self.camera_extrinsics = np.asarray(camera_extrinsics, dtype=np.float64)
    self.width = int(width)
    self.height = int(height)
    self.num_layers = int(num_layers)
    if self.num_layers < 1:
      raise ValueError(f"num_layers must be >= 1, got {self.num_layers}")
    self.scene = scene_geometry(mesh)
    self._camera = camera_model(camera_intrinsics, self.camera_extrinsics, self.width, self.height)
    self._map = None
    self.t_hit_map = None
    self.normal_map = None

  def _attach(self, native_map):
    """Use a baked native map; t_hit_map / normal_map become read-only views of it."""
    self._map = native_map
    t_hit, normals = native_map.t_hit_map, native_map.normal_map
    if self.num_layers == 1:  # the reference's first-hit shapes (H, W) and (H, W, 3)
      t_hit, normals = t_hit[..., 0], normals[..., 0, :]
    self.t_hit_map, self.normal_map = t_hit, normals

  def get_scene(self):
    return self.scene

  def populate(self):
    """Bake the maps (once; the camera and mesh are fixed, so a re-bake would be identical)."""
    if self._map is None:
      self._attach(_cpp.DepthMap(self.scene, self._camera, num_layers=self.num_layers))

  def query(self, world_points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Map lookups of world points (n, 3), as the reference; misses before populate()."""
    points = np.asarray(world_points, dtype=np.float64)
    if self._map is not None:
      t_hit, normals = self._map.query(points)
    else:
      if points.ndim != 2 or points.shape[1] != 3:
        raise ValueError(f"world_points must have shape (n, 3), got {points.shape}")
      t_hit = np.full((len(points), self.num_layers), np.inf)
      normals = np.full((len(points), self.num_layers, 3), np.nan)
    if self.num_layers == 1:
      return t_hit[:, 0], normals[:, 0, :]
    return t_hit, normals

  def cast_np(self, dir_vecs: np.ndarray, origin: np.ndarray | None = None):
    """Cast rays (origin, unit dirs) and return (primitive_normals, t_hit), float32."""
    dirs = np.asarray(dir_vecs, dtype=np.float32)
    if dirs.shape[-1:] != (3,):
      raise ValueError(f"dir_vecs must have shape (..., 3), got {dirs.shape}")
    if origin is None:
      origin = self.camera_extrinsics[:3, 3]
    origin = np.asarray(origin, dtype=np.float32)
    if origin.shape != (3,):
      origin = np.broadcast_to(origin, dirs.shape).reshape(-1, 3)
    t_hit, normals = self.scene.cast(origin, dirs.reshape(-1, 3))
    return normals.reshape(dirs.shape), t_hit.reshape(dirs.shape[:-1])


class AmodalReasoner:
  """Native `AmodalReasoner`: one C++ reasoner (and depth-map bake) per camera."""

  debug = False

  def __init__(self, mesh, rwc_z_up: np.ndarray, camera_intrinsics: np.ndarray,
               camera_extrinsics: np.ndarray, width: int, height: int,
               num_layers: int = DEFAULT_NUM_LAYERS):
    self.rwc_z_up = rwc_z_up
    self.mesh = mesh
    self.depth_map = DepthMap(camera_intrinsics, camera_extrinsics, mesh, width, height,
                              num_layers=num_layers)
    up = np.asarray(rwc_z_up, dtype=np.float64).reshape(-1)
    if up.shape != (3,):
      raise ValueError(f"rwc_z_up must have 3 components, got {up.shape}")
    self._native = _cpp.AmodalReasoner(self.depth_map.scene, self.depth_map._camera, up,
                                       num_layers=self.depth_map.num_layers)
    self.depth_map._attach(self._native.depth_map)  # the reasoner's own map: one bake
    self.debug = False
    self.trace: dict = {}

  def generate(self, gaus_rays: dict[str, np.ndarray]):
    """Condition each object's depth Gaussian on the scene; returns (depth, var), float64 (N,).

    Reads `ray`, `Sigma`, `depth_est`, `depth_hi` and `mu` (the ray origins) of the reference
    contract. The computation runs in C++ without the GIL.
    """
    depth_hi = np.asarray(gaus_rays["depth_hi"], dtype=np.float32)
    n = depth_hi.shape[0] if depth_hi.ndim else 0
    origins = np.broadcast_to(np.asarray(gaus_rays["mu"], dtype=np.float64), (n, 3))
    result = self._native.condition(
      np.asarray(gaus_rays["ray"], dtype=np.float32),
      np.asarray(gaus_rays["Sigma"], dtype=np.float32),
      np.asarray(gaus_rays["depth_est"], dtype=np.float32),
      depth_hi, origins=origins, trace=self.debug)
    if self.debug:
      depth, var, decisions = result
      self.trace["beta"] = decisions.pop("beta")
      self.trace["decisions"] = decisions
      return depth, var
    return result
