# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import django.core.validators
from django.db import migrations, models

import manager.validators

VIDEO_MAP_REGEX = r'\.(mp4|mov|mkv|webm|avi)$'


def clear_video_maps(apps, schema_editor):
  # A video map never rendered or loaded, and would now fail validation on every edit.
  # Only the reference is cleared; the file stays in media storage.
  Scene = apps.get_model('manager', 'Scene')
  Scene.objects.filter(map__iregex=VIDEO_MAP_REGEX).update(map=None, map_processed=None)


class Migration(migrations.Migration):

  dependencies = [
    ('manager', '0013_dlsps_pipeline_integration'),
  ]

  operations = [
    migrations.RunPython(clear_video_maps, migrations.RunPython.noop),
    migrations.AlterField(
      model_name='scene',
      name='map',
      field=models.FileField(
        blank=True, default=None, null=True, upload_to='',
        validators=[
          django.core.validators.FileExtensionValidator(['glb', 'png', 'jpeg', 'jpg', 'zip', 'ply']),
          manager.validators.validate_map_file,
        ],
        verbose_name='Scene map as .glb or .ply or image or .zip',
      ),
    ),
  ]
