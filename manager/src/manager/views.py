# SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import functools
import json
import math
import os
import random
import time
import traceback
import uuid
from collections import namedtuple
from functools import partial, wraps
import tempfile
import subprocess
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import user_passes_test
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth import user_logged_in, user_login_failed
from django.contrib.sessions.models import Session
from rest_framework.authtoken.models import Token
from django.db import IntegrityError, transaction
from django.utils.decorators import method_decorator
from django.dispatch.dispatcher import receiver
from django.http import FileResponse, HttpResponse, HttpResponseNotFound, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView
from django.core.files.storage import default_storage
from django.urls import reverse
from rest_framework.exceptions import ParseError
from rest_framework.views import APIView
from rest_framework.authentication import SessionAuthentication, TokenAuthentication
from rest_framework.exceptions import ParseError

from manager.api import IsAdminOrReadOnly
from manager import osm_query, osm_roi, osm_tripwire, glb_staging, glb_state
from manager.ppl_generator import generate_pipeline_string_from_dict, PipelineGenerationValueError, PipelineGenerationNotImplementedError
from manager.pipeline_runtime import PipelineSyncError, reconcile_camera_pipeline, \
  reconcile_pipeline_cameras, sync_vippet_pipelines
from manager.models import Scene, ChildScene, \
  Cam, Asset3D, Pipeline, \
  SingletonSensor, SingletonScalarThreshold, \
  Region, RegionPoint, Tripwire, TripwirePoint, \
  SingletonAreaPoint, UserSession, FailedLogin, \
  RegionOccupancyThreshold, SceneImport, sendUpdateCommand
from manager.forms import CamCalibrateForm, ROIForm, SingletonForm, SingletonDetailsForm, \
  SceneUpdateForm, SceneImportForm, CamCreateForm, CamUpdateForm, SingletonCreateForm, ChildSceneForm, PipelineForm, \
  PipelineSyncForm
from manager.validators import add_form_error, validate_uuid


def _is_number(v):
  """True for real, finite numbers; rejects bool (an int subclass) and NaN/Infinity."""
  return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


MIN_REGION_POINTS = 3
MIN_TRIPWIRE_POINTS = 2


def _valid_points(points, min_points):
  """True if points has at least min_points entries, each an [x, y] pair of finite, non-bool numbers."""
  return isinstance(points, (list, tuple)) and len(points) >= min_points and all(
    isinstance(p, (list, tuple)) and len(p) == 2 and _is_number(p[0]) and _is_number(p[1])
    for p in points)


REGION_NAME_MAX_LENGTH = Region._meta.get_field('name').max_length
REGION_TYPE_MAX_LENGTH = Region._meta.get_field('roi_type').max_length
TRIPWIRE_NAME_MAX_LENGTH = Tripwire._meta.get_field('name').max_length
TRIPWIRE_TYPE_MAX_LENGTH = Tripwire._meta.get_field('tripwire_type').max_length


def _check_name_and_type(noun, name, item_type, name_max, type_max):
  """Raise ValueError (reported as a 400) if a name or type is longer than its column allows."""
  if len(name) > name_max:
    raise ValueError(f'{noun} name must be at most {name_max} characters')
  if len(item_type) > type_max:
    raise ValueError(f'{noun} type must be at most {type_max} characters')


def _write_points(point_model, owner_field, owner, points):
  """Store points in order through their sequence field; reuse unchanged rows, drop the rest.

  Reads order by (sequence, id), so a moved point keeps its place instead of moving to the
  end as a new row, which would silently flip a tripwire's direction.
  """
  owner_filter = {owner_field: owner}
  kept_ids = set()
  for point_idx, (x, y) in enumerate(points):
    point, _ = point_model.objects.update_or_create(x=x, y=y, sequence=point_idx, **owner_filter)
    kept_ids.add(point.id)
  point_model.objects.filter(**owner_filter).exclude(id__in=kept_ids).delete()


def _scoped_uuid(model, query_uuid, scene):
  """Force a fresh uuid if the client-supplied one belongs to another scene,
  so a reused/guessed uuid can't reassign that scene's region/tripwire."""
  if model.objects.filter(uuid=query_uuid).exclude(scene=scene).exists():
    return uuid.uuid4()
  return query_uuid


def _dedupe_name(name, seen):
  """Append a numeric suffix to keep a name unique within one save batch.

  shortcut: silently renames rather than rejecting the save; upgrade to a form
  error if users need to be told about the collision instead.
  """
  seen[name] = seen.get(name, 0) + 1
  return name if seen[name] == 1 else f"{name}-{seen[name]}"


def _uuid_and_name(model, scene, item_uuid, title, default_prefix, seen_names):
  """Resolve the uuid and de-duplicated name for one region/tripwire from a form save."""
  # when a new item is created its uuid is invalid
  query_uuid = item_uuid if isinstance(item_uuid, str) and validate_uuid(item_uuid) else uuid.uuid4()
  query_uuid = _scoped_uuid(model, query_uuid, scene)
  name = str(title) if title else f"{default_prefix}_{query_uuid}"
  return query_uuid, _dedupe_name(name, seen_names)

from scene_common.options import *
from scene_common.scene_model import SceneModel
from scene_common.transform import applyChildTransform
from scene_common import log

@receiver(user_login_failed)
def login_has_failed(sender, credentials, request, **kwargs):
  user = FailedLogin.objects.filter(ip=request.META.get('REMOTE_ADDR')).first()
  if user:
    log.warning("User had already failed a login will update delay")
    old_delay = user.delay
    user.delay = random.uniform(0.1, old_delay + 0.9)
    user.save()
  else:
    FailedLogin.objects.create(ip=request.META.get('REMOTE_ADDR'), delay=0.7)
    log.warning("User 1st wrong credentials attempt")

@receiver(user_logged_in)
def remove_other_sessions(sender, user, request, **kwargs):
  # Force other sessions to expire
  old_sessions = Session.objects.filter(usersession__user=user)

  request.session.save()

  old_sessions = old_sessions.exclude(session_key=request.session.session_key)
  if old_sessions:
    for session in old_sessions:
      session.delete()

  # create a link from the user to the current session (for later removal)
  UserSession.objects.get_or_create(
      user=user,
      session=Session.objects.get(pk=request.session.session_key)
  )
  failed_login = FailedLogin.objects.filter(ip=request.META.get('REMOTE_ADDR'))
  if failed_login:
    failed_login.delete()

class SuperUserCheck(UserPassesTestMixin):
  def test_func(self):
    return self.request.user.is_superuser


class MlopsFlowSuperUserCheck(SuperUserCheck):
  """Superuser-only MLOps Flow views; forbidden while ENABLE_MLOPS_FLOW is off."""

  def test_func(self):
    return super().test_func() and settings.ENABLE_MLOPS_FLOW


def _mlops_atomic(view):
  """Keep camera view locking and its transaction exclusive to the MLOps Flow."""
  @wraps(view)
  def wrapped(*args, **kwargs):
    if settings.ENABLE_MLOPS_FLOW:
      with transaction.atomic():
        return view(*args, **kwargs)
    return view(*args, **kwargs)
  return wrapped


def superuser_required(view_func=None, redirect_field_name=REDIRECT_FIELD_NAME,
                   login_url='sign_in'):

  actual_decorator = user_passes_test(
      lambda u: u.is_active and u.is_superuser,
      login_url=login_url,
      redirect_field_name=redirect_field_name
  )
  if view_func:
    return actual_decorator(view_func)
  return actual_decorator

@login_required(login_url="sign_in")
def index(request):
  scenes = Scene.objects.order_by('name')
  context = {'scenes': scenes}
  return render(request, 'sscape/index.html', context)

def _media_request_authenticated(request):
  """!True for a logged-in browser session or a valid API token.

  Scene map files live under /media/. The handheld downloads them with the
  same Token header as the REST API. This view used to accept only a Django
  session, so that download returned 401 even after a successful API login.
  """
  user = getattr(request, "user", None)
  if user is not None and user.is_authenticated:
    return True
  header = request.META.get("HTTP_AUTHORIZATION", "")
  scheme, _, key = header.partition(" ")
  if scheme.lower() != "token" or not key.strip():
    return False
  try:
    token = Token.objects.select_related("user").get(key=key.strip())
  except Token.DoesNotExist:
    return False
  return bool(token.user.is_active)


def protected_media(request, path, media_root):
  if _media_request_authenticated(request):
    if path != "":
      media_root_real = os.path.realpath(media_root)
      file = os.path.realpath(os.path.join(media_root, path))
      # startswith (not commonpath) is required here: it's the check CodeQL's
      # path-injection analysis recognizes as sanitizing the path below.
      if file.startswith(media_root_real + os.sep) and os.path.isfile(file):
        response = FileResponse(open(file, 'rb'))
        return response
    return HttpResponseNotFound()
  return HttpResponse("401 Unauthorized", status=401)

@superuser_required
def list_resources(request, folder_name):
  """! List files in folder_name inside MEDIA_ROOT and return them as JSON."""
  media_root_real = os.path.realpath(settings.MEDIA_ROOT)
  base_path = os.path.realpath(os.path.join(settings.MEDIA_ROOT, folder_name))
  # startswith (not commonpath) is required here: it's the check CodeQL's
  # path-injection analysis recognizes as sanitizing the path below.
  if base_path.startswith(media_root_real + os.sep) and os.path.isdir(base_path):
    files = [f for f in os.listdir(base_path) if os.path.isfile(os.path.join(base_path, f))]
    return JsonResponse({"files": files})
  return JsonResponse({"error": "Invalid folder"}, status=400)

def _scene_detail_context(scene, **extra):
  """Template context for sceneDetail.html; shared so error re-renders keep the OSM controls."""
  child_rois, child_trips, child_sensors = getAllChildrenMetaData(scene.id)

  osm_roi_disabled_reason = None
  if scene.map_type != 'geospatial_map':
    osm_roi_disabled_reason = "Scene map is not geospatial"
  elif not os.environ.get(osm_query.API_KEY_ENV_VAR):
    osm_roi_disabled_reason = f"OSM API key ({osm_query.API_KEY_ENV_VAR}) is not configured"

  osm_tripwire_categories = [
    {'key': key, 'label': label} for key, label in osm_tripwire.TRIPWIRE_CATEGORY_LABELS.items()
  ]

  return {'scene': scene, 'child_rois': child_rois, 'child_tripwires': child_trips,
          'child_sensors': child_sensors, 'osm_roi_disabled_reason': osm_roi_disabled_reason,
          'osm_tripwire_categories': osm_tripwire_categories, **extra}

@login_required(login_url="sign_in")
def sceneDetail(request, scene_id):
  scene = get_object_or_404(Scene, pk=scene_id)
  return render(request, 'sscape/sceneDetail.html', _scene_detail_context(scene))

@login_required(login_url="sign_in")
def child_scene_metadata(request, scene_id):
  """Return the current transformed child overlays for a parent scene."""
  scene = get_object_or_404(Scene, pk=scene_id)
  rois, tripwires, sensors = getAllChildrenMetaData(scene.id)
  return JsonResponse({
    'rois': json.loads(rois),
    'tripwires': json.loads(tripwires),
    'sensors': json.loads(sensors),
  })

@superuser_required
def saveROI(request, scene_id):
  scene = get_object_or_404(Scene, pk=scene_id)

  if request.method == 'POST':
    form = ROIForm(request.POST)
    if form.is_valid():
      try:
        # Inner atomic block so a tripwire validation error also rolls back region changes;
        # ATOMIC_REQUESTS alone would commit them because the 400 is returned, not raised.
        with transaction.atomic():
          regions_changed = saveRegionData(scene, form)
          tripwires_changed = saveTripwireData(scene, form)
      except ValueError as e:
        form.add_error(None, str(e))
        return render(request, 'sscape/sceneDetail.html',
                      _scene_detail_context(scene, form=form), status=400)
      # Single batched notification per save, regardless of how many regions/tripwires changed.
      if regions_changed or tripwires_changed:
        transaction.on_commit(lambda: sendUpdateCommand(scene_id=scene.id))
      return redirect('/' + str(scene.id))
    else:
      log.error("Form bad", request.POST)
  else:
    form = ROIForm(initial = {'rois': scene.roiJSON()})
  return render(request, 'sscape/sceneDetail.html', _scene_detail_context(scene, form=form))

def saveTripwireData(scene, form):
  """Save tripwires from the form. Returns True if anything was created, updated or deleted.

  Notification is batched by the caller (saveROI) instead of per-tripwire, to avoid
  flooding MQTT with one update per tripwire in a single save.
  """
  jdata = json.loads(form.cleaned_data['tripwires'],
                        object_hook=lambda d: namedtuple('X', d.keys())(*d.values()))

  if not all(_valid_points(trip.points, MIN_TRIPWIRE_POINTS) for trip in jdata):
    raise ValueError(f'Each tripwire needs at least {MIN_TRIPWIRE_POINTS} numeric, finite [x, y] points')

  current_tripwire_ids = set()
  changed = False
  seen_names = {}

  for trip in jdata:
    changed = True
    query_uuid, trip_title = _uuid_and_name(
      Tripwire, scene, trip.uuid, trip.title, 'tripwire', seen_names)
    trip_type = str(getattr(trip, 'type', '') or '')
    _check_name_and_type(
      'Tripwire', trip_title, trip_type, TRIPWIRE_NAME_MAX_LENGTH, TRIPWIRE_TYPE_MAX_LENGTH)

    tripwire, _ = Tripwire.objects.update_or_create(uuid=query_uuid, defaults={
        'scene':scene, 'name':trip_title, 'tripwire_type':trip_type,
      })
    current_tripwire_ids.add(tripwire.uuid)

    # point order sets the tripwire's +1 direction, so it must survive an endpoint edit
    _write_points(TripwirePoint, 'tripwire', tripwire, trip.points)

  # delete older tripwires; bulk delete (not per-instance) to avoid triggering
  # the model's own per-instance notifydbupdate() on top of the batched notification
  tripwires_to_delete = Tripwire.objects.filter(scene=scene).exclude(uuid__in=current_tripwire_ids)
  if tripwires_to_delete.exists():
    changed = True
  TripwirePoint.objects.filter(tripwire__in=tripwires_to_delete).delete()
  tripwires_to_delete.delete()

  return changed

def _save_one_region(scene, roi, seen_names):
  """Create/update one Region (with its points and optional sectors) from a parsed roi.

  Returns the saved Region.
  """
  # Use the provided title or default to "roi_<query_uuid>"
  query_uuid, roi_title = _uuid_and_name(Region, scene, roi.uuid, roi.title, 'roi', seen_names)
  roi_type = str(getattr(roi, 'type', '') or '')
  _check_name_and_type('Region', roi_title, roi_type, REGION_NAME_MAX_LENGTH, REGION_TYPE_MAX_LENGTH)

  region, _ = Region.objects.update_or_create(uuid=query_uuid, defaults={
    'scene': scene,
    'name': roi_title,
    'volumetric': getattr(roi, 'volumetric', False),
    'height': getattr(roi, 'height', 1),
    'buffer_size': getattr(roi, 'buffer_size', 0),
    'roi_type': roi_type
    })

  # sequence field stores order of points
  _write_points(RegionPoint, 'region', region, roi.points)

  if hasattr(roi, 'sectors'):
    sectors = [{"color": sector.color, "color_min": sector.color_min} for sector in roi.sectors]
    RegionOccupancyThreshold.objects.update_or_create(region=region, defaults={
      'sectors': sectors, 'range_max': roi.range_max
    })

  return region


def saveRegionData(scene, form):
  """Save regions (manual or OSM-derived) from the form. Returns True if anything was
  created, updated or deleted.

  Notification is batched by the caller (saveROI) instead of per-region, to avoid
  flooding MQTT with one update per region in a single save (e.g. 50 OSM ROIs).
  """
  jdata = json.loads(form.cleaned_data['rois'],
                        object_hook=lambda d: namedtuple('X', d.keys())(*d.values()))

  if not all(_valid_points(roi.points, MIN_REGION_POINTS) for roi in jdata):
    raise ValueError(f'Each roi needs at least {MIN_REGION_POINTS} numeric, finite [x, y] points')

  current_region_ids = set()
  changed = False
  seen_names = {}

  for roi in jdata:
    changed = True
    region = _save_one_region(scene, roi, seen_names)
    current_region_ids.add(region.uuid)

  # delete older rois; bulk delete (not per-instance) to avoid triggering the
  # model's own per-instance notifydbupdate() on top of the batched notification
  regions_to_delete = Region.objects.filter(scene=scene).exclude(uuid__in=current_region_ids)
  if regions_to_delete.exists():
    changed = True
  RegionPoint.objects.filter(region__in=regions_to_delete).delete()
  RegionOccupancyThreshold.objects.filter(region__in=regions_to_delete).delete()
  regions_to_delete.delete()

  return changed

#Cam CRUD
class CamCreateView(SuperUserCheck, CreateView):
  model = Cam
  form_class = CamCreateForm
  template_name = "cam/cam_create.html"

  def get_initial(self):
    initial = super().get_initial()
    scene_id = self.request.GET.get('scene')
    if scene_id:
      try:
        scene = Scene.objects.get(id=scene_id)
        initial['scene'] = scene
      except Scene.DoesNotExist:
        pass
    return initial

  def form_valid(self, form):
    form.instance.type = 'camera'
    response = super(CamCreateView, self).form_valid(form)
    _reconcile_camera_pipeline(self.request, self.object)
    return response

  # Return 400 Bad Request when form validation fails
  def form_invalid(self, form):
    return self.render_to_response(self.get_context_data(form=form), status=400)

  def get_success_url(self):
    if self.object.scene is not None:
      scene_id = self.object.scene.id
      return '/' + str(scene_id)
    return reverse_lazy('cam_list')

class CamDeleteView(SuperUserCheck, DeleteView):
  model = Cam
  template_name = "cam/cam_delete.html"

  def get_success_url(self):
    if self.object.scene is not None:
      scene_id = self.object.scene.id
      return '/' + str(scene_id)
    return reverse_lazy('cam_list')

class CamDetailView(SuperUserCheck, DetailView):
  model = Cam
  template_name = "cam/cam_detail.html"

class CamListView(LoginRequiredMixin, ListView):
  model = Cam
  template_name = "cam/cam_list.html"

@method_decorator(_mlops_atomic, name='post')
class CamUpdateView(SuperUserCheck, UpdateView):
  model = Cam
  form_class = CamUpdateForm
  template_name = "cam/cam_update.html"

  def get_queryset(self):
    return _cameras_for(self.request)

  def form_valid(self, form):
    response = super().form_valid(form)
    _reconcile_camera_pipeline(self.request, self.object)
    return response

  def get_success_url(self):
    if self.object.scene is not None:
      scene_id = self.object.scene.id
      return '/' + str(scene_id)
    return reverse_lazy('cam_list')

#Scene CRUD
class SceneCreateView(SuperUserCheck, CreateView):
  model = Scene
  fields = ['name', 'map_type', 'map', 'scale', 'output_lla', 'map_corners_lla',
            'geospatial_provider', 'map_zoom', 'map_center_lat', 'map_center_lng', 'map_bearing']
  template_name = "scene/scene_create.html"
  success_url = reverse_lazy('index')

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context['google_maps_api_key'] = settings.GOOGLE_MAPS_API_KEY
    context['mapbox_api_key'] = settings.MAPBOX_API_KEY
    return context

  def form_valid(self, form):
    # Check if a generated map filename was provided
    generated_filename = self.request.POST.get('generated_map_filename')
    if generated_filename:
      # Set the map field to the generated file
      form.instance.map = generated_filename
    return super().form_valid(form)

class SceneDeleteView(SuperUserCheck, DeleteView):
  model = Scene
  template_name = "scene/scene_delete.html"
  success_url = reverse_lazy('index')

class SceneDetailView(LoginRequiredMixin, DetailView):
  model = Scene
  template_name = "scene/scene_detail.html"

  def get_context_data(self, **kwargs):
    # Call the base implementation first to get a context
    context = super().get_context_data(**kwargs)
    # Add in a QuerySet of all available 3D assets
    context['assets'] = Asset3D.objects.all()
    context['child_rois'], context['child_tripwires'], context['child_sensors'] = getAllChildrenMetaData(context['scene'].id)

    return context

class SceneListView(LoginRequiredMixin, ListView):
  model = Scene
  template_name = "scene/scene_list.html"

class SceneUpdateView(SuperUserCheck, UpdateView):
  model = Scene
  form_class = SceneUpdateForm
  template_name = "scene/scene_update.html"
  success_url = reverse_lazy('index')

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    context['google_maps_api_key'] = settings.GOOGLE_MAPS_API_KEY
    context['mapbox_api_key'] = settings.MAPBOX_API_KEY
    context['glb_max_upload_bytes'] = glb_staging.MAX_GLB_BYTES
    context['glb_max_layers'] = settings.GLB_MAX_LAYERS
    context['glb_max_anchor_km'] = glb_state.MAX_ANCHOR_DISTANCE_KM
    # The form carries the state it was rendered with; a re-render of a posted form keeps the posted one
    posted_token = self.request.POST.get('glb_state_token') if self.request.method == 'POST' else None
    context.setdefault(
      'glb_state_token',
      posted_token or glb_state.scene_state_token(Scene.objects.get(pk=self.object.pk)))
    return context

  def get_queryset(self):
    # POST locks the scene row before the form binds, so the save works on the current row
    queryset = super().get_queryset()
    if self.request.method == 'POST':
      queryset = queryset.select_for_update()
    return queryset

  def post(self, request, *args, **kwargs):
    with transaction.atomic():
      return super().post(request, *args, **kwargs)

  @staticmethod
  def _parse_glb_changes(raw):
    try:
      changes = json.loads(raw or '[]')
    except json.JSONDecodeError:
      raise glb_staging.GlbAlignmentError(400, 'Invalid GLB changes')
    if not isinstance(changes, list) or not all(isinstance(change, dict) for change in changes):
      raise glb_staging.GlbAlignmentError(400, 'Invalid GLB changes')
    return changes

  @staticmethod
  def _save_glb_change(scene, change, stored_names):
    """Stage one layer change on scene: store or replace a staged GLB, or move and toggle a stored layer."""
    if 'enabled' in change:
      _require_bool_enabled(change['enabled'])
    layer = glb_state.get_layer(scene, change['layer_id']) if change.get('layer_id') else None
    if change.get('token'):
      if scene.map_type != 'geospatial_map':
        raise glb_staging.GlbAlignmentError(400, 'Scene map type must be geospatial_map')
      glb_state.commit_layer(
        scene, change['token'], change.get('anchor'), layer=layer,
        enable=change.get('enabled', False), save=False, stored_names=stored_names)
      return
    if layer is None:
      raise glb_staging.GlbAlignmentError(400, 'GLB change needs a token or a layer_id')
    if change.get('anchor'):
      glb_state.move_layer(scene, layer, change['anchor'], save=False)
    if 'enabled' in change and change['enabled'] != layer.enabled:
      glb_state.set_layer_enabled(scene, layer, change['enabled'], save=False)

  def _save_glb_changes(self, form, stored_names):
    """Stage the GLB layer changes on form.instance; the caller saves it.

    Raises GlbAlignmentError on failure.
    """
    for change in self._parse_glb_changes(self.request.POST.get('glb_changes')):
      self._save_glb_change(form.instance, change, stored_names)

  def _save_form_with_glb(self, form):
    """Save the scene form and its GLB changes with one save; reject an out-of-date form first.

    The caller holds the transaction and the scene row lock.
    """
    stored = Scene.objects.select_for_update().get(pk=form.instance.pk)
    glb_state.reject_stale_form(stored, self.request.POST.get('glb_state_token'))
    with glb_state.discard_files_on_failure(form.instance) as stored_names:
      # The GLB changes are persisted in the same transaction as the form, like the Accept and Save position buttons
      self._save_glb_changes(form, stored_names)
      self.object = form.save()

  def _render_current_scene(self, notice):
    """Re-render the edit page with the stored values, so a retry does not repost the stale ones."""
    self.object = Scene.objects.get(pk=self.object.pk)
    form = self.get_form_class()(instance=self.object)
    context = self.get_context_data(
      form=form, stale_form_notice=notice,
      glb_state_token=glb_state.scene_state_token(self.object))
    return self.render_to_response(context, status=409)

  def form_valid(self, form):
    # Check if a generated map filename was provided
    generated_filename = self.request.POST.get('generated_map_filename')
    if generated_filename:
      # Set the map field to the generated file
      form.instance.map = generated_filename
    try:
      with transaction.atomic():
        self._save_form_with_glb(form)
    except glb_staging.GlbAlignmentError as e:
      if e.status == 409:
        return self._render_current_scene(e.message)
      form.add_error(None, e.message)
      return self.form_invalid(form)
    return HttpResponseRedirect(self.get_success_url())

class SceneImportView(SuperUserCheck, CreateView):
  model = SceneImport
  form_class = SceneImportForm
  template_name = "scene/scene_import.html"
  success_url = reverse_lazy('index')

#Singleton Sensor CRUD
class SingletonSensorCreateView(SuperUserCheck, CreateView):
  model = SingletonSensor
  form_class = SingletonCreateForm
  template_name = "singleton_sensor/singleton_sensor_create.html"
  success_url = reverse_lazy('singleton_sensor_list')

  def get_initial(self):
    initial = super().get_initial()
    scene_id = self.request.GET.get('scene')
    if scene_id:
      try:
        scene = Scene.objects.get(id=scene_id)
        initial['scene'] = scene
      except Scene.DoesNotExist:
        pass
    return initial

  def form_valid(self, form):
    form.instance.type = 'generic'
    return super(SingletonSensorCreateView, self).form_valid(form)

  def get_success_url(self):
    if self.object.scene is not None:
      scene_id = self.object.scene.id
      return '/' + str(scene_id)
    return reverse_lazy('singleton_sensor_list')

class SingletonSensorDeleteView(SuperUserCheck, DeleteView):
  model = SingletonSensor
  template_name = "singleton_sensor/singleton_sensor_delete.html"
  def get_success_url(self):
    if self.object.scene is not None:
      scene_id = self.object.scene.id
      return '/' + str(scene_id)
    return reverse_lazy('singleton_sensor_list')

class SingletonSensorDetailView(SuperUserCheck, DetailView):
  model = SingletonSensor
  template_name = "singleton_sensor/singleton_sensor_detail.html"

class SingletonSensorListView(LoginRequiredMixin, ListView):
  model = SingletonSensor
  template_name = "singleton_sensor/singleton_sensor_list.html"

class SingletonSensorUpdateView(SuperUserCheck, UpdateView):
  model = SingletonSensor
  fields = ['sensor_id', 'name', 'scene']
  template_name = "singleton_sensor/singleton_sensor_update.html"

  def get_success_url(self):
    if self.object.scene is not None:
      scene_id = self.object.scene.id
      return '/' + str(scene_id)
    return reverse_lazy('singleton_sensor_list')

# 3D Asset CRUD
class AssetCreateView(SuperUserCheck, CreateView):
  model = Asset3D
  fields = ['name', 'x_size', 'y_size', 'z_size', 'mark_color', 'model_3d', 'scale', 'tracking_radius', 'shift_type',
            'geometric_center', 'mass', 'center_of_mass', 'is_static', 'ttl',
            'linear_damping', 'angular_damping', 'coefficient_of_restitution', 'friction_coefficients']
  template_name = "asset/asset_create.html"
  success_url = reverse_lazy('asset_list')

  def form_valid(self, form):
    form.instance.type = 'generic'
    return super(AssetCreateView, self).form_valid(form)

class AssetDeleteView(SuperUserCheck, DeleteView):
  model = Asset3D
  template_name = "asset/asset_delete.html"
  success_url = reverse_lazy('asset_list')

class AssetListView(LoginRequiredMixin, ListView):
  model = Asset3D
  template_name = "asset/asset_list.html"

class AssetUpdateView(SuperUserCheck, UpdateView):
  model = Asset3D
  fields = ['name', 'model_3d', 'scale', 'mark_color',
    'x_size', 'y_size', 'z_size',  \
    'x_buffer_size', 'y_buffer_size', 'z_buffer_size',  \
    'rotation_x', 'rotation_y', 'rotation_z', \
    'translation_x', 'translation_y', 'translation_z', \
    'tracking_radius', 'shift_type', 'project_to_map', 'rotation_from_velocity', \
    'geometric_center', 'mass', 'center_of_mass', 'is_static', 'ttl', \
    'linear_damping', 'angular_damping', 'coefficient_of_restitution', 'friction_coefficients']
  template_name = "asset/asset_update.html"
  success_url = reverse_lazy('asset_list')


PIPELINE_SYNC_SESSION_KEY = 'pipeline_sync_filter'


class PipelineListView(SuperUserCheck, ListView):
  model = Pipeline
  template_name = "pipeline/pipeline_list.html"

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    last_filter = self.request.session.get(PIPELINE_SYNC_SESSION_KEY) or {}
    context['sync_form'] = PipelineSyncForm(
      initial={key: last_filter[key] for key in ('tags', 'tag_match') if key in last_filter},
      disabled=not settings.ENABLE_MLOPS_FLOW)
    return context


class PipelineCreateView(MlopsFlowSuperUserCheck, CreateView):
  model = Pipeline
  form_class = PipelineForm
  template_name = "pipeline/pipeline_form.html"
  success_url = reverse_lazy('pipeline_list')


class PipelineUpdateView(MlopsFlowSuperUserCheck, UpdateView):
  model = Pipeline
  form_class = PipelineForm
  template_name = "pipeline/pipeline_form.html"
  success_url = reverse_lazy('pipeline_list')

  def form_valid(self, form):
    response = super().form_valid(form)
    if 'pipeline' in form.changed_data:
      reconcile_pipeline_cameras(self.object, on_warnings=partial(_add_warnings, self.request))
    return response


@method_decorator(transaction.atomic, name='post')
class PipelineDeleteView(MlopsFlowSuperUserCheck, DeleteView):
  model = Pipeline
  template_name = "pipeline/pipeline_delete.html"
  success_url = reverse_lazy('pipeline_list')

  def get_queryset(self):
    queryset = super().get_queryset()
    return queryset.select_for_update() if self.request.method == 'POST' else queryset

  def form_valid(self, form):
    camera_ids = list(self.object.cameras.values_list('pk', flat=True))
    response = super().form_valid(form)
    for camera_id in camera_ids:
      reconcile_camera_pipeline(camera_id, on_warnings=partial(_add_warnings, self.request))
    return response


class PipelineSyncView(MlopsFlowSuperUserCheck, View):
  http_method_names = ['post']

  def post(self, request):
    form = PipelineSyncForm(request.POST)
    if not form.is_valid():
      for errors in form.errors.values():
        for error in errors:
          messages.error(request, f"Sync with ViPPET: {error}")
      return redirect('pipeline_list')
    request.session[PIPELINE_SYNC_SESSION_KEY] = {
      'tags': form.cleaned_data['tags'],
      'tag_match': form.cleaned_data['tag_match'] or PipelineSyncForm.MATCH_ANY,
    }
    tag_filter = form.cleaned_data['tag_filter']
    try:
      result = sync_vippet_pipelines(tag_filter, on_warnings=partial(_add_warnings, request))
    except PipelineSyncError as e:
      messages.error(request, str(e))
      return redirect('pipeline_list')
    messages.success(request, _sync_summary(result, tag_filter))
    if result.skipped:
      messages.warning(request, "Skipped: " + "; ".join(result.skipped))
    return redirect('pipeline_list')


def _sync_summary(result, tag_filter):
  counts = (f"{len(result.created)} created, {len(result.updated)} updated, "
            f"{result.unchanged} unchanged.")
  if not tag_filter.labels:
    return f"Synced with ViPPET: {counts}"
  return (f"Synced with ViPPET ({tag_filter.describe()}): {result.pipelines_matched} of "
          f"{result.pipelines_total} pipelines matched; {counts}")


def _add_warnings(request, warnings):
  for warning in warnings:
    messages.warning(request, warning)


def _cameras_for(request):
  """Cameras to load for ``request``.

  An MLOps-enabled POST holds the camera row until the transaction ends, so concurrent saves
  apply in turn from the latest state before reconciling its DLSPS pipeline.
  """
  if settings.ENABLE_MLOPS_FLOW and request.method == 'POST':
    return Cam.objects.select_for_update()
  return Cam.objects.all()


def _reconcile_camera_pipeline(request, cam):
  reconcile_camera_pipeline(cam.pk, on_warnings=partial(_add_warnings, request))


# Scene Child CRUD
class ChildCreateView(SuperUserCheck, CreateView):
  model = ChildScene
  form_class = ChildSceneForm
  template_name = "child/child_create.html"

  def get_initial(self):
    initial = super().get_initial()
    initial['parent'] = self.parent()
    return initial

  def form_valid(self, form):
    return super(ChildCreateView, self).form_valid(form)

  def get_success_url(self):
    if self.object.parent is not None:
      scene_id = self.object.parent.id
      return '/' + str(scene_id)
    return reverse_lazy('index')

  def parent(self):
    parent_id = self.request.GET.get('scene')
    obj = get_object_or_404(Scene, pk=parent_id)

    return obj

class ChildDeleteView(SuperUserCheck, DeleteView):
  model = ChildScene
  template_name = "child/child_delete.html"
  success_url = reverse_lazy('index')

class ChildUpdateView(SuperUserCheck, UpdateView):
  model = ChildScene
  form_class = ChildSceneForm
  template_name = "child/child_update.html"

  def get_success_url(self):
    if self.object.parent is not None:
      scene_id = self.object.parent.id
      return '/' + str(scene_id)
    return reverse_lazy('index')

class ModelListView(LoginRequiredMixin, TemplateView):
  template_name = "model/model_list.html"

  def get_context_data(self, **kwargs):
    context = super().get_context_data(**kwargs)
    dir_structure = {}
    '''
    root : Prints out directories only from what you specified.
    dirs : Prints out sub-directories from root.
    files : Prints out all files from root and directories.
    '''
    for dirpath, dirnames, filenames in os.walk(settings.MODEL_ROOT):
      # Sort the directories and files alphabetically
      dirnames.sort(key=lambda s: s.lower())
      filenames.sort(key=lambda s: s.lower())

      # Relative path value
      folder = os.path.relpath(dirpath, settings.MODEL_ROOT)

      # Reset to the root directory structure
      current_level = dir_structure

      if folder != '.': # if not root folder
        for part in folder.split(os.sep):
          # Enter deeper level if the current directory exists in the dictionary
          # Otherwise, create a new entry for the directory
          current_level = current_level.setdefault(part, {})

      # Add sub-directories to the current level
      for dirname in dirnames:
        current_level[dirname] = {}

      # Add files to the current level
      for filename in filenames:
        current_level[filename] = None

    context['directory_structure'] = dir_structure

    return context

def get_login_delay(request):
  log.info(request.META.get('REMOTE_ADDR'))
  user = FailedLogin.objects.filter(ip=request.META.get('REMOTE_ADDR')).first()
  if user:
    return user.delay
  else:
    return 0

def sign_in(request):
  form = AuthenticationForm()
  maxLength = form['username'].field.max_length
  if request.method == 'POST':
    delay = get_login_delay(request)
    if delay:
      time.sleep(delay)

    if len(request.POST['username']) <= maxLength:
      form = AuthenticationForm(data=request.POST, request=request)
      value_next = request.GET.get('next')
    else:
      form.cleaned_data = {}
      form.add_error(None, 'Username should not be more than {} characters'.format(maxLength))

    if form.is_valid():
      user = form.get_user()
      if user is not None:
        Token.objects.get_or_create(user=user)
        login(request, user)

        allowed = set(settings.ALLOWED_HOSTS)
        if value_next:
          if url_has_allowed_host_and_scheme(url=value_next, allowed_hosts=allowed):
            return redirect(value_next)
          else:
            return redirect('index')

        if Scene.objects.count() == 1:
          return redirect('sceneDetail', Scene.objects.first().id)

        return redirect('index')

  return render(request, 'sscape/sign_in.html', {'form': form})

def sign_out(request):
  logout(request)
  return HttpResponseRedirect("/")

def account_locked(request):
  return render(request, 'sscape/account_locked.html')

@superuser_required
@_mlops_atomic
def cameraCalibrate(request, sensor_id):
  cam_inst = get_object_or_404(_cameras_for(request), pk=sensor_id)

  if request.method == 'POST':
    form = CamCalibrateForm(request.POST, request.FILES, instance=cam_inst)
    if form.is_valid():
      log.info('Form received {}'.format(form.cleaned_data))

      if settings.KUBERNETES_SERVICE_HOST:
        if cam_inst.use_camera_pipeline and not cam_inst.camera_pipeline:
          form.add_error(None, f"ERROR! Camera Pipeline field cannot be empty if 'Use Camera Pipeline' is enabled.")

          generated_pipeline_url = reverse('generate_camera_pipeline', kwargs={'sensor_id': cam_inst.pk})
          return render(request, 'cam/cam_calibrate.html', {
            'form': form,
            'caminst': cam_inst,
            'generated_pipeline_url': generated_pipeline_url
          })

        # validate the camera settings by generating the pipeline
        try:
          generated_pipeline = generate_pipeline_string_from_dict(form.cleaned_data)
          log.info(f"Camera settings validated. Successfully generated pipeline: {generated_pipeline[:100]}...")
        except (PipelineGenerationValueError, PipelineGenerationNotImplementedError) as e:
          log.error(f"Invalid camera settings for camera {cam_inst.name}: {e}")
          form.add_error(None, f"ERROR! Invalid camera settings: {str(e)}.")

          generated_pipeline_url = reverse('generate_camera_pipeline', kwargs={'sensor_id': cam_inst.pk})
          return render(request, 'cam/cam_calibrate.html', {
            'form': form,
            'caminst': cam_inst,
            'generated_pipeline_url': generated_pipeline_url
          })
        # otherwise show generic error message and not reveal any internal details
        except Exception as e:
          log.error(f"Invalid camera settings for camera {cam_inst.name}: {e}")
          form.add_error(None, f"ERROR! Invalid camera settings: internal error.")

          generated_pipeline_url = reverse('generate_camera_pipeline', kwargs={'sensor_id': cam_inst.pk})
          return render(request, 'cam/cam_calibrate.html', {
            'form': form,
            'caminst': cam_inst,
            'generated_pipeline_url': generated_pipeline_url
          })

      instance = form.save()
      _reconcile_camera_pipeline(request, instance)
      return redirect(sceneDetail, scene_id=instance.scene_id)
    else:
      log.warning('Form not valid!')
  else:
    form = CamCalibrateForm(instance=cam_inst)

  # Generate the URL for the endpoint
  generated_pipeline_url = reverse('generate_camera_pipeline', kwargs={'sensor_id': cam_inst.pk})

  return render(request, 'cam/cam_calibrate.html', {
    'form': form,
    'caminst': cam_inst,
    'generated_pipeline_url': generated_pipeline_url
  })

@superuser_required
def genericCalibrate(request, sensor_id):
  obj_inst = get_object_or_404(SingletonSensor, pk=sensor_id)
  scene = SceneModel(obj_inst.scene.name, obj_inst.scene.map.path if
                     obj_inst.scene.map else None, obj_inst.scene.scale)

  if request.method == 'POST' and 'save_sensor_details' not in request.POST:
    form = SingletonForm(request.POST, request.FILES)
    detail_form  = SingletonDetailsForm(instance=obj_inst)

    if form.is_valid():
      log.info('Form received {}'.format(form.cleaned_data))

      pts = form.cleaned_data['rois']
      x = form.cleaned_data['sensor_x']
      y = form.cleaned_data['sensor_y']
      radius = form.cleaned_data['sensor_r']

      obj_inst.area = form.cleaned_data['area']
      obj_inst.scene = form.cleaned_data['scene']
      obj_inst.sensor_id = form.cleaned_data['sensor_id']
      obj_inst.name = form.cleaned_data['name']
      obj_inst.singleton_type = form.cleaned_data['singleton_type']
      if len(request.FILES) != 0:
        log.info("Detected a file")
        obj_inst.icon = request.FILES['icon']

      if (x != '') and (y != ''):
        # sensor_x/sensor_y are meters in form fields
        obj_inst.map_x, obj_inst.map_y = float(x), float(y)

      if (radius != ''):
        obj_inst.radius = float(radius) / obj_inst.scene.scale

      if (pts != ''):
        jdata = json.loads(form.cleaned_data['rois'])
        if isinstance(jdata, list) and len(jdata) > 0:
          roi_pts = jdata[0]['points']
          obj_inst.points.all().delete()
          for point in roi_pts:
            SingletonAreaPoint(singleton=obj_inst, x=float(point[0]), y=float(point[1])).save()


      if 'sectors' in form.cleaned_data and form.cleaned_data['sectors'] != '':
        jdata = json.loads(form.cleaned_data['sectors'])
        range_max = jdata.pop()['range_max']
        SingletonScalarThreshold.objects.update_or_create(singleton=obj_inst, defaults={
          'sectors': jdata, 'range_max': range_max
        })

      try:
        obj_inst.save()
      except IntegrityError as e:
        form = add_form_error(e, form)
        return render(request, 'singleton_sensor/singleton_sensor_calibrate.html', {'form': form, 'objinst': obj_inst, 'detail_form': detail_form})

      # notify that DB has been updated
      obj_inst.notifydbupdate()
      detail_form  = SingletonDetailsForm(instance=obj_inst)

      #return render(request, 'singleton_sensor/singleton_sensor_calibrate.html', {'form': form, 'objinst': obj_inst, 'detail_form':detail_form})
      return redirect(sceneDetail, scene_id=obj_inst.scene_id)
    else:
      log.warning('Form not valid!')

  else:
    if request.method == 'POST' and 'save_sensor_details' in request.POST:
      obj_inst = get_object_or_404(SingletonSensor, pk=sensor_id)

      if len(request.FILES) != 0:
        obj_inst.icon = request.FILES['icon']

      detail_form = SingletonDetailsForm(request.POST, instance=obj_inst)
      detail_form.save()

    if len(obj_inst.points.all()) > 0:
      rdict = {'title': obj_inst.name, 'points':[] }
      for point in obj_inst.points.all():
        rdict['points'].append([point.x, point.y])
      rois_val = json.dumps([rdict])
    else:
      rois_val = json.dumps([])

    sensor_x = None
    sensor_y = None
    radius = None

    if obj_inst.map_x is not None:
      sensor_x = obj_inst.map_x
    if obj_inst.map_y is not None:
      sensor_y = obj_inst.map_y
    if obj_inst.radius:
      radius = obj_inst.radius * obj_inst.scene.scale

    color_ranges = []
    sectors, range_max = obj_inst.get_sectors()
    color_ranges = sectors + [{"range_max": range_max}]

    initial={'area':obj_inst.area,
        'sensor_x': sensor_x,
        'sensor_y': sensor_y,
        'sensor_r': radius,
        'rois': rois_val,
        'sensor_id': obj_inst.sensor_id,
        'name': obj_inst.name,
        'scene': obj_inst.scene,
        'icon': obj_inst.icon,
        'singleton_type': obj_inst.singleton_type,
        'sectors': color_ranges,
      }
    form = SingletonForm(initial=initial)
    detail_form = SingletonDetailsForm(instance=obj_inst)

  return render(request, 'singleton_sensor/singleton_sensor_calibrate.html', {'form': form, 'objinst': obj_inst, 'detail_form':detail_form})

def getAllChildrenMetaData(scene_id):
  children = ChildScene.objects.filter(parent=scene_id)
  child_rois = []
  child_trips = []
  child_sensors = []
  for c in children:
    if c.child_type == "local":
      child_scene = get_object_or_404(Scene, pk=c.child.id)
      current_child_name = c.child.name

      for region in json.loads(child_scene.roiJSON()):
        region['from_child_scene'] = current_child_name
        child_rois.append(applyChildTransform(region, c.cameraPose))

      for tripwire in json.loads(child_scene.tripwireJSON()):
        tripwire['from_child_scene'] = current_child_name
        child_trips.append(applyChildTransform(tripwire, c.cameraPose))

      child_scene_sensors = list(filter(lambda x: x.type=='generic', child_scene.sensor_set.all()))
      current_child_sensors = [json.loads(s.areaJSON())|{'title': s.name} for s in child_scene_sensors]

      for cs in current_child_sensors:
        cs['from_child_scene'] = current_child_name
        if cs['area'] in [CIRCLE, POLY]:
          child_sensors.append(applyChildTransform(cs, c.cameraPose))
        else:
          child_sensors.append(cs)

    elif c.child_type == "remote":
      current_child_name = c.child_name
      for region in (c.cached_rois or []):
        region = dict(region)
        region['from_child_scene'] = current_child_name
        child_rois.append(applyChildTransform(region, c.cameraPose))
      for tripwire in (c.cached_tripwires or []):
        tripwire = dict(tripwire)
        tripwire['from_child_scene'] = current_child_name
        child_trips.append(applyChildTransform(tripwire, c.cameraPose))
      for sensor in (c.cached_sensors or []):
        sensor = dict(sensor)
        sensor['from_child_scene'] = current_child_name
        if sensor.get('area') in [CIRCLE, POLY]:
          child_sensors.append(applyChildTransform(sensor, c.cameraPose))
        else:
          child_sensors.append(sensor)

  return json.dumps(child_rois), json.dumps(child_trips), json.dumps(child_sensors)

class SaveGeospatialSnapshot(APIView):
  """Save geospatial snapshot as PNG and return filename for map field."""
  # Called from an authenticated browser session, not an external API client
  authentication_classes = [SessionAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def post(self, request):
    try:
      import base64
      from django.utils import timezone

      # Get the image data from the request
      image_data = request.data.get('image_data')
      if not image_data:
        return JsonResponse({'error': 'No image data provided'}, status=400)

      # Remove data URL prefix if present
      if image_data.startswith('data:image/png;base64,'):
        image_data = image_data.replace('data:image/png;base64,', '')

      # Decode base64 image data
      try:
        image_binary = base64.b64decode(image_data)
      except Exception as decode_error:
        return JsonResponse({'error': 'Failed to decode image data'}, status=400)

      # Generate unique filename
      timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
      filename = f'geospatial_map_{timestamp}.png'

      # Save to media directory
      file_path = os.path.join(settings.MEDIA_ROOT, filename)
      os.makedirs(settings.MEDIA_ROOT, exist_ok=True)

      with open(file_path, 'wb') as f:
        f.write(image_binary)

      # Return the filename for the map field
      return JsonResponse({
        'success': True,
        'filename': filename,
        'media_url': settings.MEDIA_URL + filename
      })

    except Exception as e:
      log.error("Error saving geospatial snapshot")
      return JsonResponse({'error': 'An internal error has occurred'}, status=500)


def _invalid_bounds(bounds):
  """True if bounds is present but not a dict of 4 numeric minX/minY/maxX/maxY keys."""
  if bounds is None:
    return False
  return (
    not isinstance(bounds, dict)
    or not all(k in bounds for k in ('minX', 'minY', 'maxX', 'maxY'))
    or not all(_is_number(bounds[k]) for k in ('minX', 'minY', 'maxX', 'maxY'))
  )


def _bearing_pivot(scene):
  """Scene-local (x, y) pivot for the bearing rotation, in the same frame as ROI points.

  Prefers the scene's saved map center; falls back to the frame_corners_lla bbox midpoint.
  """
  if scene.map_center_lat is not None and scene.map_center_lng is not None:
    center_lat, center_lng = scene.map_center_lat, scene.map_center_lng
  else:
    frame_corners = scene.frameCornersLLA()
    south, west, north, east = osm_roi.bbox_from_map_corners(frame_corners)
    center_lat, center_lng = (south + north) / 2.0, (west + east) / 2.0
  return osm_roi.lla_to_local_xy(scene.trs_matrix, center_lat, center_lng)


class _PreviewRequestError(ValueError):
  """Raised for an unusable preview request; the message is user-facing and sent with a 400."""


def _json_object(request):
  """The request body as a dict; anything else (bad JSON, a list, a scalar) is a 400."""
  try:
    data = request.data
  except ParseError as e:
    raise _PreviewRequestError('Request body must be valid JSON') from e
  if not isinstance(data, dict):
    raise _PreviewRequestError('Request body must be a JSON object')
  return data


def _parse_bounds(data):
  """Optional selection bounds from a preview body; None when absent."""
  bounds = data.get('bounds')
  if _invalid_bounds(bounds):
    raise _PreviewRequestError('bounds must have numeric minX, minY, maxX, maxY')
  return bounds


class _OsmPreviewBase(APIView):
  """Shared flow of the OSM previews: body and scene checks, bearing payload, error mapping.

  Derives the query bounding box from the scene's frame_corners_lla (invariant frame). The response also
  carries the scene's map_bearing and its pivot so the frontend can rotate the canvas preview
  to match the current map orientation. Nothing is persisted.

  Subclasses name the response key and nouns, validate the body in parse_params, and compute
  the previews in build_result.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  result_key = None  # response key holding the previews
  plural = None  # noun used in error messages, e.g. "ROIs"
  singular = None  # noun used in error messages, e.g. "ROI"

  def parse_params(self, data):
    """Validate the JSON body; return whatever build_result needs or raise _PreviewRequestError."""
    raise NotImplementedError

  def build_result(self, scene, params):
    """Return the list of previews for the scene."""
    raise NotImplementedError

  def _preview(self, request, scene_uid):
    params = self.parse_params(_json_object(request))

    # Get the scene; 404 if not found or invalid UUID
    try:
      scene = Scene.objects.get(pk=scene_uid)
    except (Scene.DoesNotExist, ValueError):
      return JsonResponse({'error': 'Scene not found or invalid UUID'}, status=404)

    if not scene.frameCornersLLA():
      raise _PreviewRequestError(
        'Scene map corners not set. '
        'Click "Generate Geospatial Bounds & Snapshot" in scene editor first.')

    previews = self.build_result(scene, params)
    center_x, center_y = _bearing_pivot(scene)
    return JsonResponse({
      self.result_key: previews,
      'bearing': scene.map_bearing or 0.0,  # degrees, for canvas rotation correction
      'center': [center_x, center_y],  # scene-local meters pivot for the bearing rotation
    })

  def post(self, request, scene_uid):
    try:
      return self._preview(request, scene_uid)
    except _PreviewRequestError as e:
      return JsonResponse({'error': str(e)}, status=400)
    except osm_roi.OsmRoiNotReadyError as e:
      log.error(f"OSM {self.singular} preview not ready: {e}")
      return JsonResponse({'error': osm_roi.TRS_MATRIX_NOT_READY_MSG}, status=400)
    except osm_roi.OsmRoiError as e:
      log.error(f"OSM {self.singular} preview validation error: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse(
        {'error': f'Unable to preview {self.plural} from OSM with the provided scene data'}, status=400)
    except osm_query.FeatureLimitError as e:
      log.warning(f"OSM feature limit exceeded while previewing {self.plural}: {e}")
      return JsonResponse({
        'error': 'Too many roads and footways in this area. Select a smaller area and try again.'
      }, status=400)
    except osm_query.OsmQueryError as e:
      log.error(f"OSM query error while previewing {self.plural}: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse({'error': f'Unable to fetch OSM data for {self.singular} preview'}, status=400)
    except Exception as e:
      log.error(f"Error previewing OSM {self.plural}: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse({'error': 'An internal error has occurred'}, status=500)


class OsmRoiPreviews(_OsmPreviewBase):
  """Preview OSM-derived polygon ROIs before creation.

  Derives the query bounding box from the scene's frame_corners_lla (invariant frame).
  Fetches line geometries from OSM (cached on the scene after first fetch),
  converts to scene-local coordinates, buffers to polygons, and returns a
  preview list with temporary UUIDs without persisting to DB.

  Includes the scene's map_bearing so the frontend can rotate the canvas
  preview to match the current map orientation.

  Optional "bounds" ({minX, minY, maxX, maxY} in scene-local meters) scopes the
  preview to a sub-region, keeping any polygon that at least partially overlaps
  it (full, unclipped shape) - equivalent to dragging a selection box in the
  Regions tab UI.
  """
  result_key = 'rois'
  plural = 'ROIs'
  singular = 'ROI'

  def parse_params(self, data):
    return _parse_bounds(data)

  def build_result(self, scene, bounds):
    previews = osm_roi.build_roi_previews(scene)
    if bounds is not None:
      previews = osm_roi.filter_by_bounds(previews, bounds)
    return previews


class OsmTripwirePreviews(_OsmPreviewBase):
  """Preview OSM-derived tripwires along the boundaries between region categories.

  Body: either {"types": [category, ...]} or {"pairs": [[first, second], ...]}, not both.
  A category is a preset key (see OsmTripwireCategories) or a raw OSM way type such as
  "footway". "types" needs at least two distinct categories and yields every pair in request
  order; "pairs" lists directed pairs explicitly, so any ordering is possible. For each
  (first, second) pair, tripwires lie on the edge where the first touches the second, and
  crossing from the first into the second reports +1 in the controller.

  Optional "bounds" ({minX, minY, maxX, maxY} in scene-local meters) keeps any
  tripwire that at least partially overlaps the selection, as in OsmRoiPreviews.

  Nothing is persisted; accept previews through OsmTripwires or the scene's Trips form.
  """
  result_key = 'tripwires'
  plural = 'tripwires'
  singular = 'tripwire'

  def parse_params(self, data):
    types, pairs = data.get('types'), data.get('pairs')
    if types is not None and pairs is not None:
      raise _PreviewRequestError('Provide either types or pairs, not both')
    if pairs is not None:
      parsed = osm_tripwire.normalize_tripwire_pairs(pairs)
      if parsed is None:
        raise _PreviewRequestError(
          f'pairs must list 1 to {osm_tripwire.MAX_TRIPWIRE_PAIRS} [first, second] pairs of '
          'different, non-overlapping supported categories or OSM way types')
    else:
      categories = osm_tripwire.normalize_tripwire_categories(types)
      if categories is None:
        raise _PreviewRequestError(
          'types must list at least 2 distinct, non-overlapping supported categories '
          'or OSM way types')
      parsed = osm_tripwire.pairs_from_categories(categories)
    return parsed, _parse_bounds(data)

  def build_result(self, scene, params):
    pairs, bounds = params
    previews = osm_roi.build_roi_previews(scene)
    try:
      return osm_tripwire.build_pair_tripwires(previews, pairs, bounds)
    except osm_tripwire.TripwireLimitError as e:
      log.warning(f"OSM tripwire limit exceeded while previewing tripwires: {e}")
      raise _PreviewRequestError(
        'Too many tripwires in this area. Select a smaller area or fewer categories '
        'and try again.') from e


class OsmTripwireCategories(APIView):
  """List the tripwire categories and request limits that OsmTripwirePreviews accepts."""
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  def get(self, request):
    return JsonResponse(osm_tripwire.describe_categories())


class _ItemValidationError(ValueError):
  """Raised for any invalid roi/tripwire entry in an accept POST body; message is user-facing."""


def _create_roi(scene, query_uuid, name, roi_type, points):
  region = Region.objects.create(
    uuid=query_uuid, scene=scene, name=name, volumetric=False, buffer_size=0, roi_type=roi_type)
  _write_points(RegionPoint, 'region', region, points)
  return region


def _create_tripwire(scene, query_uuid, name, tripwire_type, points):
  tripwire = Tripwire.objects.create(
    uuid=query_uuid, scene=scene, name=name, tripwire_type=tripwire_type)
  _write_points(TripwirePoint, 'tripwire', tripwire, points)
  return tripwire


# How one kind of item is validated and created when accepting OSM previews.
_OsmItemSpec = namedtuple('_OsmItemSpec', [
  'key', 'noun', 'plural_label', 'model', 'min_points', 'name_max', 'type_max',
  'default_prefix', 'create'])

_ROI_SPEC = _OsmItemSpec(
  'rois', 'roi', 'Regions', Region, MIN_REGION_POINTS, REGION_NAME_MAX_LENGTH,
  REGION_TYPE_MAX_LENGTH, 'roi', _create_roi)
_TRIPWIRE_SPEC = _OsmItemSpec(
  'tripwires', 'tripwire', 'Tripwires', Tripwire, MIN_TRIPWIRE_POINTS, TRIPWIRE_NAME_MAX_LENGTH,
  TRIPWIRE_TYPE_MAX_LENGTH, 'tripwire', _create_tripwire)


def _validate_item(item, seen_uuids, spec):
  """Validate and normalize one roi/tripwire dict in the preview shape.

  Returns (uuid, name, type, points) on success. Raises _ItemValidationError
  (with a user-facing message) on the first problem found.
  """
  if not isinstance(item, dict):
    raise _ItemValidationError(f'Each {spec.noun} must be an object')

  points = item.get('points')
  if not _valid_points(points, spec.min_points):
    raise _ItemValidationError(
      f'Each {spec.noun} needs a "points" list of at least {spec.min_points} [x, y] number pairs')

  item_uuid = item.get('uuid')
  has_uuid = isinstance(item_uuid, str) and validate_uuid(item_uuid)
  query_uuid = str(uuid.UUID(item_uuid)) if has_uuid else str(uuid.uuid4())
  if query_uuid in seen_uuids:
    raise _ItemValidationError(f'Duplicate {spec.noun} uuid in request: {query_uuid}')

  name = str(item.get('name')) if item.get('name') else f"{spec.default_prefix}_{query_uuid}"
  item_type = str(item.get('type') or '')
  _check_name_and_type(spec.noun, name, item_type, spec.name_max, spec.type_max)

  return query_uuid, name, item_type, points


def _validate_items(items, spec):
  """Validate every item up front, so a bad entry can't leave a partially-accepted batch behind.

  Returns (to_create, seen_uuids). Raises ValueError on the first invalid item.
  """
  to_create = []
  seen_uuids = set()
  for item in items:
    query_uuid, name, item_type, points = _validate_item(item, seen_uuids, spec)
    seen_uuids.add(query_uuid)
    to_create.append((query_uuid, name, item_type, points))
  return to_create, seen_uuids


def _create_items(scene, to_create, spec):
  """Create all validated items in one transaction and schedule the scene update notification."""
  created = []
  with transaction.atomic():
    for query_uuid, name, item_type, points in to_create:
      item = spec.create(scene, query_uuid, name, item_type, points)
      created.append({'uuid': str(item.uuid), 'name': item.name})

  transaction.on_commit(lambda: sendUpdateCommand(scene_id=scene.id))
  return created


class _OsmAcceptBase(APIView):
  """Persist chosen OSM previews as new items without touching the scene's other items.

  Unlike the form-based saveROI endpoint, which replaces the scene's entire region and
  tripwire sets with whatever it's given, this only creates the posted items. Lets API
  callers accept previews without first re-submitting everything else in the scene. Takes
  the preview shape ("uuid", "name", "type", "points"); an existing uuid is a 409.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  spec = None

  def post(self, request, scene_uid):
    spec = self.spec
    try:
      items = _json_object(request).get(spec.key)
    except _PreviewRequestError as e:
      return JsonResponse({'error': str(e)}, status=400)
    if not isinstance(items, list) or not items:
      return JsonResponse({'error': f'{spec.key} must be a non-empty list'}, status=400)

    try:
      scene = Scene.objects.get(pk=scene_uid)
    except (Scene.DoesNotExist, ValueError):
      return JsonResponse({'error': 'Scene not found or invalid UUID'}, status=404)

    try:
      to_create, seen_uuids = _validate_items(items, spec)
    except ValueError as e:
      log.warning(f"Rejected invalid OSM {spec.noun} payload: {e}")
      return JsonResponse({'error': f'Invalid {spec.noun} in request'}, status=400)

    # Additive only: never overwrite an existing item through a reused uuid.
    existing = spec.model.objects.filter(uuid__in=seen_uuids).values_list('uuid', flat=True)
    if existing:
      return JsonResponse(
        {'error': f'{spec.plural_label} with these uuids already exist',
         'existing': sorted(str(u) for u in existing)}, status=409)

    try:
      created = _create_items(scene, to_create, spec)
    except Exception as e:
      log.error(f"Error accepting OSM {spec.key}: {e}")
      log.error(f"Traceback: {traceback.format_exc()}")
      return JsonResponse({'error': 'An internal error has occurred'}, status=500)

    return JsonResponse({'created': created})


class OsmRois(_OsmAcceptBase):
  """Persist chosen OSM ROI previews (from OsmRoiPreviews) as new Regions."""
  spec = _ROI_SPEC


class OsmTripwires(_OsmAcceptBase):
  """Persist chosen OSM tripwire previews (from OsmTripwirePreviews) as new Tripwires.

  Point order is kept through the sequence field, since it sets the +1 direction.
  """
  spec = _TRIPWIRE_SPEC


def _require_bool_enabled(value):
  """A layer's enabled flag must be a JSON boolean; a string such as "yes" is not."""
  if not isinstance(value, bool):
    raise glb_staging.GlbAlignmentError(400, 'enabled must be a boolean')


def glb_api_errors(operation):
  """Answer a GLB endpoint's GlbAlignmentError with its status, and any other failure with a logged 500."""
  def decorate(handler):
    @functools.wraps(handler)
    def wrapper(*args, **kwargs):
      try:
        return handler(*args, **kwargs)
      except glb_staging.GlbAlignmentError as e:
        return JsonResponse({'error': e.message}, status=e.status)
      except Exception as e:
        log.error(f"Error in geospatial GLB {operation}: {e}")
        log.error(f"Traceback: {traceback.format_exc()}")
        return JsonResponse({'error': 'An internal error has occurred'}, status=500)
    return wrapper
  return decorate


class GeospatialGlbPreview(APIView):
  """Stage an uploaded GLB and return a top-down preview PNG, its footprint and a default anchor.

  The anchor defaults to the scene's saved map centre with heading 0. Nothing on the scene
  is modified; the staged files are removed after the TTL or when the request fails.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  @glb_api_errors('preview')
  def post(self, request, scene_uid):
    scene = glb_state.get_geospatial_scene(scene_uid)
    if scene.map_center_lat is None or scene.map_center_lng is None:
      return JsonResponse({'error': 'Scene map centre is not set'}, status=400)
    upload = request.FILES.get('file')
    if upload is None or not upload.name.lower().endswith('.glb'):
      return JsonResponse({'error': 'A .glb file is required in the "file" field'}, status=400)

    token = glb_staging.stage_glb(upload)
    try:
      footprint, px_per_m = glb_staging.build_preview(token)
    except Exception:
      glb_staging.remove_staged_files(token)
      raise
    return JsonResponse({
      'token': token,
      'preview_url': f'{settings.MEDIA_URL}{glb_staging.STAGING_SUBDIR}/{token}.png',
      'footprint_m': footprint,
      'anchor': {'lat': scene.map_center_lat, 'lng': scene.map_center_lng, 'heading_deg': 0.0},
      'px_per_m': px_per_m,
    })


def _glb_request_body(request):
  """The JSON object of a GLB request body; GlbAlignmentError(400) otherwise."""
  try:
    data = request.data
  except ParseError:
    data = None
  if not isinstance(data, dict):
    raise glb_staging.GlbAlignmentError(400, 'Request body must be a JSON object')
  return data


def _glb_alignment_response(scene, layer):
  """Layer alignment plus the scene-edit form values and state token the page must mirror."""
  response = glb_state.write_response(layer)
  response['scene_fields'] = glb_state.scene_form_fields(scene)
  response['state_token'] = glb_state.scene_state_token(scene)
  return JsonResponse(response)


class GeospatialGlbLayers(APIView):
  """List or store the geospatial GLB layers of a scene.

  GET: returns {max_layers, layers} with the layers in draw order
  POST {token, anchor, enabled?, layer_id?}: store the staged GLB as a new layer, or replace the file of layer_id
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  @glb_api_errors('list')
  def get(self, request, scene_uid):
    scene = glb_state.get_geospatial_scene(scene_uid)
    return JsonResponse({'max_layers': settings.GLB_MAX_LAYERS, 'layers': glb_state.list_layers(scene)})

  @glb_api_errors('POST')
  def post(self, request, scene_uid):
    data = _glb_request_body(request)
    token = data.get('token')
    anchor = data.get('anchor')
    enabled = data.get('enabled', False)
    if not token or not anchor:
      return JsonResponse({'error': 'token and anchor are required'}, status=400)
    _require_bool_enabled(enabled)
    with transaction.atomic():
      scene = glb_state.get_geospatial_scene(scene_uid, lock=True)
      layer = glb_state.get_layer(scene, data['layer_id']) if data.get('layer_id') else None
      layer = glb_state.commit_layer(scene, token, anchor, layer=layer, enable=enabled)
    # The preview render is kept out of the write transaction
    return JsonResponse(glb_state.write_response(layer))


class GeospatialGlbLayer(APIView):
  """Move, place or remove one geospatial GLB layer.

  PUT {anchor?, enabled?}: MOVE the anchor and/or PLACE/TAKE OFF the layer
  DELETE: remove the layer
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  @glb_api_errors('PUT')
  def put(self, request, scene_uid, layer_id):
    data = _glb_request_body(request)
    has_enabled = 'enabled' in data
    if has_enabled:
      _require_bool_enabled(data['enabled'])
    with transaction.atomic():
      scene = glb_state.get_geospatial_scene(scene_uid, lock=True)
      layer = glb_state.get_layer(scene, layer_id)
      # A move followed by a failed placement rolls back together, files included
      with glb_state.discard_files_on_failure(scene):
        if data.get('anchor') is not None:
          glb_state.move_layer(scene, layer, data['anchor'])
        if has_enabled and data['enabled'] != layer.enabled:
          glb_state.set_layer_enabled(scene, layer, data['enabled'])
    return _glb_alignment_response(scene, layer)

  @glb_api_errors('DELETE')
  def delete(self, request, scene_uid, layer_id):
    with transaction.atomic():
      scene = glb_state.get_geospatial_scene(scene_uid, lock=True)
      glb_state.remove_layer(scene, glb_state.get_layer(scene, layer_id))
    scene.refresh_from_db()
    return JsonResponse({
      'success': True,
      'scene_fields': glb_state.scene_form_fields(scene),
      'state_token': glb_state.scene_state_token(scene),
    })


class GeospatialGlbApplyAll(APIView):
  """Set the scene's Apply all GLBs switch.

  PUT {apply: bool}: ON enables every stored GLB layer and places the scene map from them;
  OFF disables them all and restores the flat base map. The stored flag is returned with the
  scene-edit values and state token that the page mirrors.
  """
  authentication_classes = [SessionAuthentication, TokenAuthentication]
  permission_classes = [IsAdminOrReadOnly]

  @glb_api_errors('apply-all')
  def put(self, request, scene_uid):
    data = _glb_request_body(request)
    apply_all = data.get('apply')
    if not isinstance(apply_all, bool):
      raise glb_staging.GlbAlignmentError(400, 'apply must be a boolean')
    with transaction.atomic():
      scene = glb_state.get_geospatial_scene(scene_uid, lock=True)
      glb_state.set_apply_all(scene, apply_all)
    return JsonResponse({
      'glb_apply_all': scene.glb_apply_all,
      'scene_fields': glb_state.scene_form_fields(scene),
      'state_token': glb_state.scene_state_token(scene),
    })


@login_required
def geospatial_glb_layer_download(request, scene_uid, layer_id):
  """Download the file of one stored GLB layer."""
  # Not glb_api_errors: a file download answers with plain-text bodies, not the JSON error object.
  try:
    try:
      scene = glb_state.get_geospatial_scene(scene_uid)
      layer = glb_state.get_layer(scene, layer_id)
    except glb_staging.GlbAlignmentError as e:
      return HttpResponse(e.message, status=e.status)
    if not layer.file:
      return HttpResponse('Not found', status=404)

    # Validate filename to prevent path traversal
    filename = os.path.basename(layer.file.name)
    if not filename.lower().endswith('.glb'):
      return HttpResponse('Invalid file', status=400)

    response = FileResponse(layer.file.open('rb'), content_type='model/gltf-binary')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
  except Exception as e:
    log.error(f"Error downloading GLB: {e}")
    return HttpResponse('An error occurred', status=500)


@superuser_required
def generate_camera_pipeline(request, sensor_id):
  """Generate camera pipeline preview for a specific camera sensor."""
  log.debug(f"generate_camera_pipeline called with sensor_id={sensor_id}, method={request.method}")

  if request.method != 'POST':
    return JsonResponse({"error": "Only POST method allowed"}, status=405)

  try:
    form_data = json.loads(request.body.decode('utf-8'))
    log.debug(f"Received form data: {form_data}")
  except json.JSONDecodeError as e:
    log.error(f"JSON decode error: {e}")
    return JsonResponse({"error": "Invalid JSON data"}, status=400)
  except UnicodeDecodeError as e:
    log.error(f"Unicode decode error: {e}")
    return JsonResponse({"error": "Invalid request encoding"}, status=400)

  try:
    pipeline = generate_pipeline_string_from_dict(form_data)
    return JsonResponse({
      "pipeline": pipeline,
      "success": True
    })
  # error messages specific for pipeline generation are controlled and should be relayed to user
  except (PipelineGenerationValueError, PipelineGenerationNotImplementedError) as e:
    log.error(f"Pipeline generation error: {e}")
    log.error(f"Traceback: {traceback.format_exc()}")
    return JsonResponse({"error": str(e)}, status=500)
  # otherwise show generic error message and not reveal any internal details
  except Exception as e:
    log.error(f"Exception occurred: {e}")
    log.error(f"Traceback: {traceback.format_exc()}")
    return JsonResponse({"error": "Error generating pipeline"}, status=500)

@superuser_required
def generate_mesh_status(request, pk):
  scene = get_object_or_404(Scene, pk=pk)
  request_id = request.GET.get("request_id")
  if not request_id:
    return JsonResponse({"success": False, "error": "missing request_id"}, status=400)

  from .mesh_generator import MeshGenerator, isValidRequestId
  if not isValidRequestId(request_id):
    return JsonResponse({"success": False, "error": "invalid request_id"}, status=400)

  try:
    mesh_generator = MeshGenerator()

    status_data = mesh_generator.mapping_client.getReconstructionStatus(request_id)

    # If mapping service couldn't find it / errored, just return it
    if not status_data.get("success"):
      return JsonResponse(status_data, status=200)

    state = status_data.get("state")

    if state != "complete":
      return JsonResponse(status_data, status=200)

    with transaction.atomic():
      scene = Scene.objects.select_for_update().get(pk=scene.pk)

      if hasattr(scene, "mesh_state") and scene.mesh_state == "complete":
        status_data["finalized"] = True
        return JsonResponse(status_data, status=200)
      finalize_result = mesh_generator.finalizeMeshFromStatus(scene, request_id)

      if not finalize_result.get("success"):
        if hasattr(scene, "mesh_state"):
          scene.mesh_state = "failed"
          scene.save(update_fields=["mesh_state"])
        return JsonResponse(finalize_result, status=500)

      if hasattr(scene, "mesh_state"):
        scene.mesh_state = "complete"
        scene.save(update_fields=["mesh_state"])

    status_data["finalized"] = True
    return JsonResponse(status_data, status=200)

  except Exception as e:
    log.error(f"Mesh status error: {e}")
    log.error(f"Traceback: {traceback.format_exc()}")
    return JsonResponse({
      "success": False,
      "error": "An internal error occurred while getting mesh status",
    }, status=500)

@superuser_required
def generate_mesh(request, pk):
  """Generate 3D mesh from scene cameras using mapping service."""
  if request.method != 'POST':
    return JsonResponse({"error": "Only POST method allowed"}, status=405)

  try:
    from .mesh_generator import MeshGenerator

    # Get scene object
    scene = get_object_or_404(Scene, pk=pk)

    # Generating a mesh replaces an applied GLB, so require explicit confirmation
    if scene.use_glb_map and request.POST.get("override_glb") != "true":
      return JsonResponse({
        "success": False,
        "error": "A GLB map is applied to this scene. Confirm to replace it with the generated mesh.",
        "glb_applied": True,
      }, status=409)

    # Initialize mesh generator
    mesh_type = request.POST.get("mesh_type", "mesh")
    uploaded_map = request.FILES.get("map", None)
    mesh_generator = MeshGenerator()

    # Generate mesh
    result = mesh_generator.startMeshGeneration(scene, mesh_type, uploaded_map=uploaded_map)
    if result.get("success"):
      return JsonResponse({
        "success": True,
        "message": "Mesh generated successfully",
        "request_id": result["request_id"],
        "processing_time": result.get("processing_time", 0),
      })

    return JsonResponse({
      "success": False,
      "error": result.get("error", "Unknown error occurred while generating mesh"),
      "processing_time": result.get("processing_time", 0),
    }, status=400)

  except Exception as e:
    log.error(f"Mesh generation error: {e}")
    import traceback
    log.error(f"Traceback: {traceback.format_exc()}")
    return JsonResponse({
      "success": False,
      "error": "An internal error occurred while generating mesh",
    }, status=500)

@superuser_required
def check_mapping_service_status(request):
  """Check if the mapping service is available and ready."""
  if request.method != 'GET':
    return JsonResponse({"error": "Only GET method allowed"}, status=405)

  try:
    from manager.mesh_generator import MappingServiceClient

    # Check mapping service health
    client = MappingServiceClient()
    health_status = client.checkHealth()

    return JsonResponse(health_status)

  except Exception as e:
    log.error(f"Error checking mapping service status: {e}")
    return JsonResponse({
      "available": False,
      "error": f"An internal error occurred while checking mapping service status"
    }, status=500)
