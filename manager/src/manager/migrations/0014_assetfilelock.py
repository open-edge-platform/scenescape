# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from django.db import migrations, models


class Migration(migrations.Migration):
  dependencies = [('manager', '0013_dlsps_pipeline_integration')]

  operations = [
    migrations.CreateModel(
      name='AssetFileLock',
      fields=[
        ('id', models.AutoField(auto_created=True, primary_key=True,
                               serialize=False, verbose_name='ID')),
        ('revision', models.BigIntegerField(default=0)),
      ],
    ),
  ]
