# SPDX-FileCopyrightText: (C) 2021 - 2025 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging, re, sys, threading, time

# Disable logging by default
LVL_TRACK = 0
LVL_CRITICAL = logging.CRITICAL
LVL_ERR = logging.ERROR
LVL_WARN = logging.WARN
LVL_INFO = logging.INFO
LVL_DEBUG = logging.DEBUG
LVL_MIN = 99

# Put this in your program after importing log to enable logging:
# log.LVL_TRACK = 20
# log.LVL_MIN = log.LVL_INFO

def log(*args, level=logging.INFO):
  if not hasattr(log, "logger"):
    log.logger = logging.getLogger(__name__)
    log.logger.setLevel(level)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s",
                                           datefmt="%Y-%m-%d %H:%M:%S"))
    # handler.setFormatter(logging.Formatter("%(message)s"))
    log.logger.addHandler(handler)
  outstr = " ".join(map(str, args))
  log.logger.log(level, outstr)
  return

def info(*args):
  log(*args, level=LVL_INFO)
  return

def debug(*args):
  log(*args, level=LVL_DEBUG)
  return

def warning(*args):
  log(*args, level=LVL_WARN)
  return

def error(*args):
  log(*args, level=LVL_ERR)
  return

def critical(*args):
  log(*args, level=LVL_CRITICAL)
  return

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")

def sanitize(value, max_length=200):
  """Return a single-line, bounded string that is safe to embed in a log message.
  Control characters (including CR/LF) are replaced with a visible escape."""
  text = value if isinstance(value, str) else str(value)
  truncated = len(text) > max_length
  text = _CONTROL_CHARS.sub(lambda m: "\\x%02x" % ord(m.group()) if ord(m.group()) < 256
                            else "\\u%04x" % ord(m.group()), text[:max_length])
  return text + "..." if truncated else text

class LogThrottle:
  """Allows at most one log line per key every `interval` seconds. The number of
  tracked keys is bounded so attacker-chosen keys cannot grow memory without limit."""

  def __init__(self, interval=10.0, max_keys=256):
    self.interval = interval
    self.max_keys = max_keys
    self._last = {}
    self._suppressed = {}
    self._lock = threading.Lock()

  def allow(self, key):
    """Return (allowed, suppressed_count) where suppressed_count is the number of
    calls dropped for this key since the last allowed one."""
    now = time.monotonic()
    with self._lock:
      if key not in self._last:
        if len(self._last) >= self.max_keys:
          self._evictExpired(now)
        # Unseen keys share one bucket while the table is full and until that bucket's
        # interval has passed, so a key never logs again earlier than `interval` after
        # it was last let through
        if len(self._last) >= self.max_keys or self._isRecent(None, now):
          key = None
      if self._isRecent(key, now):
        self._suppressed[key] = self._suppressed.get(key, 0) + 1
        return False, 0
      self._last[key] = now
      return True, self._suppressed.pop(key, 0)

  def _isRecent(self, key, now):
    last = self._last.get(key)
    return last is not None and now - last < self.interval

  def _evictExpired(self, now):
    self._last = {k: t for k, t in self._last.items() if now - t < self.interval}
    self._suppressed = {k: c for k, c in self._suppressed.items() if k in self._last}
