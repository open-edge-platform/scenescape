# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from django.db import migrations


class Migration(migrations.Migration):

  dependencies = [
    ("manager", "0019_merge_scene_map_formats"),
    ("manager", "0020_meshgenerationrequest_replace_glb"),
  ]

  operations = []
