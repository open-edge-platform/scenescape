# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from django.db import migrations, models


class Migration(migrations.Migration):

  dependencies = [
    ('manager', '0020_scene_glb_apply_all'),
  ]

  operations = [
    migrations.AddField(
      model_name='glblayer',
      name='name',
      field=models.CharField(blank=True, default='', max_length=100),
    ),
  ]
