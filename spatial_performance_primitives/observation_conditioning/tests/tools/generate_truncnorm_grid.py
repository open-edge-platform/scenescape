#!/usr/bin/env python3
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Write the SciPy truncated-normal grid that the C++ `detail::truncnorm_mv` test reads (WP 4.4).

Arrays: `a`, `b`, `loc`, `scale` (inputs) and `mean`, `var` (SciPy outputs), all float64, plus
the SciPy version in the metadata. Run it in the test container with the reference numerics
(see the package Makefile).
"""

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scipy  # noqa: E402

from oc_corpus.ocb import write_ocb  # noqa: E402
from test_truncnorm_spec import grid, scipy_mv  # noqa: E402


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--out", required=True, type=Path)
  args = parser.parse_args()
  rows = [(a, b, loc, scale) for loc, scale in ((0.0, 1.0), (12.5, 0.3), (-3.0, 7.0))
          for a, b in grid()]
  rows += [(1.0, 1.0, 0.0, 1.0), (2.0, 1.0, 0.0, 1.0), (0.0, 1.0, 0.0, 0.0)]   # NaN cases
  inputs = np.array(rows, dtype=np.float64)
  outputs = np.array([scipy_mv(*row) for row in rows], dtype=np.float64)
  arrays = {"a": inputs[:, 0], "b": inputs[:, 1], "loc": inputs[:, 2], "scale": inputs[:, 3],
            "mean": outputs[:, 0], "var": outputs[:, 1]}
  write_ocb(args.out, arrays, {"format": "OCB1", "kind": "truncnorm-grid",
                               "scipy": scipy.__version__, "rows": len(rows)})
  print(f"wrote {args.out}: {len(rows)} rows")


if __name__ == "__main__":
  main()
