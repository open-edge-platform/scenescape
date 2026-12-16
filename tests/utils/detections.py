# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Camera detection payload helpers shared by functional tests."""

import copy

# Resolution and intrinsics of the seeded demo cameras.
DEMO_CAMERA_RESOLUTION = [640, 480]
DEMO_CAMERA_INTRINSICS = {
  'fx': 571.2592026968458,
  'fy': 571.2592026968458,
  'cx': 320.0,
  'cy': 240.0,
}


def normalized_box_to_pixels(box, intrinsics=None):
  """Convert an image-plane "bounding_box" (unit-depth coordinates) to pixels.

  Inverse of the Controller's pixel-to-plane conversion for undistorted cameras.
  Pixel boxes are the only form every tracking service accepts.
  """
  k = intrinsics or DEMO_CAMERA_INTRINSICS
  return {
    "x": k['cx'] + box["x"] * k['fx'],
    "y": k['cy'] + box["y"] * k['fy'],
    "width": box["width"] * k['fx'],
    "height": box["height"] * k['fy'],
  }


def with_pixel_boxes(payload, intrinsics=None):
  """Return a copy of a camera payload with "bounding_box" replaced by "bounding_box_px"."""
  payload = copy.deepcopy(payload)
  for detections in payload.get("objects", {}).values():
    for det in detections:
      if "bounding_box" in det:
        det["bounding_box_px"] = normalized_box_to_pixels(det.pop("bounding_box"), intrinsics)
  return payload
