# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Hybrid scene view: the GLB top view pasted over the flat base map."""

from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image

from manager import glb_composite
from manager.glb_composite import (
  baseFrameSizeM, compositeGlbOverBaseMap, glbOffsetFromBaseMap, hybridThumbnail, isHybridView
)
from tests.utils.geo_footprint import localFootprintCornersLLA

GRAY = 100
RED = [255, 0, 0]


def _base(height, width):
  return np.full((height, width, 3), GRAY, dtype=np.uint8)


def _glb(height, width):
  return np.full((height, width, 3), RED, dtype=np.uint8)


def test_glb_is_pasted_at_bottom_left_offset_in_image_rows():
  """Positive: a 2x2 GLB at (3 m, 2 m) on a 10-px-tall base lands in rows 6-7, cols 3-4."""
  base = _base(10, 20)
  mask = np.ones((2, 2), dtype=bool)
  out = compositeGlbOverBaseMap(base, _glb(2, 2), mask, 1.0, 1.0, [3.0, 2.0])
  painted = np.all(out == RED, axis=2)
  assert painted.sum() == 4
  assert painted[6:8, 3:5].all()


def test_pixels_outside_the_glb_mask_keep_the_base_map():
  """Negative: where the mask is False the base map shows through."""
  base = _base(4, 4)
  mask = np.array([[True, False], [False, True]])
  out = compositeGlbOverBaseMap(base, _glb(2, 2), mask, 1.0, 1.0, [0.0, 2.0])
  # top = 4 - 2 - 2 = 0 -> GLB covers rows 0-1, cols 0-1
  assert np.array_equal(out[0, 0], RED)
  assert np.array_equal(out[0, 1], [GRAY] * 3)
  assert np.array_equal(out[1, 0], [GRAY] * 3)
  assert np.array_equal(out[1, 1], RED)
  assert np.array_equal(out[2:, :], base[2:, :])


def test_glb_partly_outside_the_base_is_clipped():
  """Edge: a GLB hanging off the left and bottom edges paints only the visible pixels."""
  base = _base(4, 4)
  out = compositeGlbOverBaseMap(base, _glb(2, 2), np.ones((2, 2), dtype=bool),
                                1.0, 1.0, [-1.0, -1.0])
  # left = -1, top = 4 + 1 - 2 = 3 -> only pixel (3, 0) is inside
  expected = base.copy()
  expected[3, 0] = RED
  assert np.array_equal(out, expected)


def test_glb_is_resized_to_the_base_scale():
  """Positive: GLB at 1 px/m on a base at 2 px/m is drawn twice as large."""
  base = _base(8, 8)
  out = compositeGlbOverBaseMap(base, _glb(2, 2), np.ones((2, 2), dtype=bool),
                                1.0, 2.0, [0.0, 0.0])
  # 2x2 m GLB -> 4x4 px, bottom-left at row 8 - 4 = 4
  assert np.all(out[4:8, 0:4] == RED)
  assert np.all(out[0:4, :] == GRAY)
  assert np.all(out[4:8, 4:] == GRAY)


@pytest.mark.parametrize("scene, expected", [
  (SimpleNamespace(use_glb_map=True, base_map='b.png', base_scale=10.0,
                   base_map_corners_lla=[[1, 1, 0]], map_corners_lla=[[1, 1, 0]]), True),
  (SimpleNamespace(use_glb_map=False, base_map='b.png', base_scale=10.0,
                   base_map_corners_lla=[[1, 1, 0]], map_corners_lla=[[1, 1, 0]]), False),
  (SimpleNamespace(use_glb_map=True, base_map=None, base_scale=10.0,
                   base_map_corners_lla=[[1, 1, 0]], map_corners_lla=[[1, 1, 0]]), False),
  (SimpleNamespace(use_glb_map=True, base_map='b.png', base_scale=None,
                   base_map_corners_lla=[[1, 1, 0]], map_corners_lla=[[1, 1, 0]]), False),
  (SimpleNamespace(use_glb_map=True, base_map='b.png', base_scale=10.0,
                   base_map_corners_lla=None, map_corners_lla=[[1, 1, 0]]), False),
], ids=["applied-over-base-map", "glb-not-applied", "no-base-map", "no-base-scale", "no-base-corners"])
def test_is_hybrid_view_requires_an_applied_glb_over_a_complete_base_map(scene, expected):
  """Positive: all hybrid inputs present is hybrid. Negative: any missing input is not."""
  assert isHybridView(scene) is expected


def _scene_with_base_image(tmp_path, base_scale, size=(40, 30)):
  """Scene stand-in whose base map is a size[0] x size[1] px PNG kept in tmp_path."""
  base_path = tmp_path / 'base.png'
  Image.fromarray(_base(size[1], size[0])).save(base_path)
  base_map = SimpleNamespace(name='base.png',
                             storage=SimpleNamespace(open=lambda name, mode: open(base_path, mode)))
  return SimpleNamespace(base_map=base_map, base_scale=base_scale)


def test_base_frame_size_is_the_image_extent_in_metres(tmp_path):
  """Positive: a 40x30 px base map at 2 px/m spans 20x15 m."""
  assert baseFrameSizeM(_scene_with_base_image(tmp_path, base_scale=2.0)) == (20.0, 15.0)


def test_base_frame_size_is_none_without_image_scale_or_file(tmp_path):
  """Negative: no base map, no scale or a missing file leave the corner extent in charge."""
  scene = _scene_with_base_image(tmp_path, base_scale=2.0)

  def missing(name, mode):
    raise FileNotFoundError(name)

  assert baseFrameSizeM(SimpleNamespace(base_map=None, base_scale=2.0)) is None
  assert baseFrameSizeM(SimpleNamespace(base_map=scene.base_map, base_scale=None)) is None
  gone = SimpleNamespace(name='gone.png', storage=SimpleNamespace(open=missing))
  assert baseFrameSizeM(SimpleNamespace(base_map=gone, base_scale=2.0)) is None


def test_glb_offset_is_measured_in_the_image_frame(tmp_path):
  """Positive: the GLB corner at the frame's east edge sits at the image width, not the corner extent."""
  scene = _scene_with_base_image(tmp_path, base_scale=0.4, size=(40, 30))
  corners = localFootprintCornersLLA(center_lat=52.0, center_lng=21.0, heading_deg=0.0,
                                     width_m=120.0, height_m=90.0).tolist()
  scene.base_map_corners_lla = corners
  scene.map_corners_lla = [corners[1]] * 4

  offset = glbOffsetFromBaseMap(scene)

  assert offset == pytest.approx([100.0, 0.0], abs=1e-2)


def test_hybrid_thumbnail_is_drawn_at_the_base_scale(tmp_path):
  """Positive: the hybrid thumbnail matches the base map grid and reports its scale."""
  base_path = tmp_path / 'base.png'
  Image.fromarray(_base(20, 30)).save(base_path)
  base_map = SimpleNamespace(name='base.png',
                             storage=SimpleNamespace(open=lambda name, mode: open(base_path, mode)))
  base_corners = localFootprintCornersLLA(center_lat=52.0, center_lng=21.0, heading_deg=0.0,
                                          width_m=30.0, height_m=20.0).tolist()
  scene = SimpleNamespace(use_glb_map=True, base_map=base_map, base_scale=12.0,
                          base_map_corners_lla=base_corners,
                          map_corners_lla=[base_corners[0]] * 4,
                          map=SimpleNamespace(path='raw.glb'))
  glb_img = _glb(5, 7)
  with patch.object(glb_composite, 'generateOrthoViewWithMask',
                    return_value=(glb_img, 4.0, np.ones((5, 7), dtype=bool))):
    img, scale = hybridThumbnail(scene)
  assert scale == 12.0
  assert img.shape == (20, 30, 3)
  assert np.any(np.all(img == RED, axis=2))


def _spyResize():
  sizes = []
  real = Image.Image.resize

  def spy(self, size, *args, **kwargs):
    sizes.append(size)
    return real(self, size, *args, **kwargs)
  return sizes, patch.object(Image.Image, 'resize', spy)


def _oldComposite(base, glb, mask, glb_ppm, base_scale, offset_m):
  """Reference: resize the whole GLB first, then clip (the previous behaviour)."""
  factor = base_scale / glb_ppm
  h, w = max(1, round(glb.shape[0] * factor)), max(1, round(glb.shape[1] * factor))
  rgb = np.asarray(Image.fromarray(glb).resize((w, h), Image.Resampling.BILINEAR))
  msk = np.asarray(Image.fromarray(mask.astype(np.uint8) * 255).resize(
    (w, h), Image.Resampling.NEAREST)) > 0
  left = int(round(offset_m[0] * base_scale))
  top = base.shape[0] - int(round(offset_m[1] * base_scale)) - h
  out = base.copy()
  x0, y0 = max(0, left), max(0, top)
  x1, y1 = min(base.shape[1], left + w), min(base.shape[0], top + h)
  if x0 < x1 and y0 < y1:
    m = msk[y0 - top:y1 - top, x0 - left:x1 - left]
    out[y0:y1, x0:x1][m] = rgb[y0 - top:y1 - top, x0 - left:x1 - left][m]
  return out


@pytest.mark.parametrize("ppm,scale,offset", [
  (0.001, 100.0, [1e6, 0.0]),
  (1.0, 1.0, [50.0, 50.0]),
], ids=["huge-factor-far-off-map", "ordinary-factor-off-map"])
def test_glb_outside_the_base_returns_an_unchanged_copy_without_resize(ppm, scale, offset):
  """Edge: no overlap returns the base unchanged as a new array, and the GLB is never resized."""
  base = _base(10, 10)
  sizes, spy = _spyResize()
  with spy:
    out = compositeGlbOverBaseMap(base, _glb(10, 10), np.ones((10, 10), dtype=bool), ppm, scale, offset)
  assert np.array_equal(out, base)
  assert out is not base
  assert sizes == []


def test_huge_footprint_resamples_only_the_visible_overlap():
  """Edge: the GLB would scale to 100000 px but only base-sized images are resampled."""
  glb = _glb(10, 10)
  glb[:, 5:] = [0, 0, 255]
  mask = np.ones((10, 10), dtype=bool)
  sizes, spy = _spyResize()
  with spy:
    # factor 10000: GLB is 100000 px wide, base-left edge lies 400 m (src col 4) into it
    out = compositeGlbOverBaseMap(_base(10, 10), glb, mask, 0.01, 100.0, [-400.0, -999.0])
    blue = compositeGlbOverBaseMap(_base(10, 10), glb, mask, 0.01, 100.0, [-500.0, -999.0])
  assert out.shape == (10, 10, 3)
  assert np.all(out == RED)
  assert np.all(blue == [0, 0, 255])
  assert sizes and all(w <= 10 and h <= 10 for w, h in sizes)


@pytest.mark.parametrize("offset", [[-2.0, 1.0], [3.0, 1.0], [0.0, -2.0], [0.0, 3.0], [0.0, 0.0]])
def test_partial_overlap_and_exact_fit(offset):
  """Edge: left, right, bottom, top overhang and an exact fit match the pre-crop result."""
  base = _base(5, 5)
  glb = np.random.default_rng(0).integers(0, 255, (4, 4, 3), dtype=np.uint8)
  mask = np.random.default_rng(1).random((4, 4)) > 0.3
  out = compositeGlbOverBaseMap(base, glb, mask, 1.0, 1.0, offset)
  expected = _oldComposite(base, glb, mask, 1.0, 1.0, offset)
  assert np.array_equal(out, expected)


@pytest.mark.parametrize("ppm,scale", [(1.0, 2.0), (3.0, 1.0), (2.0, 3.0)])
def test_fully_inside_matches_previous_output(ppm, scale):
  """Positive: a GLB fully inside the base is identical to the whole-image resize."""
  base = _base(40, 40)
  glb = np.random.default_rng(2).integers(0, 255, (9, 7, 3), dtype=np.uint8)
  mask = np.ones((9, 7), dtype=bool)
  out = compositeGlbOverBaseMap(base, glb, mask, ppm, scale, [2.0, 3.0])
  assert np.array_equal(out, _oldComposite(base, glb, mask, ppm, scale, [2.0, 3.0]))
