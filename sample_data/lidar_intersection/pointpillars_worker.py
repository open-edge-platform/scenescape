#!/usr/bin/env python3
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Run the upstream embedded PointPillars model on recorded LiDAR frames."""

import argparse
import importlib
import json
import sys
import time

LABELS = {1: "cyclist", 2: "vehicle"}


def detection_message(result, threshold):
  """Emit FIFO boxes in Velodyne coordinates with geometric-center Z.

  Upstream returns KITTI bottom-center Z, so raw FIFO consumers need the
  half-height correction. The recorded demo's MQTT publisher subsequently
  discards this height in lidar_to_scene_offset; that flattening is not part
  of this worker's box contract.
  """
  objects = []
  for box, class_id, score in zip(result["lidar_bboxes"], result["labels"], result["scores"]):
    label = LABELS.get(int(class_id))
    if label is None or float(score) < threshold:
      continue
    x, y, z, width, length, height, yaw = (float(value) for value in box)
    objects.append({
      "label": label,
      "confidence": float(score),
      "bbox_3d": {
        "x": x, "y": y, "z": z + height / 2,
        "w": width, "l": length, "h": height, "yaw": yaw,
      },
    })
  return {"objects": objects}


def main():
  import numpy as np
  embedded_inference = importlib.import_module("ov_infer").EmbeddedInference

  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--data-path", required=True)
  parser.add_argument("--start-index", required=True, type=int)
  parser.add_argument("--stop-index", required=True, type=int)
  parser.add_argument("--loop", action="store_true")
  parser.add_argument("--device", default="GPU", choices=("CPU", "GPU"))
  parser.add_argument("--threshold", type=float, default=0.7)
  parser.add_argument("--frame-rate", type=float, default=10)
  parser.add_argument("--output", required=True)
  args = parser.parse_args()
  if args.stop_index < args.start_index or args.frame_rate <= 0:
    parser.error("invalid frame range or frame rate")

  with (sys.stdout if args.output == "-" else open(args.output, "w", encoding="utf-8")) as output:
    model = embedded_inference(device=args.device)
    index = args.start_index
    while True:
      started = time.monotonic()
      points = np.fromfile(args.data_path % index, dtype=np.float32)
      if points.size % 4:
        raise ValueError(f"Invalid point cloud at index {index}: expected four floats per point")
      result = model.infer(points.reshape(-1, 4))
      print(json.dumps(detection_message(result, args.threshold)), file=output, flush=True)
      if index == args.stop_index:
        if not args.loop:
          break
        index = args.start_index
      else:
        index += 1
      time.sleep(max(0.0, 1 / args.frame_rate - (time.monotonic() - started)))


if __name__ == "__main__":
  main()
