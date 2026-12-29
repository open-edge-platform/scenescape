# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""UI island bootstrap payloads — single source for Django templates and /api/v1/ui-bootstrap."""

from __future__ import annotations

import json
import os

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.shortcuts import get_object_or_404
from django.urls import reverse

from manager import osm_query
from manager.scene_pairing import pairing_uri, qr_svg
from manager.models import Asset3D, Cam, Scene, SingletonSensor


def osm_roi_disabled_reason(scene) -> str | None:
  """Why "Suggest ROIs with OSM" is unavailable for ``scene``; None when enabled."""
  if scene.map_type != "geospatial_map":
    return "Scene map is not geospatial"
  if not os.environ.get(osm_query.API_KEY_ENV_VAR):
    return f"OSM API key ({osm_query.API_KEY_ENV_VAR}) is not configured"
  return None


def user_auth_token(user) -> str:
  """Return a DRF Token string, creating one if the user has none yet."""
  if user is None or not getattr(user, "is_authenticated", False):
    return ""
  try:
    token = user.auth_token
    return str(token.key) if token else ""
  except ObjectDoesNotExist:
    from rest_framework.authtoken.models import Token
    token, _ = Token.objects.get_or_create(user=user)
    return str(token.key)


def _chrome_active_nav(request) -> str | None:
  match = getattr(request, "resolver_match", None)
  name = getattr(match, "url_name", None) if match else None
  if name in ("index", "sceneDetail"):
    return "scenes"
  if name in ("cam_list", "cam_create", "cam_update", "cam_calibrate", "cam_delete"):
    return "cameras"
  if name in (
      "singleton_sensor_list",
      "singleton_sensor_create",
      "singleton_sensor_update",
      "singleton_sensor_delete",
  ):
    return "sensors"
  if name == "model_list":
    return "models"
  if name in ("asset_list", "asset_create", "asset_update", "asset_delete"):
    return "assets"
  if name in ("pipelines", "pipeline_list"):
    return "pipelines"
  return None


def build_chrome_bootstrap(request) -> dict:
  """JSON payload for the React chrome island (`ss-chrome-bootstrap`)."""
  user = getattr(request, "user", None)
  authenticated = bool(user and getattr(user, "is_authenticated", False))
  docs_version = settings.DOCS_VERSION
  is_kubernetes = bool(settings.KUBERNETES_SERVICE_HOST)
  urls = {
    "home": "/",
    "scenes": "/",
    "cameras": reverse("cam_list"),
    "sensors": reverse("singleton_sensor_list"),
    "assets": reverse("asset_list"),
    "pipelines": reverse("pipelines"),
    "admin": "/admin",
    "signOut": "/sign_out",
    "docs": (
      f"https://docs.openedgeplatform.intel.com/{docs_version}"
      "/scenescape/index.html"
    ),
    "support": "https://github.com/open-edge-platform/scenescape/issues",
    "intel": "https://www.intel.com/",
    "intelLogo": f"{settings.STATIC_URL}images/intel-logo.svg",
  }
  # model_list is only registered when KUBERNETES_SERVICE_HOST is set.
  if is_kubernetes:
    urls["models"] = reverse("model_list")
  return {
    "authenticated": authenticated,
    "username": user.username if authenticated else "",
    "isStaff": bool(authenticated and getattr(user, "is_staff", False)),
    "isSuperuser": bool(authenticated and getattr(user, "is_superuser", False)),
    "enableMlopsFlow": bool(settings.ENABLE_MLOPS_FLOW),
    "mlopsFlowDisabledHint": settings.MLOPS_FLOW_DISABLED_HINT,
    "isKubernetes": is_kubernetes,
    "appName": settings.APP_PROPER_NAME,
    "appVersion": settings.APP_VERSION_NUMBER,
    "appGitCommit": settings.APP_GIT_COMMIT,
    "docsVersion": docs_version,
    "urls": urls,
    "activeNav": _chrome_active_nav(request),
  }


def build_scenes_home_bootstrap(request) -> dict:
  scenes = Scene.objects.order_by("name")
  scenes_payload = []
  for scene in scenes:
    scenes_payload.append({
      "id": str(scene.id),
      "name": scene.name,
      "georeferenced": bool(scene.output_lla and scene.map_corners_lla),
      "thumbnailUrl": scene.thumbnail.url if scene.thumbnail else None,
      "mapUrl": scene.map.url if scene.map else None,
      "detailUrl": reverse("sceneDetail", args=[scene.id]),
      # Single-pane cutover: SPA workspace is sceneDetail (legacy scene_detail gone).
      "detail3dUrl": reverse("sceneDetail", args=[scene.id]),
      "manageUrl": f"{reverse('index')}?ss=scene-manage&id={scene.id}",
      "deleteUrl": (
        reverse("scene_delete", args=[scene.id])
        if request.user.is_superuser else None
      ),
      "counts": {
        "sensors": scene.sensor_set.count(),
        "regions": scene.regions.count(),
        "tripwires": scene.tripwires.count(),
      },
    })
  return {
    "authToken": user_auth_token(request.user),
    "isSuperuser": request.user.is_superuser,
    "scenes": scenes_payload,
    # Same keys as scene-detail bootstrap so New Scene → Geospatial can use them.
    "googleMapsApiKey": getattr(settings, "GOOGLE_MAPS_API_KEY", "") or "",
    "mapboxApiKey": getattr(settings, "MAPBOX_API_KEY", "") or "",
  }


def _scene_pairing(request, scene) -> dict | None:
  """Handheld pairing URI and QR (superusers only); password and UID stay out."""
  if not request.user.is_superuser:
    return None
  uri = pairing_uri(request.get_host(), request.user.username, scene.name, scene.id)
  return {"uri": uri, "svg": qr_svg(uri)}


def _json_list(raw) -> list:
  try:
    parsed = json.loads(raw or "[]")
  except (TypeError, json.JSONDecodeError):
    return []
  return parsed if isinstance(parsed, list) else []


def _url_if(allowed, name, *args) -> str | None:
  return reverse(name, args=list(args)) if allowed else None


def _ptz_calibration_version(sensor) -> str | None:
  block = sensor.cam.ptz_calibration
  version = block.get("calibration_version") if isinstance(block, dict) else None
  return version if isinstance(version, str) and version else None


def _scene_camera_entry(sensor, is_super) -> dict:
  return {
    "id": str(sensor.id),
    "sensorId": sensor.sensor_id,
    "name": sensor.name,
    "calibrateHref": f"?ss=calibrate-cam&id={sensor.id}",
    "cmdTopic": f"scenescape/cmd/camera/{sensor.sensor_id}",
    "deleteUrl": _url_if(is_super, "cam_delete", sensor.id),
    "ptzCalibrationVersion": _ptz_calibration_version(sensor),
  }


def _scene_sensor_entry(sensor, is_super) -> dict:
  return {
    "id": str(sensor.id),
    "sensorId": sensor.sensor_id,
    "name": sensor.name,
    "iconUrl": sensor.icon.url if sensor.icon else None,
    "areaJson": sensor.areaJSON(),
    "calibrateHref": f"?ss=calibrate-sensor&id={sensor.id}",
    "editHref": f"?ss=sensor-edit&id={sensor.sensor_id}",
    "deleteUrl": _url_if(is_super, "singleton_sensor_delete", sensor.id),
  }


def _child_rest_uid(link) -> str:
  if link.child is not None:
    return str(link.child.id)
  if link.remote_child_id:
    return str(link.remote_child_id)
  return str(link.id)


def _scene_child_entry(link, is_super) -> dict:
  child = link.child
  rest_uid = _child_rest_uid(link)
  return {
    "id": str(link.id),
    "name": child.name if child else (link.child_name or "Child"),
    "childType": link.child_type,
    "remoteChildId": str(link.remote_child_id) if link.remote_child_id else None,
    "detailUrl": reverse("sceneDetail", args=[child.id]) if child else None,
    "thumbnailUrl": child.thumbnail.url if child and child.thumbnail else None,
    "mapUrl": child.map.url if child and child.map else None,
    "restUid": rest_uid,
    "editHref": f"?ss=child-edit&id={rest_uid}",
    "deleteUrl": _url_if(is_super, "child_delete", link.id),
  }


def _scene_summary(scene) -> dict:
  return {
    "id": str(scene.id),
    "name": scene.name,
    "scale": scene.scale,
    "mapOriginX": scene.map_origin_x,
    "mapOriginY": scene.map_origin_y,
    "mapUrl": scene.map.url if scene.map else None,
    "thumbnailUrl": scene.thumbnail.url if scene.thumbnail else None,
    "wssConnection": scene.wssConnection(),
    "outputLla": bool(scene.output_lla),
    "georeferenced": bool(scene.output_lla and scene.map_corners_lla),
    "osmRoiDisabledReason": osm_roi_disabled_reason(scene),
  }


def _scene_detail_urls(scene, is_super) -> dict:
  return {
    "scenesHome": reverse("index"),
    "camList": reverse("cam_list"),
    "sensorList": reverse("singleton_sensor_list"),
    "scene3d": reverse("sceneDetail", args=[scene.id]),
    "sceneEdit": _url_if(is_super, "scene_update", scene.id),
    "sceneDelete": _url_if(is_super, "scene_delete", scene.id),
    "camCreate": (
      f"{reverse('cam_create')}?scene={scene.id}" if is_super else None
    ),
  }


def _scene_counts(scene) -> dict:
  return {
    "sensors": scene.sensor_set.count(),
    "regions": scene.regions.count(),
    "tripwires": scene.tripwires.count(),
  }


def _scene_options() -> list[dict]:
  return [
    {
      "id": str(s.id),
      "name": s.name,
      "georeferenced": bool(s.output_lla and s.map_corners_lla),
      "mapUrl": s.map.url if s.map else None,
    }
    for s in Scene.objects.order_by("name")
  ]


def build_scene_detail_bootstrap(request, scene_id) -> dict:
  from manager.views import getAllChildrenMetaData

  scene = get_object_or_404(Scene, pk=scene_id)
  child_rois, child_trips, child_sensors = getAllChildrenMetaData(scene_id)
  is_super = request.user.is_superuser

  sensor_rows = list(scene.sensor_set.select_related("cam").order_by("name"))
  cameras = [
    _scene_camera_entry(s, is_super) for s in sensor_rows if s.type == "camera"
  ]
  sensors = [
    _scene_sensor_entry(s, is_super) for s in sensor_rows if s.type == "generic"
  ]
  children = [_scene_child_entry(link, is_super) for link in scene.children.all()]
  regions = _json_list(scene.roiJSON())
  tripwires = _json_list(scene.tripwireJSON())

  return {
    "scene": {**_scene_summary(scene), "pairing": _scene_pairing(request, scene)},
    "cameras": cameras,
    "sensors": sensors,
    "children": children,
    "regions": regions,
    "tripwires": tripwires,
    "assetMarkColors": {
      asset.name: asset.mark_color
      for asset in Asset3D.objects.all()
    },
    "counts": {
      "sensors": len(sensors),
      "regions": len(regions),
      "tripwires": len(tripwires),
      "children": len(children),
    },
    "urls": _scene_detail_urls(scene, is_super),
    "authToken": user_auth_token(request.user),
    "isSuperuser": is_super,
    "isKubernetes": bool(settings.KUBERNETES_SERVICE_HOST),
    "appVersion": getattr(settings, "APP_VERSION_NUMBER", None),
    "appGitCommit": getattr(settings, "APP_GIT_COMMIT", None),
    "googleMapsApiKey": getattr(settings, "GOOGLE_MAPS_API_KEY", "") or "",
    "mapboxApiKey": getattr(settings, "MAPBOX_API_KEY", "") or "",
    "deleteImpact": _scene_counts(scene),
    "childRoiJson": child_rois,
    "childTripwireJson": child_trips,
    "childSensorJson": child_sensors,
    "scenes": _scene_options(),
  }


def _scene_picker() -> list[dict]:
  return [
    {"id": str(s.id), "name": s.name}
    for s in Scene.objects.order_by("name")
  ]


def _primary_action(is_super, label, list_name, ss, element_id):
  if not is_super:
    return None
  return {
    "label": label,
    "href": f"{reverse(list_name)}?ss={ss}",
    "id": element_id,
  }


def _scene_link_cell(scene, source) -> dict:
  if not scene:
    return {"text": "--", "href": None}
  return {
    "text": str(scene),
    "href": f"{reverse('sceneDetail', args=[scene.id])}?from={source}",
  }


def _device_actions(is_super, scene, spec, device) -> list[dict]:
  """Manage (scene-bound) or Edit, then Delete; superusers only."""
  if not is_super:
    return []
  base = reverse(spec["list"])
  if scene:
    first = {
      "label": "Manage",
      "href": f"{base}?ss={spec['manage']}&id={device.id}",
    }
  else:
    first = {
      "label": "Edit",
      "href": f"{base}?ss={spec['edit']}&id={device.sensor_id}",
    }
  delete = {
    "label": "Delete",
    # Django DeleteView still keys by pk; REST deletes must use sensor_id so a
    # numeric sensor_id cannot steal another row's pk (ManageThing looks up
    # sensor_id before falling back to pk).
    "href": reverse(spec["delete"], args=[device.id]),
    "restUid": device.sensor_id,
    "tone": "danger",
  }
  return [first, delete]


_CAM_SPEC = {
  "list": "cam_list", "manage": "calibrate-cam", "edit": "cam-edit",
  "delete": "cam_delete",
}
_SENSOR_SPEC = {
  "list": "singleton_sensor_list", "manage": "calibrate-sensor",
  "edit": "sensor-edit", "delete": "singleton_sensor_delete",
}


def _singleton_type_label(sensor) -> str:
  if not sensor.singleton_type:
    return "—"
  return sensor.get_singleton_type_display().replace("_", " ").title()


def build_cameras_list_bootstrap(request) -> dict:
  is_super = request.user.is_superuser
  rows = []
  for cam in Cam.objects.all():
    scene = cam.scene
    rows.append({
      "id": str(cam.id),
      "cells": [
        {"text": str(cam)},
        {"text": cam.sensor_id},
        _scene_link_cell(scene, "cam-list"),
      ],
      "actions": _device_actions(is_super, scene, _CAM_SPEC, cam),
    })
  return {
    "title": "Cameras",
    "breadcrumbs": [{"label": "Cameras"}],
    "primaryAction": _primary_action(
      is_super, "+ New Camera", "cam_list", "cam-create", "new-camera"),
    "columns": ["Camera Name", "Camera ID", "Scene"],
    "rows": rows,
    "emptyMessage": "No cameras are available.",
    "isSuperuser": is_super,
  }


def build_sensors_list_bootstrap(request) -> dict:
  is_super = request.user.is_superuser
  rows = []
  for sensor in SingletonSensor.objects.all():
    scene = sensor.scene
    rows.append({
      "id": str(sensor.id),
      "cells": [
        {"text": str(sensor)},
        {"text": sensor.sensor_id},
        _scene_link_cell(scene, "sensor-list"),
        {"text": _singleton_type_label(sensor)},
      ],
      "actions": _device_actions(is_super, scene, _SENSOR_SPEC, sensor),
    })
  return {
    "title": "Sensors",
    "breadcrumbs": [{"label": "Sensors"}],
    "primaryAction": _primary_action(
      is_super, "+ New Sensor", "singleton_sensor_list", "sensor-create",
      "new-sensor"),
    "columns": ["Sensor Name", "Sensor ID", "Scene", "Type"],
    "rows": rows,
    "emptyMessage": "No sensors are available.",
    "isSuperuser": is_super,
  }


def build_assets_list_bootstrap(request) -> dict:
  primary = None
  if request.user.is_superuser:
    primary = {
      "label": "+ New Object",
      "href": f"{reverse('asset_list')}?ss=asset-create",
      "id": "new-asset",
    }
  rows = []
  for asset in Asset3D.objects.all():
    actions = []
    if request.user.is_superuser:
      actions.append({
        "label": "Update",
        "href": f"{reverse('asset_list')}?ss=asset-edit&id={asset.id}",
        "id": f"obj-manage-{asset.name}",
      })
      actions.append({
        "label": "Delete",
        "href": reverse("asset_delete", args=[asset.id]),
        "tone": "danger",
      })
    mark = (asset.mark_color or "").strip() or "#888888"
    size_text = f"{asset.x_size:g} × {asset.y_size:g} × {asset.z_size:g}"
    if asset.model_3d:
      model_name = asset.model_3d.name.rsplit("/", 1)[-1]
    else:
      model_name = "—"
    rows.append({
      "id": str(asset.id),
      "cells": [
        {"text": asset.name},
        {"text": size_text},
        {"text": mark, "swatch": mark},
        {"text": model_name},
        {"text": f"{asset.tracking_radius:g} m"},
      ],
      "actions": actions,
    })
  return {
    "title": "Object Library",
    "breadcrumbs": [{"label": "Object Library"}],
    "primaryAction": primary,
    "columns": [
      "Name", "Size", "Mark color", "3D model", "Tracking radius",
    ],
    "rows": rows,
    "emptyMessage": "No objects are available.",
    "isSuperuser": request.user.is_superuser,
  }


def _cam_sheet_extras() -> dict:
  return {
    "isKubernetes": bool(settings.KUBERNETES_SERVICE_HOST),
    "cameras": [
      {
        "id": str(cam.id),
        "sensorId": cam.sensor_id,
        "name": str(cam),
        "sceneId": str(cam.scene_id) if cam.scene_id else None,
      }
      for cam in Cam.objects.all()
    ],
  }


def _sensor_sheet_extras() -> dict:
  return {
    "sensors": [
      {
        "id": str(sensor.id),
        "sensorId": sensor.sensor_id,
        "name": str(sensor),
        "sceneId": str(sensor.scene_id) if sensor.scene_id else None,
      }
      for sensor in SingletonSensor.objects.all()
    ],
    "mapOrigins": {
      str(scene.id): [scene.map_origin_x, scene.map_origin_y]
      for scene in Scene.objects.all()
    },
  }


_SHEET_EXTRAS = {"cam": _cam_sheet_extras, "sensor": _sensor_sheet_extras}


def build_list_sheets_bootstrap(request, kind: str) -> dict:
  kind = (kind or "").strip().lower()
  if kind not in ("cam", "sensor", "asset"):
    raise ValueError("list-sheets bootstrap requires id=cam|sensor|asset")
  payload = {
    "authToken": user_auth_token(request.user),
    "isSuperuser": request.user.is_superuser,
    "kind": kind,
    "defaultSceneId": None,
    "scenes": _scene_picker() if kind in _SHEET_EXTRAS else [],
  }
  extras = _SHEET_EXTRAS.get(kind)
  if extras:
    payload.update(extras())
  return payload


def build_models_directory_bootstrap(request) -> dict:
  return {
    "authToken": user_auth_token(request.user),
    "isSuperuser": request.user.is_superuser,
  }


def build_pipelines_bootstrap(request) -> dict:
  return {
    "authToken": user_auth_token(request.user),
    "isSuperuser": request.user.is_superuser,
  }


def build_sign_in_bootstrap(request) -> dict:
  docs_version = settings.DOCS_VERSION
  next_url = request.GET.get("next") or ""
  return {
    "appName": settings.APP_PROPER_NAME,
    "appVersion": settings.APP_VERSION_NUMBER,
    "intelLogo": f"{settings.STATIC_URL}images/intel-logo.svg",
    "intelHref": "https://www.intel.com/",
    "nextUrl": next_url,
    "docsVersion": docs_version,
  }


def _scene_detail_page(request, entity_id) -> dict:
  if not entity_id:
    raise ValueError("scene bootstrap requires id")
  return build_scene_detail_bootstrap(request, entity_id)


def _page_builder(builder):
  return lambda request, _entity_id: builder(request)


_PAGE_BUILDERS = {
  name: builder
  for names, builder in (
    (("chrome",), _page_builder(build_chrome_bootstrap)),
    (("scenes", "scenes-home", "home"), _page_builder(build_scenes_home_bootstrap)),
    (("scene", "scene-detail"), _scene_detail_page),
    (("cameras", "cam-list", "cam"), _page_builder(build_cameras_list_bootstrap)),
    (
      ("sensors", "sensor-list", "singleton-sensor"),
      _page_builder(build_sensors_list_bootstrap),
    ),
    (
      ("assets", "asset-list", "object-library"),
      _page_builder(build_assets_list_bootstrap),
    ),
    (
      ("models", "model-list", "models-directory"),
      _page_builder(build_models_directory_bootstrap),
    ),
    (("pipelines", "pipeline-list"), _page_builder(build_pipelines_bootstrap)),
    (
      ("list-sheets", "sheets"),
      lambda request, entity_id: build_list_sheets_bootstrap(request, entity_id or ""),
    ),
    (("sign-in", "signin", "login"), _page_builder(build_sign_in_bootstrap)),
  )
  for name in names
}


def resolve_ui_bootstrap(request, page: str, entity_id: str | None = None) -> dict:
  """Return bootstrap dict for page name. Raises ValueError for bad page/id."""
  page = (page or "").strip().lower()
  builder = _PAGE_BUILDERS.get(page)
  if builder is None:
    raise ValueError(f"unknown page: {page}")
  return builder(request, entity_id)
