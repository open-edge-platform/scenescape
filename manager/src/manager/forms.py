# SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
import os

from django import forms
from django.conf import settings
from django.db.models import Q
from django.forms import ModelForm, ValidationError

from manager.models import SingletonSensor, Scene, SceneImport, Cam, ChildScene, Pipeline
from manager.pipeline_runtime import parse_tag_filter
from manager.validators import camera_id_topic_error, validate_zip_file
from manager.ppl_generator import (
  PipelineGenerationValueError,
  PipelineGenerationNotImplementedError,
  load_model_config,
)
from manager.ppl_generator.model_chain import parse_model_chain
from scene_common import log
from scene_common.options import SINGLETON_CHOICES, AREA_CHOICES
from scene_common.cam_fields import (
    CAM_FORM_FIELDS, CAM_FORM_ONLY_FIELDS,
    CAM_KUBERNETES_FIELDS, CAM_ADVANCED_FIELDS
)

class PipelineForm(forms.ModelForm):
  pipeline = forms.CharField(label="Pipeline string", strip=False,
                             widget=forms.Textarea(attrs={
                               'class': 'form-control text-monospace',
                               'rows': 12,
                               'spellcheck': 'false',
                             }))

  class Meta:
    model = Pipeline
    fields = ['name', 'pipeline']
    widgets = {'name': forms.TextInput(attrs={'class': 'form-control'})}

  def clean_pipeline(self):
    pipeline = self.cleaned_data['pipeline']
    if not pipeline.strip():
      raise ValidationError("Enter a pipeline string.")
    return pipeline


class PipelineSyncForm(forms.Form):
  """Optional tag filter for "Sync with ViPPET"."""

  MATCH_ANY = 'any'
  MATCH_ALL = 'all'

  tags = forms.CharField(
    label="Tags", required=False, max_length=2000,
    widget=forms.TextInput(attrs={
      'class': 'form-control form-control-sm',
      'placeholder': 'Filter by tags, e.g. Scenescape, Retail',
      'aria-label': 'Filter ViPPET pipelines by tags (comma-separated)',
      'size': 32,
    }))
  tag_match = forms.ChoiceField(
    label="Match", initial=MATCH_ANY, required=False,
    choices=[(MATCH_ANY, 'Any'), (MATCH_ALL, 'All')],
    widget=forms.RadioSelect(attrs={'class': 'form-check-input'}))

  def __init__(self, *args, disabled=False, **kwargs):
    super().__init__(*args, **kwargs)
    if disabled:
      for field in self.fields.values():
        field.disabled = True

  def clean(self):
    cleaned_data = super().clean()
    match_all = cleaned_data.get('tag_match') == self.MATCH_ALL
    try:
      cleaned_data['tag_filter'] = parse_tag_filter(cleaned_data.get('tags'), match_all)
    except ValueError as e:
      self.add_error('tags', str(e))
    return cleaned_data


class CameraPipelineForm(forms.ModelForm):
  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    pipeline_field = self.fields['pipeline']
    assigned = Cam.objects.filter(pipeline__isnull=False)
    if self.instance.pk:
      assigned = assigned.exclude(pk=self.instance.pk)
    pipeline_field.queryset = Pipeline.objects.exclude(
      pk__in=assigned.values('pipeline_id'))
    if not settings.ENABLE_MLOPS_FLOW:
      # Disabled fields ignore submitted data, so the stored association is kept as is.
      pipeline_field.disabled = True
      pipeline_field.widget.attrs['title'] = settings.MLOPS_FLOW_DISABLED_HINT

  def clean_sensor_id(self):
    """Reject IDs that cannot be an MQTT topic level, as the REST API does."""
    sensor_id = self.cleaned_data.get('sensor_id')
    if settings.ENABLE_MLOPS_FLOW:
      error = camera_id_topic_error(sensor_id)
      if error:
        raise ValidationError(f"Camera ID {error}")
    return sensor_id


class CamUpdateForm(CameraPipelineForm):
  class Meta:
    model = Cam
    fields = ['sensor_id', 'name', 'scene', 'pipeline']


class CamCalibrateForm(CameraPipelineForm):
  class Meta:
    model = Cam
    fields = CAM_FORM_FIELDS + ['pipeline']

  def _configurePoseLockedField(self):
    if 'pose_locked' not in self.fields:
      return
    self.fields['pose_locked'].label = 'Pose locked'
    self.fields['pose_locked'].help_text = (
      'When locked, live MQTT extrinsics and optics are ignored and stored '
      'calibration is used.'
    )
    # Calibrate UI recommends locked; existing rows keep their stored value.
    if not self.instance.pk:
      self.fields['pose_locked'].initial = True
    elif self.instance.transforms and not self.is_bound:
      self.fields['pose_locked'].initial = True

  def _configureCreateDefaults(self):
    if 'cv_subsystem' in self.fields:
      self.fields['cv_subsystem'].empty_label = None
      if not self.instance.pk or not self.instance.cv_subsystem:
        self.fields['cv_subsystem'].initial = 'AUTO'
    if not self.instance.pk and not self.fields['modelconfig'].initial:
      self.fields['modelconfig'].initial = 'model_config.json'

    # TODO: enable undistort element when DLSPS image has cameraundistort
    self.fields['undistort'].widget = forms.CheckboxInput(attrs={'disabled': True})
    if not self.instance.pk:
      self.fields['undistort'].initial = False

    if 'use_camera_pipeline' in self.fields:
      self.fields['use_camera_pipeline'].widget = forms.CheckboxInput()
      if not self.instance.pk:
        self.fields['use_camera_pipeline'].initial = False

  def _configureKubernetesWidgets(self):
    if not settings.KUBERNETES_SERVICE_HOST:
      return
    self.fields['camera_pipeline'].widget = forms.Textarea(attrs={
        'rows': 6,
        'cols': 80,
        'style': 'resize: vertical; white-space: pre-wrap; word-wrap: break-word;',
        'placeholder': 'Camera pipeline will be generated automatically when you click "Generate Pipeline Preview" button or save the form.'
    })
    self.fields['detection_labels'].widget = forms.Textarea(attrs={
        'rows': 6,
        'cols': 50,
        'placeholder': 'car\npedestrian\ntrolley'
    })

  def __init__(self, *args, **kwargs):
    self.advanced_fields = CAM_ADVANCED_FIELDS
    self.unsupported_fields = CAM_FORM_ONLY_FIELDS
    self.kubernetes_fields = CAM_KUBERNETES_FIELDS + CAM_ADVANCED_FIELDS
    super().__init__(*args, **kwargs)

    self._configurePoseLockedField()
    self._configureCreateDefaults()

    for field in self.unsupported_fields:
      del self.fields[field]
    if not settings.KUBERNETES_SERVICE_HOST:
      for field in self.kubernetes_fields:
        del self.fields[field]
    self.fields['intrinsics_cx'].widget = forms.TextInput(attrs={'disabled': 'disabled'})
    self.fields['intrinsics_cy'].widget = forms.TextInput(attrs={'disabled': 'disabled'})
    self.fields['width'].widget = forms.HiddenInput()
    self.fields['height'].widget = forms.HiddenInput()
    self.fields['transform_type'].widget = forms.HiddenInput()
    self.fields['sensor_id'].label = "Camera ID"
    self._configureKubernetesWidgets()

class ROIForm(forms.Form):
  rois = forms.CharField()
  tripwires = forms.CharField()

class SingletonCreateForm(forms.ModelForm):
  class Meta:
    model = SingletonSensor
    fields = ['sensor_id', 'name', 'scene', 'singleton_type']
    widgets = {
      'child_type' : forms.RadioSelect(choices=SINGLETON_CHOICES)
    }

  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    self.fields['scene'].required = False
    if 'pose_locked' in self.fields:
      self.fields['pose_locked'].label = 'Pose locked'
      self.fields['pose_locked'].help_text = (
        'When locked, live MQTT extrinsics and optics are ignored and stored '
        'calibration is used.'
      )
      self.fields['pose_locked'].initial = False


class SingletonDetailsForm(ModelForm):
  class Meta:
    model = SingletonSensor
    fields = ('__all__')

class SceneImportForm(ModelForm):
  reuse_existing = forms.BooleanField(required=False, label="Reuse existing scenes",
                                     help_text="Keep existing resources and restore missing hierarchy links.")
  restore_ids = forms.BooleanField(required=False, label="Restore original scene IDs",
                                  help_text="Rejects UUID collisions; leave unchecked to create new IDs.")
  remote_credentials = forms.FileField(required=False, label="Remote MQTT credentials (JSON)",
                                      help_text="Required for remote children; keyed by remote scene UUID.")
  class Meta:
    model = SceneImport
    fields = ('__all__')

class SceneUpdateForm(ModelForm):
  class Meta:
    model = Scene
    fields = ('__all__')

  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    # Stops browsers restoring stale transform values after a reload.
    for name in ('rotation_x', 'rotation_y', 'rotation_z', 'translation_x', 'translation_y', 'translation_z'):
      self.fields[name].widget.attrs['autocomplete'] = 'off'

  def updatePolycamHash(self, zip_file):
    # Re-uploading a zip (even one identical to the current data) must always be allowed to save.
    file_hash = hashlib.sha256(zip_file.read()).hexdigest()
    zip_file.seek(0)
    self.instance.polycam_hash = file_hash
    return

  def clean(self):
    cleaned_data = super().clean()
    new_polycam_file = cleaned_data.get('polycam_data')
    new_map_file = cleaned_data.get('map')
    map_file_ext = os.path.splitext(self.instance.map.name)[1].lower() if self.instance.map else None

    if new_map_file:
      map_file_ext = os.path.splitext(new_map_file.name)[1].lower()
      if map_file_ext == ".zip":
        self.updatePolycamHash(new_map_file)
        validate_zip_file(new_map_file)
    if new_polycam_file:
      self.updatePolycamHash(new_polycam_file)
      validate_zip_file(new_polycam_file, map_file_ext == ".glb")
    else:
      self.instance.polycam_hash = ""

    if cleaned_data['output_lla'] and (cleaned_data.get('map_corners_lla') is None or cleaned_data.get('map') is None):
      raise forms.ValidationError("If 'Output geospatial coordinates' is enabled then map corners LLA and map file are required.")
    return cleaned_data

class SingletonForm(forms.Form):
  area = forms.ChoiceField(choices=AREA_CHOICES,
                           widget=forms.RadioSelect())
  name = forms.CharField()
  sensor_id = forms.CharField()
  scene = forms.ModelChoiceField(queryset=Scene.objects.all())
  sensor_x = forms.CharField()
  sensor_y = forms.CharField()
  sensor_r = forms.CharField(required=False)
  rois = forms.CharField(required=False)
  singleton_type = forms.ChoiceField(choices=SINGLETON_CHOICES)
  sectors = forms.CharField(required=False)

  def clean(self):
    cleaned_data = super().clean()

    rois = json.loads(cleaned_data["rois"])
    area = cleaned_data["area"]
    if area == "poly":
      if len(rois) < 1:
        raise ValidationError("Please draw a custom region (polygon) with at least 3 vertices")
      if len(rois[0]["points"]) < 3:
        raise ValidationError("The custom region (polygon) must have at least 3 vertices")
      for point in rois[0]["points"]:
        try:
          for coord in point:
            float(coord)
        except ValueError:
          raise ValidationError("The polygon vertex coordinates must be floating point numbers.")
    return cleaned_data

class CamCreateForm(CameraPipelineForm):
  class Meta:
    model = Cam
    fields = ['sensor_id', 'name', 'scene', 'pipeline', 'pose_locked']
    labels = {
      'sensor_id': 'Camera ID',
    }

    if settings.KUBERNETES_SERVICE_HOST:
      fields.extend(['command', 'camerachain'])

  def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    self.fields['scene'].required = False
    if 'pose_locked' in self.fields:
      self.fields['pose_locked'].label = 'Pose locked'
      self.fields['pose_locked'].help_text = (
        'When locked, live MQTT extrinsics and optics are ignored and stored '
        'calibration is used.'
      )
      self.fields['pose_locked'].initial = False

  def clean_camerachain(self):
    """Reject camerachain values that reference models missing from model-config."""
    camerachain = self.cleaned_data.get('camerachain', '').strip()
    if not camerachain:
      return camerachain

    model_config_filename = getattr(self.instance, 'modelconfig', None) or 'model_config.json'
    try:
      model_config = load_model_config(model_config_filename)
      parse_model_chain(camerachain, settings.MODEL_ROOT, model_config)
    except (PipelineGenerationValueError, PipelineGenerationNotImplementedError) as e:
      raise ValidationError(str(e)) from e
    except Exception as e:
      # Malformed (but JSON-valid) model configs can raise unexpected errors;
      # convert to a safe validation message instead of a 500 and log details.
      log.error(f"Unexpected error validating camerachain: {e}")
      raise ValidationError("Unable to validate camera chain against model config.") from e

    return camerachain

class ChildSceneForm(forms.ModelForm):
  class Meta:
    model = ChildScene
    child_types = [
      ('local', 'local'),
      ('remote', 'remote')
    ]
    fields = ['child_type', 'child', 'remote_child_id', 'child_name', 'parent', 'host_name', \
          'mqtt_username', 'mqtt_password', 'retrack', 'transform_type', \
          'transform1', 'transform2', 'transform3', 'transform4', \
          'transform5', 'transform6', 'transform7', 'transform8', \
          'transform9', 'transform10', 'transform11', 'transform12', \
          'transform13', 'transform14', 'transform15', 'transform16']
    widgets = {
      'child_type' : forms.RadioSelect(choices=child_types),
      'retrack': forms.CheckboxInput(),
    }

  def __init__(self, *args, **kwargs):
    super(ChildSceneForm, self).__init__(*args, **kwargs)
    childScenes = ChildScene.objects.all()
    filteredScenes = Scene.objects.all()
    is_update = hasattr(self.instance, "parent")

    if is_update:
      parent = self.instance.parent
      self.fields['parent'].queryset = Scene.objects.filter(name=self.instance.parent)
      self.fields['child'].queryset = Scene.objects.filter(name=self.instance.child)
    else:
      parent = self.initial.get('parent', None)
      self.fields['parent'].queryset = Scene.objects.all()
      self.fields['child'].queryset = Scene.objects.none()

    # Filter out all the Scenes that have a parent and ones that create circular dependencies
    for childObj in childScenes:
      filteredScenes = filteredScenes.filter(~Q(name=childObj.child))
      if self._isParentInHierarchy(parent, childObj):
        filteredScenes = filteredScenes.filter(~Q(name=childObj.parent))

    self.fields['child'].queryset |= filteredScenes
    return

  def _isParentInHierarchy(self, parent, child):
    stack = [child]
    while stack:
      current_child = stack.pop()
      if parent == current_child.child:
        return True
      for childObj in ChildScene.objects.filter(parent=current_child.child):
        stack.append(childObj)
    return False

  def clean(self):
    cleaned_data = super().clean()
    if cleaned_data['child_type'] == 'remote':
      if cleaned_data['child_name'] == cleaned_data['parent'].name:
        self.add_error('child_name', "Parent and child cannot have same name.")
      elif cleaned_data['remote_child_id'] == cleaned_data['parent'].id:
        self.add_error('remote_child_id', "Parent and child cannot have same id.")
      elif Scene.objects.filter(id=cleaned_data['remote_child_id']).exists():
        self.add_error('remote_child_id', "Scene with this id already exists. Create a local child scene.")
    return cleaned_data
