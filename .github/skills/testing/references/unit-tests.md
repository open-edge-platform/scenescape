<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Unit Tests

**Location**:

| Code under test | Put unit tests in |
| --- | --- |
| Product / service code (`scene_common`, controller, manager, mapping, …) | `tests/sscape_tests/<module>/` or that product service’s `*/tests/` (e.g. `mapping/tests/`) |
| Miscellaneous / non-product code (`tools/`, scripts, harnesses, eval helpers) | **Next to the code** — e.g. `tools/upgrade/tests/`, `tools/ptz_onboarding/tests/` |

Do **not** put tool/misc unit tests under `tests/sscape_tests/`. That tree is for product unit coverage collected by `make run_unit_tests`. Tool suites use their own targets (e.g. `make run_upgrade_tests`) or narrow pytest paths.

**Rules**:

- Fast, no Docker / MQTT / REST / DB
- Mock external dependencies
- Prefer fixtures in the nearest `conftest.py` (including colocated tool `tests/conftest.py` for import-path bootstrap)
- Real examples: `tests/sscape_tests/geometry/`, `tests/sscape_tests/schema/`, `tools/upgrade/tests/`
- **No Zephyr IDs**: do **not** add `@pytest.mark.test_name("NEX-T#####")` or
  `TEST_NAME = "NEX-T…"`. `make check-zephyr-ids` ignores `tests/sscape_tests/` and does
  not collect trees outside `tests/` (colocated tool tests). Do not copy IDs from related
  UI/functional tests.

## Minimal pattern

```python
# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import pytest
from unittest.mock import Mock

import scene_common.geometry as geometry

class TestPoint:
  def test_point_creation_2d(self):
    point = geometry.Point(4.0, 6.0)
    assert point.x == 4.0
    assert point.y == 6.0
    assert not point.is3D

  def test_point_creation_invalid(self):
    with pytest.raises(TypeError):
      geometry.Point(None, None)

def test_external_client_mocked():
  client = Mock()
  client.get.return_value = {"status": "ok"}
  assert client.get("/health")["status"] == "ok"
  client.get.assert_called_once_with("/health")
```

Mock external I/O (MQTT, REST, OpenCV, DB). Prefer fixtures in the nearest `conftest.py`.
No `test_name` marker in the example — that is intentional for unit tests.
