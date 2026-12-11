#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Pixel and normalized camera boxes for black-box tracking tests.

The Scene Controller accepts a normalized ``bounding_box`` (a box on the
undistorted image plane, ``(pixel - principal point) / focal length``) as well
as ``bounding_box_px``. The C++ Tracker accepts ``bounding_box_px`` only
(``tracker/schema/camera-data.schema.json``). Tests that must run on both
stacks publish ``bounding_box_px``. The conversion below is the exact inverse
of the undistortion both stacks apply, so a pixel box places the object where
the normalized box of the same values did.
"""

# Resolution and intrinsics of the seeded demo cameras.
DEMO_CAMERA_RESOLUTION = [640, 480]
DEMO_CAMERA_INTRINSICS = {
  'fx': 571.2592026968458,
  'fy': 571.2592026968458,
  'cx': 320.0,
  'cy': 240.0,
}


def normalized_to_pixel_box(box, intrinsics=None):
  """Convert a normalized image-plane box to a pixel box.

  @param    box         Dict with x, y, width, height on the normalized plane.
  @param    intrinsics  Dict with fx, fy, cx, cy; the demo cameras when omitted.
  @return               Dict with x, y, width, height in pixels.
  """
  k = intrinsics or DEMO_CAMERA_INTRINSICS
  return {
    'x': k['cx'] + box['x'] * k['fx'],
    'y': k['cy'] + box['y'] * k['fy'],
    'width': box['width'] * k['fx'],
    'height': box['height'] * k['fy'],
  }


def pixel_to_normalized_box(box, intrinsics=None):
  """Inverse of :func:`normalized_to_pixel_box`."""
  k = intrinsics or DEMO_CAMERA_INTRINSICS
  return {
    'x': (box['x'] - k['cx']) / k['fx'],
    'y': (box['y'] - k['cy']) / k['fy'],
    'width': box['width'] / k['fx'],
    'height': box['height'] / k['fy'],
  }


def with_pixel_box(detection, intrinsics=None):
  """Return a copy of *detection* carrying ``bounding_box_px`` only."""
  result = dict(detection)
  box = result.pop('bounding_box', None)
  if box is not None:
    result['bounding_box_px'] = normalized_to_pixel_box(box, intrinsics)
  return result


def to_pixel_boxes(camera_data, intrinsics=None):
  """Return a copy of a camera payload whose detections use pixel boxes.

  @param    camera_data   Camera payload (``id``, ``objects`` by category, ...).
  @param    intrinsics    Intrinsics of the publishing camera.
  @return                 Deep copy with ``bounding_box`` replaced by ``bounding_box_px``.
  """
  result = dict(camera_data)
  result['objects'] = {
    category: [with_pixel_box(det, intrinsics) for det in detections]
    for category, detections in camera_data.get('objects', {}).items()
  }
  return result


def set_box_y(detection, y, intrinsics=None):
  """Set the top edge of a detection's box from a normalized *y*.

  Works on either box form, so sweep helpers need not know which one the
  payload carries.
  """
  if 'bounding_box_px' in detection:
    k = intrinsics or DEMO_CAMERA_INTRINSICS
    detection['bounding_box_px']['y'] = k['cy'] + float(y) * k['fy']
  else:
    detection['bounding_box']['y'] = float(y)


def box_height(detection, intrinsics=None):
  """Normalized height of a detection's box, whichever form it carries."""
  if 'bounding_box_px' in detection:
    return pixel_to_normalized_box(detection['bounding_box_px'], intrinsics)['height']
  return detection['bounding_box']['height']
