# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from django.db import migrations, models


class Migration(migrations.Migration):

  dependencies = [
    ('manager', '0019_geospatial_glb_layers'),
  ]

  operations = [
    migrations.AddField(
      model_name='meshgenerationrequest',
      name='replace_glb',
      field=models.BooleanField(
        default=False,
        help_text='The user confirmed replacing the GLB applied when the job started'),
    ),
  ]
