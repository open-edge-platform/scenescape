<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# UI variants test

Three scenes, one switch each.

## Set up

Export `SUPASS`, `MAPBOX_API_KEY` and `OHSOME_API_KEY`, then deploy and create
the two map scenes:

```bash
git checkout experiment/react-ui-variants
make demo
PYTHONPATH=scene_common/src python3 tools/ui_variants_demo/ui_variants_scenes.py seed \
  --rest-url https://localhost/api/v1 --insecure
```

Open the Manager and hard-reload once (Ctrl+Shift+R).


## Reset

```bash
PYTHONPATH=scene_common/src python3 tools/ui_variants_demo/ui_variants_scenes.py reset \
  --rest-url https://localhost/api/v1 --insecure
```



## What to look for

Switch variants in the **Variants** panel (top right of the 3D view). The
visible difference in each scene:

- **`auto`** (`Variants 1 - OSM`): where the OSM auto-generate buttons are.
  `analytics` puts them in the Analytics menu next to Region and Tripwire.
  `generate` adds a separate Generate menu to the toolbar, and its buttons also
  appear in the bar after you select an area on the map.
- **`calibrate`** (`Queuing`): where the camera feed sits. `current` shows a
  floating, movable, resizable feed card over the 3D view with a wizard bar.
  `classic` docks the feed to the right of the 3D view (split screen, fixed
  width) and puts camera, pose lock, origin and fx/fy inline in the bar, with
  no Details panel.
- **`heading`** (`Variants 3 - GLB heading`): how you set the GLB layer's
  rotation. `gizmo` uses the Rotate tool in the 3D view, `numeric` adds a
  **Heading (°)** field in the Properties panel, `both` offers both.

Measure time, wrong clicks, and for `heading` the angle error and which control
you use first in `both`.

## After the test

The variant stays in the browser. Open the **Variants** panel (top right of the
3D view) and click **Reset all**.
