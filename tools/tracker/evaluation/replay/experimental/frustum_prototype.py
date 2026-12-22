# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Prototype measurements of the frustum depth fixes B1-B5 (experimental, in development).

Rebuilds, without the service, the measurement the observation processor sends to the tracker for one
detection, with the fixes of .github/plans/plan-observation-replay.md switched on or off:

  B1  off-axis correction of the per-axis depth
  B2  upright-cylinder correction with the world up direction
  B3  axis-aware sizing
  B4  size prior with a wider width sigma
  B5  mesh-foot (bottom-centre ray onto the scene mesh) with a configurable sigma

The depth part follows frustum_gaussian (frustum.cpp, _pure.py): per-axis depth from the angular
extent, inverse-variance fusion, lateral sigmas. It leaves out the depth bounds, the clipped-box
fallback and the camera-up fallback for near-vertical rays. Not a reference implementation: the
kernel changes belong in frustum_gaussian.
"""

import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np

WORLD_UP = np.array([0.0, 0.0, 1.0])
CLIP_MARGIN_PX = 3.0
SIGMA_PX = 2.0
MIN_ALPHA = 1e-5
SIZE_VARIANCE = 0.2  # size and yaw diagonal of R (conditioning.measurement_covariance)
MIN_DEPTH_VARIANCE = 1e-4
MESH_FOOT_SIGMA_M = 0.05  # sqrt of conditioning.MESH_FOOT_VARIANCE
# mu_x, mu_y, mu_z, sigma_x, sigma_y, sigma_z [m]
PEDESTRIAN_PRIOR = (0.55, 0.55, 1.70, 0.10, 0.10, 0.15)  # scene_provider.PEDESTRIAN_PRIOR
B4_PRIOR = (0.55, 0.55, 1.70, 0.25, 0.25, 0.15)
B2_MIN_ANGLE_TO_UP_DEG = 20.0
B2_FACTOR_RANGE = (0.5, 2.0)
B2_ITERATIONS = 3
GUARD_MARGIN_PX = 3.0
GUARD_DEPTH_RATIO = 0.75

Box = Sequence[float]  # u_min, v_min, u_max, v_max [px]


@dataclass(frozen=True)
class FixSet:
  """The fixes that shape a measurement; the default is today's service."""

  b1: bool = False
  axis_aware: bool = False  # B3
  b2: bool = False
  prior: Tuple[float, ...] = PEDESTRIAN_PRIOR  # B4 changes the sigmas
  mesh_foot: bool = False  # B5
  mesh_foot_sigma: float = MESH_FOOT_SIGMA_M
  occlusion_guard: bool = False  # not planned, kept for reference


def _with_height(prior: Tuple[float, ...], height: float) -> Tuple[float, ...]:
  return (*prior[:2], height, *prior[3:])


# Rows of the prototype results table of the plan, and the two "not planned" cases.
VARIANTS: Dict[str, FixSet] = {
  "today": FixSet(),
  "b1": FixSet(b1=True),
  "b1_b3": FixSet(b1=True, axis_aware=True),
  "b1_b3_b4": FixSet(b1=True, axis_aware=True, prior=B4_PRIOR),
  "b1_b3_b2": FixSet(b1=True, axis_aware=True, b2=True),
  "b1_b3_b4_b2": FixSet(b1=True, axis_aware=True, b2=True, prior=B4_PRIOR),
  "b1_b3_b4_b2_h180": FixSet(b1=True, axis_aware=True, b2=True, prior=_with_height(B4_PRIOR, 1.80)),
  "mesh_foot_today": FixSet(mesh_foot=True),
  "b5": FixSet(mesh_foot=True, mesh_foot_sigma=0.15),
  "b5_h180": FixSet(mesh_foot=True, mesh_foot_sigma=0.15, prior=_with_height(PEDESTRIAN_PRIOR, 1.80)),
  "b1_b3_b2_guard": FixSet(b1=True, axis_aware=True, b2=True, occlusion_guard=True),
  "b1_b3_b4_guard": FixSet(b1=True, axis_aware=True, prior=B4_PRIOR, occlusion_guard=True),
  "b5_guard": FixSet(mesh_foot=True, mesh_foot_sigma=0.15, occlusion_guard=True),
  "mesh_foot_today_guard": FixSet(b1=True, axis_aware=True, b2=True, mesh_foot=True, occlusion_guard=True),
}


def _euler_xyz_matrix(degrees: Sequence[float]) -> np.ndarray:
  """Rotation matrix of intrinsic XYZ Euler angles, as scene_provider.pose_mat_from_pose()."""
  (cx, cy, cz), (sx, sy, sz) = np.cos(np.radians(degrees)), np.sin(np.radians(degrees))
  about_x = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
  about_y = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
  about_z = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
  return about_x @ about_y @ about_z


@dataclass
class Camera:  # pylint: disable=too-many-instance-attributes
  """Pinhole camera with a camera-to-world pose (camera frame: x right, y down, z forward)."""

  rotation: np.ndarray
  position: np.ndarray
  fx: float
  fy: float
  cx: float
  cy: float
  width: float
  height: float

  @classmethod
  def from_sensor(cls, sensor: Dict[str, Any]) -> "Camera":
    """Camera of one ``sensors`` entry of a dataset scene config (explicit intrinsics and extrinsics)."""
    extrinsics = sensor["extrinsics"]
    if len(extrinsics["rotation"]) != 3:
      raise ValueError("only Euler XYZ rotations are supported")
    fx, fy, cx, cy = (float(value) for value in sensor["intrinsics"])
    return cls(_euler_xyz_matrix(extrinsics["rotation"]), np.array(extrinsics["translation"], dtype=float),
               fx, fy, cx, cy, float(sensor["width"]), float(sensor["height"]))

  @property
  def up(self) -> np.ndarray:
    """World up in the camera frame."""
    return self.rotation.T @ WORLD_UP

  def ray(self, u: float, v: float) -> np.ndarray:
    """World unit ray through a pixel."""
    direction = self.rotation @ np.array([(u - self.cx) / self.fx, (v - self.cy) / self.fy, 1.0])
    return direction / np.linalg.norm(direction)

  def project(self, points: np.ndarray) -> np.ndarray:
    """Pixels (N, 2) of world points (N, 3)."""
    local = (np.atleast_2d(points) - self.position) @ self.rotation
    return np.column_stack((self.fx * local[:, 0] / local[:, 2] + self.cx,
                            self.fy * local[:, 1] / local[:, 2] + self.cy))


def load_cameras(scene_config: Dict[str, Any]) -> Dict[str, Camera]:
  """Cameras of a dataset scene config, by sensor id."""
  return {name: Camera.from_sensor(sensor) for name, sensor in scene_config["sensors"].items()}


@dataclass(frozen=True)
class BoxView:
  """A pixel box in normalized image coordinates."""

  x: Tuple[float, float]
  y: Tuple[float, float]
  valid: Tuple[bool, bool]  # the x and the y axis have both edges inside the image

  @property
  def ray(self) -> np.ndarray:
    """Camera-frame unit ray through the box centre."""
    direction = np.array([0.5 * sum(self.x), 0.5 * sum(self.y), 1.0])
    return direction / np.linalg.norm(direction)

  @property
  def alphas(self) -> Tuple[float, float]:
    """Angular extent of the x and the y axis."""
    return (math.atan(self.x[1]) - math.atan(self.x[0]), math.atan(self.y[1]) - math.atan(self.y[0]))


def box_view(box: Box, camera: Camera) -> BoxView:
  """Normalized coordinates of a pixel box and which of its axes are unclipped."""
  u_min, v_min, u_max, v_max = box
  x = ((u_min - camera.cx) / camera.fx, (u_max - camera.cx) / camera.fx)
  y = ((v_min - camera.cy) / camera.fy, (v_max - camera.cy) / camera.fy)
  inside = (u_min >= CLIP_MARGIN_PX and u_max <= camera.width - CLIP_MARGIN_PX,
            v_min >= CLIP_MARGIN_PX and v_max <= camera.height - CLIP_MARGIN_PX)
  view = BoxView(x, y, inside)
  return BoxView(x, y, (inside[0] and view.alphas[0] >= MIN_ALPHA, inside[1] and view.alphas[1] >= MIN_ALPHA))


def averaged_size(prior: Sequence[float]) -> Tuple[float, float]:
  """Orientation-averaged size and its sigma, used for both box axes without axis-aware sizing."""
  sizes, sigmas = np.array(prior[:3]), np.array(prior[3:])
  low, high = max(1e-3, float(np.min(sizes - sigmas))), float(np.max(sizes + sigmas))
  return 0.5 * (low + high), math.hypot(0.5 * (high - low), float(np.max(sigmas)))


def _axis_depth(size: float, size_sigma: float, alpha: float, focal: float) -> Tuple[float, float]:
  """Depth and its sigma from the angular extent of one box axis (depth_from_angular_size)."""
  half = 0.5 * max(alpha, MIN_ALPHA)
  depth = size / (2.0 * math.tan(half))
  from_size = size_sigma / (2.0 * math.tan(half))
  from_pixels = size / (4.0 * math.sin(half) ** 2) * math.sqrt(2.0) * SIGMA_PX / focal
  return depth, math.hypot(from_size, from_pixels)


def _cylinder_extents(centre: np.ndarray, up: np.ndarray, height: float, diameter: float) -> np.ndarray:
  """Normalized x and y extent of an upright cylinder at a camera-frame point."""
  first = np.cross(up, [1.0, 0.0, 0.0])
  first = first / np.linalg.norm(first) if np.linalg.norm(first) > 1e-6 else np.array([0.0, 1.0, 0.0])
  second = np.cross(up, first)
  angles = np.linspace(0.0, 2.0 * np.pi, 180, endpoint=False)
  ring = 0.5 * diameter * (np.outer(np.cos(angles), first) + np.outer(np.sin(angles), second))
  points = np.vstack((centre + 0.5 * height * up + ring, centre - 0.5 * height * up + ring))
  normalized = points[:, :2] / points[:, 2:3]
  return normalized.max(axis=0) - normalized.min(axis=0)


def _upright_cylinder(depths: np.ndarray, view: BoxView, up: np.ndarray, prior: Sequence[float]) -> np.ndarray:
  """B2: rescale each axis's range and sigma by projected / observed extent of an upright cylinder."""
  ray = view.ray
  if math.degrees(math.acos(min(1.0, abs(float(ray @ up))))) <= B2_MIN_ANGLE_TO_UP_DEG:
    return depths
  observed = (view.x[1] - view.x[0], view.y[1] - view.y[0])
  corrected = depths.copy()
  for axis in (0, 1):
    distance = depths[axis, 0]
    for _ in range(B2_ITERATIONS):
      distance *= _cylinder_extents(distance * ray, up, prior[2], prior[0])[axis] / observed[axis]
    factor = distance / depths[axis, 0]
    if B2_FACTOR_RANGE[0] <= factor <= B2_FACTOR_RANGE[1]:
      corrected[axis] = depths[axis] * factor
  return corrected


def axis_depths(view: BoxView, camera: Camera, fixes: FixSet) -> np.ndarray:
  """Rows [depth, sigma] of the box's x and y axis, with B1, B2 and B3 as selected."""
  if fixes.axis_aware:
    sizes = ((fixes.prior[0], fixes.prior[3]), (fixes.prior[2], fixes.prior[5]))
  else:
    sizes = (averaged_size(fixes.prior),) * 2
  depths = np.array([_axis_depth(size, sigma, alpha, focal)
                     for (size, sigma), alpha, focal in zip(sizes, view.alphas, (camera.fx, camera.fy))])
  if fixes.b1:
    centre = np.array([0.5 * sum(view.x), 0.5 * sum(view.y)])
    depths *= (math.sqrt(1.0 + centre @ centre) / np.sqrt(1.0 + centre ** 2))[:, None]
  if fixes.b1 and fixes.b2 and fixes.axis_aware:
    depths = _upright_cylinder(depths, view, camera.up, fixes.prior)
  return depths


def frustum_depth(box: Box, camera: Camera, fixes: FixSet,
                  valid: Tuple[bool, bool] = (True, True)) -> Tuple[float, float]:
  """Fused depth along the box-centre ray and its sigma; (nan, inf) when no axis is usable.

  ``valid`` switches off the x or the y axis in addition to the image-border clipping.
  """
  view = box_view(box, camera)
  usable = np.array(view.valid) & np.array(valid)
  if not usable.any():
    return math.nan, math.inf
  depths = axis_depths(view, camera, fixes)
  weights = np.where(usable, 1.0 / depths[:, 1] ** 2, 0.0)
  return float(weights @ depths[:, 0] / weights.sum()), float(1.0 / math.sqrt(weights.sum()))


class Mesh:
  """Triangles with a brute-force ray caster; enough for a scene mesh of some 10^4 triangles."""

  _COMPONENT_TYPES = {5123: np.uint16, 5125: np.uint32, 5126: np.float32}

  def __init__(self, triangles: np.ndarray):
    """``triangles``: (N, 3, 3) corner points in world coordinates."""
    triangles = np.asarray(triangles, dtype=float)
    self._origin = triangles[:, 0]
    self._edge1 = triangles[:, 1] - triangles[:, 0]
    self._edge2 = triangles[:, 2] - triangles[:, 0]

  @classmethod
  def from_glb(cls, path: Path) -> "Mesh":
    """First primitive of a binary glTF file without node transforms (tightly packed accessors)."""
    data = Path(path).read_bytes()
    json_length = struct.unpack_from("<I", data, 12)[0]
    document = json.loads(data[20:20 + json_length])
    binary = data[20 + json_length + 8:]

    def accessor(index: int, width: int) -> np.ndarray:
      entry = document["accessors"][index]
      view = document["bufferViews"][entry["bufferView"]]
      offset = view.get("byteOffset", 0) + entry.get("byteOffset", 0)
      values = np.frombuffer(binary, dtype=cls._COMPONENT_TYPES[entry["componentType"]],
                             count=entry["count"] * width, offset=offset)
      return values.reshape(-1, width)

    primitive = document["meshes"][0]["primitives"][0]
    vertices = accessor(primitive["attributes"]["POSITION"], 3).astype(float)
    indices = accessor(primitive["indices"], 1).reshape(-1, 3)
    return cls(vertices[indices])

  def cast(self, origin: np.ndarray, direction: np.ndarray) -> float:
    """Distance to the nearest hit of a ray (Moeller-Trumbore, both faces); inf when it misses."""
    direction = direction / np.linalg.norm(direction)
    cross = np.cross(direction, self._edge2)
    determinant = np.einsum("ij,ij->i", self._edge1, cross)
    usable = np.abs(determinant) > 1e-12
    inverse = np.where(usable, 1.0 / np.where(usable, determinant, 1.0), 0.0)
    offset = origin - self._origin
    u = inverse * np.einsum("ij,ij->i", offset, cross)
    normal = np.cross(offset, self._edge1)
    v = inverse * (normal @ direction)
    distance = inverse * np.einsum("ij,ij->i", self._edge2, normal)
    hit = usable & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1.0 + 1e-9) & (distance > 1e-6)
    return float(distance[hit].min()) if hit.any() else math.inf


def occluded_edges(camera: Camera, box: Box, mesh: Mesh, prior: Sequence[float]) -> Tuple[bool, bool]:
  """Whether the mesh is hit well in front of the object just outside the box's x or y edges.

  The reference depth is the B1 height-axis depth. Returns (left or right, top or bottom).
  """
  reference = axis_depths(box_view(box, camera), camera, FixSet(b1=True, axis_aware=True, prior=tuple(prior)))[1, 0]
  u_min, v_min, u_max, v_max = box

  def near(u: float, v: float) -> bool:
    return mesh.cast(camera.position, camera.ray(u, v)) < GUARD_DEPTH_RATIO * reference

  fractions = (0.25, 0.5, 0.75)
  rows = [v_min + fraction * (v_max - v_min) for fraction in fractions]
  columns = [u_min + fraction * (u_max - u_min) for fraction in fractions]
  sides = any(near(u_min - GUARD_MARGIN_PX, v) or near(u_max + GUARD_MARGIN_PX, v) for v in rows)
  ends = any(near(u, v_min - GUARD_MARGIN_PX) or near(u, v_max + GUARD_MARGIN_PX) for u in columns)
  return sides, ends


@dataclass
class Measurement:
  """Tracker measurement of one detection, as conditioning.assemble_measurements() builds it."""

  mean: np.ndarray  # x, y, z of the centre, size x, y, z, yaw
  covariance: np.ndarray  # 7 x 7
  ray: np.ndarray  # world unit ray through the box centre
  depth: float  # frustum depth along the ray
  depth_sigma: float
  depth_source: str  # frustum or mesh_foot


def _lateral_covariance(view: BoxView, camera: Camera, fixes: FixSet, depth: float) -> np.ndarray:
  """World covariance across the box-centre ray (frustum.cpp Steps 9-11)."""
  half_x, half_y = 0.5 * fixes.prior[3], 0.5 * fixes.prior[5]
  if not fixes.axis_aware:
    half_x = half_y = 0.5 * averaged_size(fixes.prior)[1]
  horizontal = np.cross(view.ray, [0.0, -1.0, 0.0])
  horizontal /= np.linalg.norm(horizontal)
  vertical = np.cross(view.ray, horizontal)
  sigma_h = depth * SIGMA_PX / camera.fx + half_x
  sigma_v = depth * SIGMA_PX / camera.fy + half_y
  axes = camera.rotation @ np.column_stack((horizontal, vertical))
  return axes @ np.diag([sigma_h ** 2, sigma_v ** 2]) @ axes.T


def _mesh_foot(camera: Camera, box: Box, mesh: Mesh) -> Optional[np.ndarray]:
  """Hit of the bottom-centre ray on the mesh (conditioning.mesh_foot_points), or None."""
  ray = camera.ray(0.5 * (box[0] + box[2]), box[3])
  distance = mesh.cast(camera.position, ray)
  return camera.position + distance * ray if math.isfinite(distance) else None


def build_measurement(camera: Camera, box: Box, fixes: FixSet, mesh: Optional[Mesh] = None) -> Optional[Measurement]:
  """Measurement of a pixel box with the given fixes; None when the depth is unobservable."""
  valid = (True, True)
  if fixes.occlusion_guard and mesh is not None:
    sides, ends = occluded_edges(camera, box, mesh, fixes.prior)
    valid = (not sides, not ends)
  depth, sigma = frustum_depth(box, camera, fixes, valid)
  if not math.isfinite(depth):
    return None
  view = box_view(box, camera)
  ray = camera.rotation @ view.ray
  point, variance, source = camera.position + depth * ray, sigma ** 2, "frustum"
  foot = _mesh_foot(camera, box, mesh) if fixes.mesh_foot and mesh is not None and valid[1] else None
  if foot is not None:
    point = foot + 0.5 * fixes.prior[2] * WORLD_UP
    variance = min(variance, fixes.mesh_foot_sigma ** 2)
    source = "mesh_foot"
  covariance = np.eye(7) * SIZE_VARIANCE
  covariance[:3, :3] = (_lateral_covariance(view, camera, fixes, depth)
                        + max(variance, MIN_DEPTH_VARIANCE) * np.outer(ray, ray))
  return Measurement(np.array([*point, *fixes.prior[:3], 0.0]), covariance, ray, depth, sigma, source)
