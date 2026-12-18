# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Bake several placed GLB layers into one GLB, so the scene map keeps a single identity-posed mesh."""

import io
import json
import os
import struct

import trimesh
from PIL import Image

from scene_common.mesh_util import mergeMesh
from scene_common.transform import CameraPose

GLB_MAGIC = b'glTF'
DECODED_BYTES_PER_PIXEL = 4


def estimate_memory_bytes(glb_path):
  """Memory a GLB takes once loaded: its geometry buffers plus every texture decoded to RGBA.

  Read from the GLB header and the image headers only, so a layer costs no more to measure than
  to open. The file size alone misses textures, which compress to far less than they decode to.
  Falls back to the file size when the header cannot be read.
  """
  try:
    with open(glb_path, 'rb') as f:
      magic, _, _ = struct.unpack('<4sII', f.read(12))
      json_length, _ = struct.unpack('<I4s', f.read(8))
      if magic != GLB_MAGIC:
        raise ValueError('not a GLB')
      document = json.loads(f.read(json_length))
      f.seek(8, os.SEEK_CUR)
      bin_start = f.tell()
      views = document.get('bufferViews', [])
      image_views = {image['bufferView'] for image in document.get('images', []) if 'bufferView' in image}
      total = sum(view['byteLength'] for index, view in enumerate(views) if index not in image_views)
      for index in image_views:
        f.seek(bin_start + views[index].get('byteOffset', 0))
        width, height = Image.open(io.BytesIO(f.read(views[index]['byteLength']))).size
        total += width * height * DECODED_BYTES_PER_PIXEL
      return total
  except (OSError, ValueError, KeyError, struct.error):
    return os.path.getsize(glb_path)


def bake_layers(layers):
  """Concatenate GLB layers, each moved by its own pose, into one GLB.

  @param  layers  list of (glb_path, rotation, translation) in draw order; rotation is the
                  Euler XYZ degrees and translation the metres from compute_glb_pose_and_corners
  @return  the baked GLB as bytes; textures are kept
  """
  parts = []
  for glb_path, rotation, translation in layers:
    mesh = mergeMesh(trimesh.load(glb_path)).copy()
    mesh.apply_transform(CameraPose._poseToPoseMat(translation, rotation, [1.0, 1.0, 1.0]))
    parts.append(mesh)
  baked = trimesh.util.concatenate(parts)
  if any(part.visual.kind == 'texture' for part in parts) and baked.visual.kind != 'texture':
    raise ValueError('Baking lost materials or textures during visual concatenation.')
  return baked.export(file_type='glb')
