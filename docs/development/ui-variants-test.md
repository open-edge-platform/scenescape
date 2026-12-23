<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# UI variants test (10 minutes)

Three scenes, one switch each. Each pass shows one variant per scene. You pick
the variant by adding a flag to the end of the scene URL. No redeploy and no
**Variants** panel are needed. Commands here are _unverified_.

## 1. Set up (once)

Export `SUPASS`, `MAPBOX_API_KEY` and `OHSOME_API_KEY`, then deploy and create
the two map scenes:

```bash
git checkout experiment/react-ui-variants
make demo
PYTHONPATH=scene_common/src python3 tools/ui_variants_demo/ui_variants_scenes.py seed \
  --rest-url https://localhost/api/v1 --insecure
```

Open the Manager and hard-reload once (Ctrl+Shift+R).

Both map scenes show the area around Bazylika Mariacka in Gdansk (zoom 17.5, a
map about 315 m wide). Mapbox places the basilica about 130 m too far east, so
the map is centered on the geocoded point moved 130 m west. `Variants 3 - GLB
heading` also has one GLB layer, the basilica model `bazylika_mariacka.glb`, 9 m
west and 21 m north of the map center at heading 0°. To change the map, add
`--location`, `--zoom` or `--west-m` to the `seed` command; a new value fetches
a new snapshot. A location that does not geocode to Bazylika Mariacka is
rejected.

## 2. First pass (about 1.5 minutes per scene)

Open the scene from the Manager, add the flag at the end of the address bar
URL, press Enter, then do the task.

| Scene                      | Flag to add                   | Task                                  |
| -------------------------- | ----------------------------- | ------------------------------------- |
| `Variants 1 - OSM`         | `?variants=auto:analytics`    | Create regions and tripwires from OSM |
| `Queuing`                  | `?variants=calibrate:current` | Calibrate one camera                  |
| `Variants 3 - GLB heading` | `?variants=heading:gizmo`     | Set the GLB layer to 90°              |

## 3. Reset

```bash
PYTHONPATH=scene_common/src python3 tools/ui_variants_demo/ui_variants_scenes.py reset \
  --rest-url https://localhost/api/v1 --insecure
```

This restores the scenes and prints their new links. Open the scenes again from
the Manager, not from old URLs.

## 4. Second pass (same scenes, same tasks)

| Scene                      | Flag to add                   |
| -------------------------- | ----------------------------- |
| `Variants 1 - OSM`         | `?variants=auto:generate`     |
| `Queuing`                  | `?variants=calibrate:classic` |
| `Variants 3 - GLB heading` | `?variants=heading:numeric`   |

Optional, 0.5 minutes: on `Variants 3 - GLB heading` add `?variants=heading:both`
and note which control you use first.

## What to look for

- **`auto`:** time to find the action, wrong clicks, use of the area-scoped
  version.
- **`calibrate`:** time to finish, feed card moves and resizes, Details opens,
  correct reading of the fit status.
- **`heading`:** angle error, time, which control you use first in `both`.

## After the test

The variant stays in the browser. Open the **Variants** panel (top right of the
3D view) and click **Reset all**.
