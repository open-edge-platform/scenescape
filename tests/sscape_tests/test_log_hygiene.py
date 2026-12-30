# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace
from unittest.mock import patch

from scene_common import log
from scene_common import mqtt
from scene_common.mqtt import PubSub


def test_sanitize_escapes_control_characters_and_bounds_length():
  assert log.sanitize("a\r\nINFO forged\x1b[31m") == "a\\x0d\\x0aINFO forged\\x1b[31m"
  assert log.sanitize("a\u2028b") == "a\\u2028b"
  assert log.sanitize("x" * 500) == "x" * 200 + "..."
  assert log.sanitize(ValueError("bad\nvalue")) == "bad\\x0avalue"


def test_log_throttle_limits_per_key_and_bounds_keys():
  throttle = log.LogThrottle(interval=1000, max_keys=4)
  assert throttle.allow("a") == (True, 0)
  assert throttle.allow("a") == (False, 0)
  assert throttle.allow("a") == (False, 0)
  for key in "bcd":
    assert throttle.allow(key)[0]
  # Key table is full: new keys share one overflow bucket.
  assert throttle.allow("e")[0]
  assert not throttle.allow("f")[0]
  assert len(throttle._last) <= 5

  expired = log.LogThrottle(interval=0)
  expired.allow("a")
  assert expired.allow("a") == (True, 0)


def test_mqtt_callback_error_flood_logs_bounded_and_sanitized():
  pubsub = PubSub.__new__(PubSub)

  def callback(client, userdata, message):
    raise ValueError("secret detail")

  wrapped = pubsub.wrapCallback(callback)
  with patch.object(mqtt, "_callbackErrorThrottle", log.LogThrottle(interval=1000)), \
       patch.object(mqtt.log, "error") as error:
    for i in range(500):
      wrapped(None, None, SimpleNamespace(topic=f"a/b\n{i}"))

  assert error.call_count == 1
  message = error.call_args.args[0]
  assert "\n" not in message
  assert "secret detail" not in message
