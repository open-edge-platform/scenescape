# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Batch client of the observation processor service; runs inside its container.

Reads camera-data frames (JSONL), sends one ``ProcessDetections`` request per frame and
category, as the Tracker Service does (``grpc_observation_processor_client.cpp``), with the
diagnostics on, and writes one canonical observation-data line per frame to stdout.  With
``--axis-aware-sizing`` every detection also sets ``axis_aware_sizing`` (an experiment: the
Tracker Service leaves it unset, so the service averages the size prior over its axes).  Uses the
image's own stubs, so the requests always match its proto version.  Any failed request stops
the batch with exit code 1: the live tracker would fall back to its local projection, which the
replay cannot reproduce.
"""

import argparse
import json
import sys
from datetime import datetime

import grpc
from google.protobuf import json_format

from observation_processor.grpc_api import observation_processor_pb2 as pb
from observation_processor.grpc_api import observation_processor_pb2_grpc

import observation_data


def _request(frame, scene_id, category, boxes, mode, include_diagnostics,  # pylint: disable=too-many-arguments
             axis_aware_sizing=False):
  request = pb.ProcessDetectionsRequest(
    scene_id=scene_id,
    camera_id=frame["id"],
    mode=pb.ConditioningMode.Value(observation_data.REQUEST_MODES[mode]),
    include_diagnostics=include_diagnostics,
  )
  timestamp = datetime.fromisoformat(frame["timestamp"].replace("Z", "+00:00"))
  request.timestamp.FromDatetime(timestamp)
  for detection_id, box in boxes:
    detection = request.detections.add(detection_id=detection_id, category=category,
                                       bounding_box_px=pb.BoundingBoxPx(**box))
    if axis_aware_sizing:
      detection.axis_aware_sizing = True
  return request


def _call(stub, frame, category, boxes, args):
  request = _request(frame, args.scene_id, category, boxes, args.mode, not args.no_diagnostics,
                     args.axis_aware_sizing)
  return json_format.MessageToDict(stub.ProcessDetections(request, timeout=args.timeout),
                                   preserving_proto_field_name=True)


def process_frame(stub, frame, args):
  """Canonical observation-data line of one camera-data frame.

  A frame without detections still gets an (empty) request, which returns the applied mode.
  """
  measurements = []
  modes = set()
  categories = {category: boxes for category, boxes in observation_data.frame_boxes(frame).items()
                if boxes}
  for category, boxes in sorted(categories.items()):
    response = _call(stub, frame, category, boxes, args)
    measurements.extend(observation_data.response_measurements(response, category, len(boxes)))
    modes.add(observation_data.response_mode(response))
  if not categories:
    modes.add(observation_data.response_mode(_call(stub, frame, "", [], args)))
  if len(modes) > 1:
    raise ValueError(f"categories were conditioned in different modes: {sorted(modes)}")
  return observation_data.observation_frame(args.scene_id, frame["id"], frame["timestamp"],
                                            modes.pop(), measurements)


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--input", required=True, help="camera-data frames, JSONL")
  parser.add_argument("--scene-id", required=True)
  parser.add_argument("--mode", choices=sorted(observation_data.REQUEST_MODES), default="auto")
  parser.add_argument("--target", default="localhost:50052")
  parser.add_argument("--timeout", type=float, default=30.0, help="per request, seconds")
  parser.add_argument("--no-diagnostics", action="store_true")
  parser.add_argument("--axis-aware-sizing", action="store_true",
                      help="set axis_aware_sizing on every detection (the Tracker Service leaves it unset)")
  args = parser.parse_args()

  with open(args.input, encoding="utf-8") as stream:
    frames = [json.loads(line) for line in stream if line.strip()]
  with grpc.insecure_channel(args.target) as channel:
    stub = observation_processor_pb2_grpc.ObservationProcessorServiceStub(channel)
    for number, frame in enumerate(frames, 1):
      try:
        line = process_frame(stub, frame, args)
      except grpc.RpcError as exc:
        print(f"frame {number} ({frame.get('id')} {frame.get('timestamp')}): "
              f"{exc.code().name}: {exc.details()}", file=sys.stderr)
        return 1
      except ValueError as exc:
        print(f"frame {number} ({frame.get('id')} {frame.get('timestamp')}): {exc}", file=sys.stderr)
        return 1
      sys.stdout.write(json.dumps(line, separators=(",", ":")) + "\n")
  return 0


if __name__ == "__main__":
  sys.exit(main())
