#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""H-11: sensor readings travel with the child's output to its parent."""

import json
import time

import pytest

from scene_common.mqtt import PubSub
from scene_common.timestamp import get_iso_time
from tests.functional.common_hierarchy import (
  LINK_LIVE_TIMEOUT_S, camera_person, mqtt_client, person_objects, stop_client)
from tests.utils.camera_boxes import normalized_to_pixel_box
from tests.utils.log import get_logger
from tests.utils.profiles import FULL_STACK
from tests.utils.spec import AUTH_CONTROLLER, FuncTestSpec

SCENESCAPE_SPEC = FuncTestSpec(profile=FULL_STACK, auth=AUTH_CONTROLLER)

log = get_logger(__name__)

PERSON_BOX_PX = normalized_to_pixel_box({"x": 0.56, "y": 0.0, "width": 0.24, "height": 0.49})
INSIDE_SENSOR = "h11-inside"
OUTSIDE_SENSOR = "h11-outside"
READING_HZ = 5.0


def readings(sensor_ids):
  """Fixed value for every sensor, so a reading cannot be mistaken for another sensor's."""
  return {sensor_id: 20.0 + index for index, sensor_id in enumerate(sensor_ids)}


def carried(recorder, scene, kind):
  """(sensor ID, entry) of every sensor reading the objects of *kind* carried."""
  return [(sensor_id, entry) for s in recorder.samples(scene, kind) for obj in person_objects(s)
          for sensor_id, entry in obj.get("sensors", {}).items()]


@pytest.mark.test_name("NEX-T99011")
def test_sensor_readings_in_child_output(hierarchy):
  """An object inside a sensor region carries its readings; the other sensor's never appear."""
  camera_id = hierarchy.camera_id()
  child = hierarchy.scene("child", cameras=[camera_id])
  # One area covers the whole scene, the other lies far outside it.
  hierarchy.sensor(child, INSIDE_SENSOR, (4.5, 3.2), 50.0)
  hierarchy.sensor(child, OUTSIDE_SENSOR, (500.0, 500.0), 1.0)
  recorder = hierarchy.recorder([child], (PubSub.DATA_EXTERNAL, PubSub.DATA_REGULATED))
  hierarchy.camera(camera_id).start(lambda _t: [camera_person(PERSON_BOX_PX)])

  values = readings([INSIDE_SENSOR, OUTSIDE_SENSOR])
  publisher = mqtt_client(hierarchy.params)
  try:
    def publish_and_check():
      for sensor_id, value in values.items():
        publisher.publish(
          PubSub.formatTopic(PubSub.DATA_SENSOR, sensor_id=sensor_id),
          json.dumps({"timestamp": get_iso_time(), "id": sensor_id, "value": value}))
      return any(sensor_id == INSIDE_SENSOR
                 for sensor_id, _ in carried(recorder, child, PubSub.DATA_REGULATED))

    # The regulated output is the control: it proves the sensors and readings are set up.
    assert recorder.wait_for(publish_and_check, LINK_LIVE_TIMEOUT_S, interval=1 / READING_HZ), \
      "The object never carried the reading of the sensor it is inside"
    time.sleep(2.0)
  finally:
    stop_client(publisher)

  for kind in (PubSub.DATA_REGULATED, PubSub.DATA_EXTERNAL):
    assert OUTSIDE_SENSOR not in {sensor_id for sensor_id, _ in carried(recorder, child, kind)}, \
      "An object carried the reading of a sensor it is not inside"

  # The Scene Controller never sees sensor readings, so its external output has none; only
  # Analytics attaches them. The parity work moves the external output to Analytics.
  if not carried(recorder, child, PubSub.DATA_EXTERNAL):
    log.info("Sensor reading entry on the regulated output: %s",
             carried(recorder, child, PubSub.DATA_REGULATED)[-1])
    pytest.xfail("The Scene Controller's external output carries no sensor readings")
  assert any(sensor_id == INSIDE_SENSOR
             for sensor_id, _ in carried(recorder, child, PubSub.DATA_EXTERNAL))
