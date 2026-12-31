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


def test_log_throttle_overflow_bucket_expires_as_a_whole():
  clock = [0.0]
  with patch.object(log.time, "monotonic", lambda: clock[0]):
    throttle = log.LogThrottle(interval=10, max_keys=2)
    outcomes = []
    for when, key in ((0, "a"), (0, "b"), (1, "c"), (10.1, "c"), (10.9, "c"), (11.0, "c")):
      clock[0] = when
      outcomes.append(throttle.allow(key)[0])
  # "c" first goes through the shared overflow bucket at t=1: it must not log again before
  # that bucket's interval has passed (t=11), even though "a" and "b" expire at t=10
  assert outcomes == [True, True, True, False, False, True]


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


def test_mqtt_callback_error_throttle_is_per_callback_not_per_name():
  pubsub = PubSub.__new__(PubSub)
  other_pubsub = PubSub.__new__(PubSub)

  def make_callback():
    # Same __name__ ("callback") for every instance, like the lambdas made per catalog
    def callback(client, userdata, message):
      raise ValueError("boom")
    return callback

  first, second = make_callback(), make_callback()
  assert first.__name__ == second.__name__
  wrapped = [pubsub.wrapCallback(first), pubsub.wrapCallback(second),
             other_pubsub.wrapCallback(first)]
  with patch.object(mqtt, "_callbackErrorThrottle", log.LogThrottle(interval=1000)), \
       patch.object(mqtt.log, "error") as error:
    for _ in range(20):
      for call in wrapped:
        call(None, None, SimpleNamespace(topic="a/b"))

  # one report for each distinct (client, callback) pair, the repeats are suppressed
  assert error.call_count == 3
