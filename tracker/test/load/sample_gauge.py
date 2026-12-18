#!/usr/bin/env python3

# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Record the peak of a Prometheus gauge (summed over its labels) while a load run is in progress.

Usage: sample_gauge.py METRICS_URL GAUGE_NAME OUTPUT_PATH

Runs until terminated. OUTPUT_PATH holds the highest value seen so far, so it is complete whenever
the process is stopped. Needed because a gauge read after the load has stopped no longer includes
child tracks, which expire after max_unreliable_time_s.
"""

import sys
import time

import requests
from prometheus_client.parser import text_string_to_metric_families

SAMPLE_INTERVAL_S = 0.5


def gauge_total(url, name):
  response = requests.get(url, timeout=5)
  response.raise_for_status()
  values = [
      sample.value
      for family in text_string_to_metric_families(response.text) if family.name == name
      for sample in family.samples
  ]
  return sum(values) if values else None


def main(argv):
  if len(argv) != 4:
    sys.exit(__doc__)
  url, name, output_path = argv[1:]
  peak = None
  while True:
    try:
      value = gauge_total(url, name)
    except requests.RequestException:
      value = None
    if value is not None and (peak is None or value > peak):
      peak = value
      with open(output_path, "w") as output:
        output.write(f"{peak:.0f}\n")
    time.sleep(SAMPLE_INTERVAL_S)


if __name__ == "__main__":
  main(sys.argv)
