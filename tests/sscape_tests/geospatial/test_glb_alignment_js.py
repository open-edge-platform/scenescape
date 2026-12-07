# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import re
from pathlib import Path

import pytest

from tests.utils.node_harness import run_node

_TESTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _TESTS_DIR.parent.parent.parent
_HARNESS = _TESTS_DIR / "align_harness.js"
_SCENE_UPDATE_TEMPLATE = (
  _REPO_ROOT / "manager" / "src" / "manager" / "templates" / "scene" / "scene_update.html"
)
FRAME_APPLIED = "#2e7d32"
FRAME_UNAPPLIED = "#c62828"
MOVING_OPACITY = 0.3
STAGED_OPACITY = 0.7
SAVED_OPACITY = 0.7
_NO_SAVED = {"status": 200, "body": {"max_layers": 1, "layers": []}}

SCENE_FIELDS_APPLIED = {
  "scale": 2.5,
  "rotation_x": 90.0,
  "rotation_y": 0.0,
  "rotation_z": 0.0,
  "translation_x": 12.5,
  "translation_y": -4.0,
  "translation_z": 0.0,
  "map_corners_lla": [[37.1, -122.1, 0.0], [37.1, -122.0, 0.0], [37.0, -122.0, 0.0], [37.0, -122.1, 0.0]],
}
SCENE_FIELDS_BASE = {
  "scale": None,
  "rotation_x": 0.0,
  "rotation_y": 0.0,
  "rotation_z": 0.0,
  "translation_x": 0.0,
  "translation_y": 0.0,
  "translation_z": 0.0,
  "map_corners_lla": None,
}


def run_js(scenario, args):
  """Run harness via stdin/stdout JSON."""
  return run_node(_HARNESS, {"scenario": scenario, "args": args})


def _align(responses, steps, **extra):
  """Run the align scenario on a geospatial scene whose map centre is set."""
  args = {"mapType": "geospatial_map", "center": ["37", "-122"], "responses": responses, "steps": steps}
  return run_js("align", {**args, **extra})


def _saved_model_get(**overrides):
  """GLB list response with one saved layer at the default test anchor."""
  layer = {
    "id": "layer-1",
    "order": 0,
    "enabled": False,
    "filename": "model.glb",
    "download_url": "/media/model.glb",
    "anchor": {"lat": 37, "lng": -122, "heading_deg": 0},
    "footprint_m": {"width": 100, "height": 60},
    "preview_url": "/saved.png",
  }
  if "use_glb_map" in overrides:
    overrides["enabled"] = overrides.pop("use_glb_map")
  return {"status": 200, "body": {"max_layers": 1, "layers": [{**layer, **overrides}]}}


def _preview_resp(token):
  """Successful GLB preview response for a staged token."""
  return {
    "status": 200,
    "body": {
      "token": token,
      "preview_url": "/img.png",
      "footprint_m": {"width": 100, "height": 60},
      "anchor": {"lat": 37, "lng": -122, "heading_deg": 0},
    },
  }


def _last_opacity(res):
  """Opacity most recently set on the map overlay."""
  return [c[1] for c in res["calls"] if c[0] == "setOverlayOpacity"][-1]


@pytest.mark.usefixtures("node_runtime")
class TestGlbAlignment:
  """Test GLB alignment UI behaviour through the node harness."""

  def test_visibility_non_geospatial(self):
    """Row hidden when not geospatial_map type."""
    res = run_js("align", {"mapType": "image_map", "center": ["37", "-122"], "steps": []})
    assert res["rowDisplay"] == "none"

  @pytest.mark.parametrize("center, steps, disabled", [
    (["", ""], [], True),
    (["37", "-122"], [], False),
    (["", ""], [["upload"]], True),
  ], ids=["no-centre", "centre-set", "upload-refused-without-centre"])
  def test_file_input_needs_map_centre(self, center, steps, disabled):
    """File input is disabled, with a hint, until the map centre is set; an upload attempted without one is refused."""
    res = run_js("align", {"mapType": "geospatial_map", "center": center, "steps": steps})
    assert res["fileDisabled"] is disabled
    assert ("map location" in res["hint"].lower()) is disabled
    if steps:
      assert "map location" in res["status"].lower()
      assert res["fileTitle"] == ""

  def test_upload_shows_controls_draws_overlay_and_locks_input_while_in_flight(self):
    """Upload success shows the controls and overlay; the file input stays locked until the preview settles."""
    res = _align([_NO_SAVED, _preview_resp("tok1")], [["upload"]])
    assert res["cancelDisplay"] == ""
    assert len(res["fetches"]) == 2
    preview = res["fetches"][1]
    assert preview["url"].endswith("geospatial-glb-preview")
    assert preview["method"] == "POST"
    assert preview["headers"]["X-CSRFToken"] == "tok"
    assert preview["body"]["formData"][0][0] == "file"
    assert preview["ui"] == {
      "fileDisabled": True,
      "filePointerEvents": "none",
      "fileWrapTitle": "loading glb...",
    }
    assert res["fetches"][0]["ui"]["fileDisabled"] is False
    assert [c[3] for c in res["calls"] if c[0] == "setOverlay"] == [STAGED_OPACITY]
    assert not any("fitToCorners" in str(c) for c in res["calls"])
    assert res["statusList"] is None
    assert (res["fileDisabled"], res["filePointerEvents"], res["fileTitle"]) == (False, "", "")

  def test_upload_error_is_shown_as_errorlist_and_unlocks(self):
    """A rejected file shows its message in an errorlist box, like the scene upload form."""
    res = _align([_NO_SAVED, {"status": 400, "body": {"error": "Invalid GLB"}}], [["upload"]])
    assert res["statusList"] == {"tagName": "UL", "className": "errorlist", "items": ["Invalid GLB"]}
    assert res["cancelDisplay"] == "none"
    assert (res["fileDisabled"], res["filePointerEvents"], res["fileTitle"]) == (False, "", "")

  @pytest.mark.parametrize("limit_bytes, message", [
    (132 * 1024 * 1024, "The 3D model is too large. The upload limit is 132 MB."),
    (1536 * 1024, "The 3D model is too large. The upload limit is 1.5 MB."),
    (None, "Request failed (413)"),
  ], ids=["limit-132-mb", "limit-1-5-mb", "no-limit-generic-status"])
  def test_upload_413_without_json_names_the_configured_limit(self, limit_bytes, message):
    """A 413 with a non-JSON body names the server's upload limit, or falls back to the status when none is set."""
    extra = {} if limit_bytes is None else {"maxUploadBytes": limit_bytes}
    res = _align([_NO_SAVED, {"status": 413, "nonJson": True}], [["upload"]], **extra)
    assert res["statusList"]["items"] == [message]

  @pytest.mark.parametrize("response, status, saved_shown", [
    (
      {"status": 500, "body": {"error": "boom"}},
      {"tagName": "UL", "className": "errorlist", "items": ["Could not load the saved 3D model: boom"]},
      False,
    ),
    (_saved_model_get(), None, True),
    (_NO_SAVED, None, False),
  ], ids=["load-failure-shown", "saved-model-loads-silently", "no-saved-model-silent"])
  def test_load_saved_alignment_status(self, response, status, saved_shown):
    """A failed load shows an error, not an empty form; a loaded or absent saved model leaves the status empty."""
    res = _align([response], [])
    assert res["statusList"] == status
    assert (res["savedBlockDisplay"] == "") is saved_shown

  def test_toggle_apply_sends_put_without_confirm(self):
    """Applying a saved model goes straight to the PUT with no confirm dialog."""
    responses = [
      _saved_model_get(),
      {"status": 200, "body": {"enabled": True, "preview_url": "/saved.png"}},
    ]
    res = _align(responses, [["toggleUse", True]], confirm=False)
    assert res["confirms"] == []
    assert [f["method"] for f in res["fetches"]] == ["GET", "PUT"]

  @pytest.mark.parametrize("start, end, prevented, moved", [
    ([0, 0], [100, 100], True, True),
    ([100000, 100000], [100100, 100100], False, False),
  ], ids=["inside-footprint", "outside-footprint"])
  def test_drag_prevents_pan_and_moves_anchor_only_inside_footprint(self, start, end, prevented, moved):
    """A drag inside the footprint prevents map pan and moves the anchor; a drag outside leaves both alone."""
    res = _align([_NO_SAVED, _preview_resp("tok1")], [["upload"], ["drag", start, end]])
    assert res["events"][0]["prevented"] is prevented
    assert (res["anchor"]["lat"] < 37) is moved
    assert (res["anchor"]["lng"] > -122) is moved
    assert res["dirty"] is moved

  @pytest.mark.parametrize("east, lng, dirty", [
    (100000, -122, False),
    (40000, pytest.approx(-121.6), True),
  ], ids=["beyond-50-km-ignored", "within-50-km-applied"])
  def test_drag_is_applied_only_within_50_km_of_map_centre(self, east, lng, dirty):
    """Boundary: a drag putting the anchor over 50 km from the map centre is refused; a shorter one moves it."""
    res = _align([_NO_SAVED, _preview_resp("tok1")], [["upload"], ["drag", [0, 0], [east, 0]]])
    assert res["anchor"]["lng"] == lng
    assert res["dirty"] is dirty

  @pytest.mark.parametrize("action", ["cancel", "cancelClick"], ids=["cancel-api", "cancel-button-click"])
  def test_cancel_discards_staged_model_and_hides_its_controls(self, action):
    """Cancel removes the staged overlay, footprint and dial and hides Cancel; with nothing staged it stays hidden."""
    staged = _align(_STAGED, [["upload"]])
    assert staged["cancelDisplay"] == ""
    assert staged["footprintText"] == "Footprint: 100.0 \u00d7 60.0 m"
    res = _align(_STAGED, [["upload"], [action]])
    assert res["cancelDisplay"] == "none"
    assert res["footprintText"] == ""
    assert res["staged"] is None
    assert res["dialTrail"] == [None, "", "none"]
    assert any("removeOverlay" in str(c) for c in res["calls"])
    assert _align(_STAGED, [])["cancelDisplay"] == "none"
    assert _align([_saved_model_get()], [])["cancelDisplay"] == "none"

  def test_saved_only_model_shows_dial_at_saved_heading(self):
    """A saved GLB with no staged replacement shows the dial with the knob at the saved heading."""
    anchor = {"lat": 37, "lng": -122, "heading_deg": 45}
    res = _align([_saved_model_get(anchor=anchor)], [])
    assert res["dial"]["attrs"]["aria-valuenow"] == "45.0"

  @pytest.mark.parametrize("responses, steps, confirm, prompts, prevented, staged, extra", [
    pytest.param(
      [_NO_SAVED, _preview_resp("tok1"), _preview_resp("tok2")],
      [["upload"], ["click"], ["upload"]],
      True, ["discard"], False, "tok2",
      {"removeOverlay": True, "lastFetchIsPreview": True},
      id="staged-replaced",
    ),
    pytest.param(
      [_saved_model_get()], [["click"]],
      True, ["replace"], False, None,
      {"savedBlockDisplay": "", "mapFrame": FRAME_UNAPPLIED},
      id="saved-kept-until-saved",
    ),
    pytest.param(
      [_NO_SAVED, _preview_resp("tok1")], [["upload"], ["click"]],
      False, ["discard"], True, "tok1",
      {"removeOverlay": False},
      id="staged-declined",
    ),
    pytest.param(
      [_saved_model_get()], [["click"]],
      False, ["replace"], True, None,
      {"removeOverlay": False},
      id="saved-declined",
    ),
    pytest.param([_NO_SAVED], [["click"]], True, [], False, None, {}, id="nothing-to-lose-no-prompt"),
  ])
  def test_choose_file_prompts_before_discarding_a_model(
    self, responses, steps, confirm, prompts, prevented, staged, extra
  ):
    """Choosing a file asks before discarding a staged or saved model; declining blocks the picker and keeps it."""
    res = _align(responses, steps, confirm=confirm, geomapReady=True)
    assert len(res["confirms"]) == len(prompts)
    for word, message in zip(prompts, res["confirms"]):
      assert word in message.lower()
    assert res["clicks"] == [{"prevented": prevented}]
    assert res["staged"] == staged
    observed = {
      "removeOverlay": any("removeOverlay" in str(c) for c in res["calls"]),
      "lastFetchIsPreview": res["fetches"][-1]["url"].endswith("geospatial-glb-preview"),
      "savedBlockDisplay": res["savedBlockDisplay"],
      "mapFrame": res["mapFrame"],
    }
    assert {key: observed[key] for key in extra} == extra

  @pytest.mark.parametrize("order", ["mapFirst", "fetchFirst"])
  def test_saved_overlay_drawn_see_through_once_map_ready(self, order):
    """A saved model draws after both map ready and saved fetch, in either order, without covering the map."""
    res = run_js(
      "savedOverlay",
      {
        "mapType": "geospatial_map",
        "center": ["37", "-122"],
        "order": order,
        "responses": [_saved_model_get()],
      },
    )
    overlays = [c for c in res["calls"] if c[0] == "setOverlay"]
    assert len(overlays) == 1
    assert overlays[0][1] == "/saved.png"
    assert overlays[0][3] == SAVED_OPACITY
    assert res["calls"][-1] == ["setOverlayOpacity", SAVED_OPACITY, "glb-overlay"]

  def test_save_position_offered_after_a_shift_and_hidden_once_saved(self):
    """Shifting a saved model by drag or by dial offers Save position; saving sends the anchor and hides it again."""
    res = _align([_saved_model_get(), {"status": 200, "body": {}}], [["drag", [0, 0], [100, 100]], ["save"]])
    assert res["savePosTrail"] == ["none", "", "none"]
    put = res["fetches"][-1]
    assert put["method"] == "PUT"
    assert put["body"] == {"anchor": res["anchor"]}
    assert res["status"] == "Position saved"
    assert res["dirty"] is False
    rotated = _align([_saved_model_get()], [["dialDrag", [0, -40], [40, 0]]])
    assert rotated["savePosTrail"] == ["none", ""]
    assert rotated["anchor"]["heading_deg"] == pytest.approx(90)

  def test_drag_during_save_stays_unsaved(self):
    """A shift made while a save is in flight is not recorded as saved."""
    res = _align([_saved_model_get(), {"status": 200, "body": {}}], [["saveAndDrag", [0, 0], [100, 100]]])
    sent = res["fetches"][-1]["body"]["anchor"]
    assert res["savedAnchor"] == sent
    assert res["anchor"] != sent
    assert res["dirty"] is True
    assert res["savePosTrail"][-1] == ""

  def test_save_position_stays_on_failed_save_and_clears_on_replace_or_remove(self):
    """A failed save keeps the shift unsaved and the button available; staging a replacement or removing hides it."""
    res = _align(
      [_saved_model_get(), {"status": 500, "body": {"error": "boom"}}],
      [["drag", [0, 0], [100, 100]], ["save"]],
    )
    assert res["savePosTrail"] == ["none", "", ""]
    assert res["status"] == "boom"
    assert res["dirty"] is True
    staged = _align([_saved_model_get(), _preview_resp("tok1")], [["drag", [0, 0], [100, 100]], ["upload"]])
    assert staged["savePosTrail"] == ["none", "", "none"]
    assert staged["cancelDisplay"] == ""
    removed = _align([_saved_model_get(), {"status": 204, "body": {}}], [["drag", [0, 0], [100, 100]], ["remove"]])
    assert removed["savePosTrail"] == ["none", "", "none"]
    assert removed["dirty"] is False

  def test_save_scene_posts_shifted_anchor_when_idle(self):
    """Save Scene Updates carries a shifted anchor and clears the prompt; an idle position save does not block it."""
    res = _align([_saved_model_get()], [["drag", [0, 0], [100, 100]], ["submit"]])
    assert res["glbChanges"] == [{"layer_id": "layer-1", "anchor": res["anchor"]}]
    assert res["dirty"] is False
    (submit,) = res["submits"]
    assert submit["prevented"] is False

  @pytest.mark.parametrize("map_type, steps", [
    ("geospatial_map", [["submit"]]),
    ("map_upload", [["drag", [0, 0], [100, 100]], ["submit"]]),
  ], ids=["unshifted-saved-model", "non-geospatial-scene"])
  def test_save_scene_posts_nothing_without_a_shifted_geospatial_model(self, map_type, steps):
    """An unshifted saved model adds nothing, and so does a moved one once the scene leaves geospatial."""
    res = _align([_saved_model_get()], steps, mapType=map_type)
    assert res["formInputs"] == []

  def test_save_scene_posts_staged_token_and_staged_anchor(self):
    """A staged GLB posts its token and anchor even if never dragged; with no saved model it has no layer id."""
    steps = [["drag", [0, 0], [100, 100]], ["upload"], ["drag", [0, 0], [100, 100]], ["submit"]]
    res = _align([_saved_model_get(), _preview_resp("tok1")], steps)
    assert res["glbChanges"] == [
      {"token": "tok1", "anchor": res["anchor"], "layer_id": "layer-1", "enabled": False}
    ]
    assert res["dirty"] is False

    res = _align([_saved_model_get(), _preview_resp("tok1")], [["upload"], ["submit"]])
    assert res["glbChanges"] == [
      {"token": "tok1", "anchor": {"lat": 37, "lng": -122, "heading_deg": 0}, "layer_id": "layer-1", "enabled": False}
    ]

    res = _align([_NO_SAVED, _preview_resp("tok1")], [["upload"], ["submit"]])
    (submit,) = res["submits"]
    assert submit["prevented"] is False
    assert res["glbChanges"] == [
      {"token": "tok1", "anchor": {"lat": 37, "lng": -122, "heading_deg": 0}, "enabled": True}
    ]
    assert [f["method"] for f in res["fetches"]] == ["GET", "POST"]

  def test_save_scene_replaces_stale_inputs(self):
    """A second submit replaces the earlier token and anchor inputs instead of posting duplicates."""
    steps = [["upload"], ["submit"], ["drag", [0, 0], [100, 100]], ["submit"]]
    res = _align([_saved_model_get(), _preview_resp("tok1")], steps)
    assert len(res["glbChanges"]) == 1
    assert res["glbChanges"][0]["anchor"] == res["anchor"]

  def test_overlay_frame_follows_apply_toggle_and_failed_apply(self):
    """The frame turns green when applied and red when unapplied; a failed apply leaves it as it was."""
    responses = [
      _saved_model_get(),
      {"status": 200, "body": {"enabled": True, "preview_url": "/applied.png"}},
      {"status": 200, "body": {"enabled": False, "preview_url": "/saved.png"}},
      {"status": 500, "body": {"error": "boom"}},
    ]
    res = _align(responses, [["toggleUse", True], ["toggleUse", False], ["toggleUse", True]], geomapReady=True)
    assert res["status"] == "boom"
    assert res["frameTrail"] == [FRAME_UNAPPLIED, FRAME_APPLIED, FRAME_UNAPPLIED, FRAME_UNAPPLIED]

  @pytest.mark.parametrize("responses, steps, frames, observed", [
    pytest.param([_saved_model_get(), _preview_resp("tok1")], [["upload"]], [FRAME_UNAPPLIED, None],
                 {"savedBlockDisplay": "none", "cancelDisplay": ""}, id="stage-hides-saved-block-and-frame"),
    pytest.param([_saved_model_get(), _preview_resp("tok1")], [["upload"], ["cancel"]],
                 [FRAME_UNAPPLIED, None, FRAME_UNAPPLIED],
                 {"savedBlockDisplay": "", "cancelDisplay": "none"}, id="cancel-restores-saved-block-and-frame"),
    pytest.param([_saved_model_get(use_glb_map=True), {"status": 204, "body": {}}], [["remove"]],
                 [FRAME_APPLIED, None], {}, id="remove-clears-applied-frame"),
    pytest.param([_NO_SAVED], [], [None], {}, id="no-saved-model-has-no-frame"),
  ])
  def test_overlay_frame_and_saved_block_follow_stage_cancel_and_remove(self, responses, steps, frames, observed):
    """Staging hides the saved block and frame; cancel restores them; remove clears the frame; no model, no frame."""
    res = _align(responses, steps, geomapReady=True)
    assert res["frameTrail"] == frames
    assert {key: res[key] for key in observed} == observed

  def test_saved_model_without_preview_shows_a_message(self):
    """A saved model whose preview is missing says so instead of drawing nothing silently."""
    res = _align([_saved_model_get(preview_url=None)], [], geomapReady=True)
    assert "preview" in res["status"]
    assert not [c for c in res["calls"] if c[0] == "setOverlay"]

  def test_toggle_use_writes_applied_and_base_scene_fields_and_token_to_form(self):
    """Applying then unapplying the GLB writes each response's state token and scene fields into the scene-edit form."""
    responses = [
      _saved_model_get(),
      {"status": 200, "body": {"enabled": True, "preview_url": "/applied.png",
                               "state_token": "tok-applied", "scene_fields": SCENE_FIELDS_APPLIED}},
      {"status": 200, "body": {"enabled": False, "preview_url": "/saved.png",
                               "state_token": "tok-base", "scene_fields": SCENE_FIELDS_BASE}},
    ]
    res = _align(responses, [["toggleUse", True], ["toggleUse", False]])
    _assert_form_matches(res["sceneFormTrail"][1], SCENE_FIELDS_APPLIED)
    assert res["sceneFormTrail"][2] == {
      "id_scale": "",
      "id_rotation_x": 0,
      "id_rotation_y": 0,
      "id_rotation_z": 0,
      "id_translation_x": 0,
      "id_translation_y": 0,
      "id_translation_z": 0,
      "id_map_corners_lla": "",
    }
    assert res["stateToken"] == "tok-base"

  @pytest.mark.parametrize("remove_body, expected_fields", [
    pytest.param({"success": True, "state_token": "tok-removed", "scene_fields": SCENE_FIELDS_BASE}, SCENE_FIELDS_BASE,
                 id="writes-base-fields"),
    pytest.param({"success": True, "state_token": "tok-removed"}, SCENE_FIELDS_APPLIED, id="no-fields-keeps-form"),
  ])
  def test_remove_applied_glb_writes_token_and_base_fields_or_keeps_form(self, remove_body, expected_fields):
    """Removing an applied GLB writes its token and scene fields to the form; absent fields keep the values."""
    responses = [
      _saved_model_get(),
      {"status": 200, "body": {"enabled": True, "preview_url": "/applied.png", "scene_fields": SCENE_FIELDS_APPLIED}},
      {"status": 200, "body": remove_body},
    ]
    res = _align(responses, [["toggleUse", True], ["remove"]])
    _assert_form_matches(res["sceneFormTrail"][1], SCENE_FIELDS_APPLIED)
    _assert_form_matches(res["sceneForm"], expected_fields)
    assert res["stateToken"] == "tok-removed"
    assert res["savedAnchor"] is None
    assert res["status"] == "3D model removed"

  def test_save_position_writes_moved_scene_fields_to_form(self):
    """Saving a moved anchor writes the server's recomputed scene fields into the form."""
    moved = {**SCENE_FIELDS_APPLIED, "translation_x": 20.0, "map_corners_lla": [[37.2, -122.2, 0.0]]}
    responses = [_saved_model_get(use_glb_map=True), {"status": 200, "body": {"scene_fields": moved}}]
    res = _align(responses, [["drag", [0, 0], [100, 100]], ["save"]])
    _assert_form_matches(res["sceneForm"], moved)
    assert res["status"] == "Position saved"

  def test_submit_during_position_save_is_prevented_and_posts_nothing(self):
    """Save Scene Updates is blocked while a position save is in flight and adds no form inputs."""
    res = _align(
      [_saved_model_get(), {"status": 200, "body": {}}],
      [["drag", [0, 0], [100, 100]], ["saveAndSubmit"]],
    )
    (submit,) = res["submits"]
    assert submit["prevented"] is True
    assert submit["status"] == "Wait for the 3D model change to finish, then save."
    assert res["formInputs"] == []
    assert [f["method"] for f in res["fetches"]] == ["GET", "PUT"]

  @pytest.mark.parametrize("deg, expected", [(-180.001, 179.999), (180, -180), (0, 0), (359, -1)])
  def test_wrap_degrees_180_normalizes_negative_remainders(self, deg, expected):
    """Longitudes wrap into [-180, 180) even when JS % keeps a negative sign."""
    res = run_js("helpers", {"fn": "wrapDegrees180", "args": [deg]})
    assert res["ok"] is True
    assert res["result"] == pytest.approx(expected, abs=1e-9)


def _px(value):
  """Numeric part of a CSS length such as '12.5px'."""
  return float(value.removesuffix("px"))


def _knob_xy(dial):
  """Knob position relative to the dial center in units of the ring radius, with y growing downward."""
  radius = _px(dial["width"]) / 2
  return (_px(dial["knobLeft"]) - radius) / radius, (_px(dial["knobTop"]) - radius) / radius


_STAGED = [_NO_SAVED, _preview_resp("tok1")]


@pytest.mark.usefixtures("node_runtime")
class TestOverlayOpacity:
  """The overlay always lets the map show through; only the map layer carries the alpha."""

  def test_staged_is_not_more_opaque_than_saved(self):
    """A proposal is no more opaque than a saved model, and neither is fully opaque."""
    staged = _align(_STAGED, [["upload"]])
    saved = _align([_saved_model_get()], [], geomapReady=True)
    assert [c[3] for c in staged["calls"] if c[0] == "setOverlay"] == [STAGED_OPACITY]
    assert [c[3] for c in saved["calls"] if c[0] == "setOverlay"] == [SAVED_OPACITY]
    assert MOVING_OPACITY < STAGED_OPACITY <= SAVED_OPACITY < 1

  @pytest.mark.parametrize("use_glb_map", [False, True], ids=["unapplied", "applied"])
  def test_saved_overlay_redraws_at_saved_opacity_and_preview(self, use_glb_map):
    """Toggling the GLB and cancelling a proposal both redraw the saved overlay at its resting opacity and preview."""
    responses = [
      _saved_model_get(use_glb_map=not use_glb_map),
      {"status": 200, "body": {"enabled": use_glb_map, "preview_url": "/saved.png"}},
      _preview_resp("tok1"),
    ]
    res = _align(responses, [["toggleUse", use_glb_map], ["upload"], ["cancel"]], geomapReady=True)
    assert [(c[1], c[3]) for c in res["calls"] if c[0] == "setOverlay"] == [
      ("/saved.png", SAVED_OPACITY),
      ("/saved.png", SAVED_OPACITY),
      ("/img.png", STAGED_OPACITY),
      ("/saved.png", SAVED_OPACITY),
    ]


@pytest.mark.usefixtures("node_runtime")
class TestRotationDial:
  """Rotation dial drawn over the overlay on the map."""

  @pytest.mark.parametrize("responses, steps, extra, trail", [
    pytest.param(_STAGED, [["upload"]], {}, [None, ""], id="staged-shows-dial"),
    pytest.param([_saved_model_get()], [], {}, [""], id="saved-shows-dial-on-load"),
    pytest.param([_saved_model_get(), {"status": 204, "body": {}}], [["remove"]], {}, ["", "none"],
                 id="remove-hides-dial"),
    pytest.param(_STAGED, [["upload"], ["cancel"]], {}, [None, "", "none"], id="cancel-unsaved-hides-dial"),
    pytest.param([_saved_model_get(), _preview_resp("tok1")], [["upload"], ["cancel"]], {}, ["", "", ""],
                 id="cancel-saved-keeps-dial"),
    pytest.param([_saved_model_get()], [["mapType", "map_upload"], ["mapType", "geospatial_map"]], {}, ["", "none", ""],
                 id="leaving-geospatial-hides-dial"),
    pytest.param([_saved_model_get()], [], {"mapType": "map_upload"}, [None], id="non-geospatial-has-no-dial"),
    pytest.param([_saved_model_get()], [], {"mapReady": False}, [None], id="no-dial-while-map-not-ready"),
    pytest.param(_STAGED, [["upload"], ["view", {"notReady": True}], ["view", {"notReady": False}]],
                 {"geomapReady": True}, [None, "", "none", ""], id="hidden-until-projection-ready-then-shown"),
  ])
  def test_dial_visibility_follows_the_model_and_map_state(self, responses, steps, extra, trail):
    """Dial shows for a staged or saved model on a ready geo map; removing, cancelling, or leaving geo hides it."""
    assert _align(responses, steps, **extra)["dialTrail"] == trail

  def test_dial_is_centred_on_the_anchor_and_follows_pan_and_zoom(self):
    """The dial is attached and centred on the overlay anchor, moves with pan, and stays centred when zoomed."""
    dial = _align(_STAGED, [["upload"]])["dial"]
    radius = _px(dial["width"]) / 2
    assert dial["attached"] is True
    assert (_px(dial["left"]), _px(dial["top"])) == pytest.approx((-radius, -radius))
    assert _px(dial["width"]) == _px(dial["height"])
    # the preview is about 54 px on its shorter side here, so the ring is 75% of that
    assert radius == pytest.approx(0.375 * 54.3, abs=0.5)
    assert radius < 30

    panned = _align(_STAGED, [["upload"], ["view", {"dx": 50, "dy": 20}]], geomapReady=True)["dial"]
    radius = _px(panned["width"]) / 2
    assert (_px(panned["left"]), _px(panned["top"])) == pytest.approx((50 - radius, 20 - radius))

    zoomed = _align(_STAGED, [["upload"], ["view", {"scale": 3}]], geomapReady=True)["dial"]
    assert 30 < _px(zoomed["width"]) / 2 < 70
    assert _px(zoomed["left"]) == pytest.approx(-_px(zoomed["width"]) / 2)

    far = _align(_STAGED, [["upload"], ["view", {"scale": 10, "dx": 300}]], geomapReady=True)["dial"]
    assert _px(far["width"]) == 140
    assert _px(far["left"]) == 230

    out = _align(_STAGED, [["upload"], ["view", {"scale": 0.5}]], geomapReady=True)["dial"]
    assert _px(out["width"]) == pytest.approx(_px(dial["width"]) / 2)

  @pytest.mark.parametrize("responses, steps", [
    pytest.param(_STAGED, [["upload"]], id="staged"),
    pytest.param([_saved_model_get()], [], id="saved"),
  ])
  def test_dial_is_shown_only_while_the_preview_is_hovered(self, responses, steps):
    """The dial stays hidden until the pointer is over the preview and hides again when the pointer leaves."""
    assert _align(responses, steps)["dial"]["active"] is False
    assert _align(responses, steps + [["hover", [0, 0]]])["dial"]["active"] is True
    off = _align(responses, steps + [["hover", [0, 0]], ["hover", [100000, 100000]]])
    assert off["dial"]["active"] is False
    left = _align(responses, steps + [["hover", [0, 0]], ["leave"]])
    assert left["dial"]["active"] is False

  def test_dial_stays_visible_while_rotating_even_if_the_pointer_leaves_the_preview(self):
    """Holding the knob keeps the dial shown, near or far from the preview; it fades once released away from it."""
    near = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [40, 0], {"hold": True}]])
    assert near["dialTrail"][-1] == ""
    held = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [4000, 0], {"hold": True}]])
    assert held["dial"]["active"] is True
    released = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [4000, 0]]])
    assert released["dial"]["active"] is False

  def test_dial_is_shown_while_the_knob_has_keyboard_focus(self):
    """Keyboard users can focus the hidden knob, which then shows the dial until focus leaves."""
    focused = _align(_STAGED, [["upload"], ["dialFocus"]])
    assert focused["dial"]["active"] is True
    blurred = _align(_STAGED, [["upload"], ["dialFocus"], ["dialBlur"]])
    assert blurred["dial"]["active"] is False

  def test_touch_press_on_the_preview_shows_the_dial_and_a_press_elsewhere_hides_it(self):
    """Without hover, pressing the preview counts as hovering it, and pressing outside it does not."""
    on = _align(_STAGED, [["upload"], ["press", [0, 0]], ["release"]])
    assert on["dial"]["active"] is True
    off = _align(_STAGED, [["upload"], ["press", [0, 0]], ["release"], ["press", [100000, 100000]], ["release"]])
    assert off["dial"]["active"] is False

  def test_subscribes_once_to_map_view_changes_even_after_provider_switch(self):
    """Each geomap-ready replaces the previous subscription instead of adding another."""
    res = _align(_STAGED, [["upload"], ["geomapReady"], ["geomapReady"]], geomapReady=True)
    assert res["viewSubscribers"] == 1

  def test_reattached_after_map_container_is_emptied(self):
    """Switching provider empties the map container; the dial is put back on the next geomap-ready."""
    res = _align(_STAGED, [["upload"], ["detachDial"], ["geomapReady"]])
    assert res["dial"]["attached"] is True

  @pytest.mark.parametrize("heading, expected_xy", [
    ("0", (0, -1)), ("90", (1, 0)), ("180", (0, 1)), ("270", (-1, 0)),
  ])
  def test_knob_sits_on_ring_at_heading(self, heading, expected_xy):
    """The knob is on the ring at the heading, measured clockwise from the north tick at the top."""
    res = _align(_STAGED, [["upload"], ["heading", heading]])
    x, y = _knob_xy(res["dial"])
    assert (x, y) == pytest.approx(expected_xy, abs=1e-6)
    assert res["dial"]["attrs"]["aria-valuenow"] == f"{float(heading):.1f}"

  def test_knob_is_an_accessible_slider(self):
    """The knob exposes slider semantics over 0 to 359.9."""
    attrs = _align(_STAGED, [["upload"]])["dial"]["attrs"]
    assert attrs["role"] == "slider"
    assert (attrs["aria-valuemin"], attrs["aria-valuemax"]) == ("0", "359.9")
    assert attrs["aria-label"]

  def test_drag_sets_heading_and_fades_overlay_until_release(self):
    """Dragging the knob north to east gives heading 90 and marks the model moved; the overlay fades while held."""
    res = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [40, 0]]])
    assert res["anchor"]["heading_deg"] == pytest.approx(90)
    assert res["dirty"] is True
    (event,) = res["dialEvents"]
    assert event == {"prevented": True, "stopped": True,
                     "opacityOnGrab": MOVING_OPACITY, "opacityOnMove": MOVING_OPACITY}
    assert res["dial"]["captured"] == 7
    assert _last_opacity(res) == STAGED_OPACITY
    held = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [40, 0], {"hold": True}]])
    assert _last_opacity(held) == MOVING_OPACITY
    released = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [40, 0], {"hold": True}], ["release"]])
    assert _last_opacity(released) == STAGED_OPACITY

  def test_drag_snaps_lightly_to_cardinals(self):
    """A drag within 5 degrees of east lands on 90; further away it is continuous."""
    near = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [40, 3]]])
    far = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [40, 10]]])
    assert near["anchor"]["heading_deg"] == pytest.approx(90)
    assert far["anchor"]["heading_deg"] == pytest.approx(104.04, abs=0.01)

  def test_shift_turns_snapping_off(self):
    """Without Shift 88 degrees snaps to 90 on the first move; with Shift it stays at 88."""
    steps = [["upload"], ["heading", "88"]]
    snapped = _align(_STAGED, steps + [["dialDrag", [40, 0], [40, 0]]])
    free = _align(_STAGED, steps + [["dialDrag", [40, 0], [40, 0], {"shift": True}]])
    assert snapped["anchor"]["heading_deg"] == pytest.approx(90)
    assert free["anchor"]["heading_deg"] == pytest.approx(88)

  def test_drag_through_north_wraps_and_fine_drag_clamps_to_359_9(self):
    """Dragging just left of north snaps to 0; the same move with Shift stays below 360 at 359.9."""
    snapped = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [-0.001, -40]]])
    fine = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], [-0.001, -40], {"shift": True}]])
    assert snapped["anchor"]["heading_deg"] == 0
    assert fine["anchor"]["heading_deg"] == 359.9

  def test_grab_does_not_jump_the_heading(self):
    """Grabbing the ring away from the knob keeps the heading until the pointer moves, then rotates from the grab."""
    still = _align(_STAGED, [["upload"], ["heading", "45"], ["dialDrag", [40, 0], [40, 0]]])
    assert still["anchor"]["heading_deg"] == pytest.approx(45)
    moved = _align(_STAGED, [["upload"], ["heading", "45"], ["dialDrag", [40, 0], [0, 40]]])
    assert moved["anchor"]["heading_deg"] == pytest.approx(135)

  def test_shift_can_be_pressed_and_released_mid_drag_without_a_jump(self):
    """Switching Shift during a drag continues from the current heading in both directions."""
    path = [[40, 0, False], [0, 40, True], [-40, 0, False]]
    res = _align(_STAGED, [["upload"], ["dialDrag", [0, -40], path]])
    # 0 -> 90 (normal), 90 -> 112.5 (a quarter of the next 90), 112.5 -> 202.5 (normal)
    assert res["anchor"]["heading_deg"] == pytest.approx(202.5)

  @pytest.mark.parametrize("responses, steps, resting", [
    (_STAGED, [["upload"]], STAGED_OPACITY),
    ([_saved_model_get()], [], SAVED_OPACITY),
  ], ids=["staged", "saved"])
  def test_press_or_drag_fades_overlay_and_hides_dial_until_release(self, responses, steps, resting):
    """Pressing or dragging the overlay fades it and hides the dial until release; a press off it changes neither."""
    held = _align(responses, steps + [["press", [0, 0]]])
    assert _last_opacity(held) == MOVING_OPACITY
    assert held["dialTrail"][-1] == "none"
    assert held["dirty"] is False
    released = _align(responses, steps + [["press", [0, 0]], ["release"]])
    assert _last_opacity(released) == resting
    assert released["dialTrail"][-2:] == ["none", ""]
    assert released["dirty"] is False
    dragged = _align(responses, steps + [["drag", [0, 0], [100, 100]]])
    assert _last_opacity(dragged) == resting
    assert dragged["dialTrail"][-1] == ""
    assert dragged["dirty"] is True
    outside = _align(responses, steps + [["press", [100000, 100000]]])
    assert not any(c[0] == "setOverlayOpacity" for c in outside["calls"])
    assert outside["dialTrail"][-1] == ""

  @pytest.mark.parametrize("step, event", [
    pytest.param(["mapPressOnDial", [0, 0]], {"prevented": False, "stopped": False}, id="map-press"),
    pytest.param(["dialLegacy", "mousedown"], {"stopped": True, "prevented": False}, id="mousedown"),
    pytest.param(["dialLegacy", "touchstart"], {"stopped": True, "prevented": False}, id="touchstart"),
  ])
  def test_dial_events_are_not_claimed_by_the_map_and_rotate_nothing(self, step, event):
    """A dial press is not claimed by the overlay drag; mouse or touch starts are stopped; none rotate the model."""
    res = _align(_STAGED, [["upload"], step])
    assert res["dialEvents"] == [event]
    assert res["dirty"] is False

  @pytest.mark.parametrize("key, shift, start, expected", [
    ("ArrowRight", False, "0", 1), ("ArrowUp", False, "10", 11),
    ("ArrowLeft", False, "10", 9), ("ArrowDown", False, "10", 9),
    ("ArrowRight", True, "0", 15), ("ArrowLeft", True, "10", 355),
    ("ArrowLeft", False, "0", 359),
    ("ArrowRight", False, "359.9", 0.9),
  ])
  def test_arrow_keys_step_heading_and_wrap(self, key, shift, start, expected):
    """Arrow keys step 1 degree (15 with Shift) and wrap around north."""
    res = _align(_STAGED, [["upload"], ["heading", start], ["dialKey", key, shift]])
    assert res["anchor"]["heading_deg"] == pytest.approx(expected)
    assert res["dialEvents"] == [{"prevented": True}]
    assert res["dial"]["attrs"]["aria-valuenow"] == f"{expected:.1f}"

  def test_other_keys_are_left_alone(self):
    """Keys other than the arrows are not captured by the dial."""
    res = _align(_STAGED, [["upload"], ["dialKey", "Tab"]])
    assert res["dialEvents"] == [{"prevented": False}]
    assert res["dirty"] is False

  def test_cancel_returns_to_saved_heading_and_knob(self):
    """Cancelling a replacement restores the saved heading and the knob that shows it."""
    anchor = {"lat": 37, "lng": -122, "heading_deg": 90}
    res = _align(
      [_saved_model_get(anchor=anchor), _preview_resp("tok1")],
      [["upload"], ["dialDrag", [40, 0], [0, 40]], ["cancel"]],
    )
    assert res["anchor"]["heading_deg"] == 90
    assert _knob_xy(res["dial"]) == pytest.approx((1, 0), abs=1e-6)
    assert res["dialTrail"][-1] == ""
    anchor = {"lat": 37, "lng": -122, "heading_deg": 45}
    res = _align([_saved_model_get(anchor=anchor), _preview_resp("tok1")], [["upload"], ["heading", "90"], ["cancel"]])
    assert res["cancelDisplay"] == "none"
    assert res["dial"]["attrs"]["aria-valuenow"] == "45.0"
    assert res["anchor"]["heading_deg"] == 45


def _assert_form_matches(form, scene_fields):
  """Every scene field returned by the server is written to its scene-edit input."""
  for name, value in scene_fields.items():
    actual = form[f"id_{name}"]
    if name == "map_corners_lla":
      assert (json.loads(actual) if actual else None) == value, name
    else:
      assert actual == (value if value is not None else ""), name


def test_template_row_has_picker_cancel_and_upload_limit_and_no_heading_controls():
  """Cancel follows the picker; both panels label the picker; the row gets the limits; no heading controls."""
  html = _SCENE_UPDATE_TEMPLATE.read_text()
  for removed in ("glbFrameLegend", "glbOpacity", "glbAccept", "glbHeadingRange",
                  "glbHeadingNumber", "glbReset", "glbAlignControls"):
    assert removed not in html
  assert html.index('id="glbFileInput"') < html.index('id="glbCancel"') < html.index('id="glbFootprint"')
  assert html.count('id="glbFileLabel"') == 2
  assert html.count('class="glb-file-input"') == 2
  assert html.count('id="glbFileInput"') == 2
  row = re.search(r'<div\s[^>]*id="glbAlignRow"[^>]*>', html).group(0)
  for attr in ("data-max-upload-bytes=", "data-max-layers=", "data-max-anchor-km="):
    assert attr in row


def _layer(layer_id, order, anchor=None):
  """One saved GLB layer as the list endpoint returns it."""
  return {
    "id": layer_id,
    "order": order,
    "enabled": False,
    "filename": f"{layer_id}.glb",
    "download_url": f"/media/{layer_id}.glb",
    "anchor": anchor or {"lat": 37, "lng": -122, "heading_deg": 0},
    "footprint_m": {"width": 100, "height": 60},
    "preview_url": f"/{layer_id}.png",
  }


def _layers_get(*layers, max_layers=2):
  """GLB list response holding the given layers under the given limit."""
  return {"status": 200, "body": {"max_layers": max_layers, "layers": list(layers)}}


@pytest.mark.usefixtures("node_runtime")
class TestMultipleLayers:
  """Panels per saved layer: the Add button, per-panel dirty flags, one save payload, and hit-testing."""

  @pytest.mark.parametrize("max_layers, layers, expected", [
    pytest.param(1, [], {"panelCount": 1, "addDisplay": "none"}, id="hidden-under-single-layer-limit"),
    pytest.param(3, [], {"panelCount": 1, "addDisplay": "", "addDisabled": False}, id="enabled-under-higher-limit"),
    pytest.param(2, [_layer("layer-1", 0), _layer("layer-2", 1)],
                 {"panelCount": 2, "addDisplay": "", "addDisabled": True}, id="disabled-at-the-limit"),
  ])
  def test_add_button_follows_the_layer_limit(self, max_layers, layers, expected):
    """Add hides at a one-layer limit, is enabled with room left, and disables once every allowed layer has a panel."""
    res = _align([_layers_get(*layers, max_layers=max_layers)], [], maxLayers=max_layers)
    assert {key: res[key] for key in expected} == expected

  def test_only_the_dirty_panel_is_saved_and_submit_clears_it(self):
    """Changing one layer marks only its panel dirty; Save posts a one-entry glb_changes array and clears the flags."""
    res = _align([_layers_get(_layer("layer-1", 0), _layer("layer-2", 1))], [["markDirty", 1]])
    assert res["panelDirty"] == [False, True]
    res = _align(
      [_layers_get(_layer("layer-1", 0), _layer("layer-2", 1))],
      [["markDirty", 1], ["submit"]],
    )
    assert res["submits"][0]["prevented"] is False
    assert res["glbChanges"] == [
      {"layer_id": "layer-2", "anchor": {"lat": 37, "lng": -122, "heading_deg": 0}},
    ]
    assert res["panelDirty"] == [False, False]


def _two_saved_layers():
  """Two saved layers; the second footprint sits about 1 km north, so the two map badges are apart."""
  return _layers_get(
    _layer("layer-1", 0),
    _layer("layer-2", 1, {"lat": 37.009, "lng": -122, "heading_deg": 0}),
  )


@pytest.mark.usefixtures("node_runtime")
class TestLayerLabels:
  """The picker status line, and layer numbers on the panel and at the NW corner on the map."""

  @pytest.mark.parametrize("responses, steps, status", [
    pytest.param([_NO_SAVED], [], "No file selected", id="empty-panel"),
    pytest.param(_STAGED, [["upload"]], "a.glb (not saved yet)", id="staged-names-the-file"),
    pytest.param([_layers_get(_layer("layer-1", 0), max_layers=1)], [], "", id="saved-layer-is-empty"),
    pytest.param(_STAGED, [["upload"], ["cancelClick"]], "No file selected", id="cancel-restores-prompt"),
  ])
  def test_status_line_describes_the_panel_file(self, responses, steps, status):
    """No file says so; a staged file is named until saved or cancelled; a saved layer's name lives in its block."""
    assert _align(responses, steps)["panelState"][0]["status"] == status

  def test_layer_id_is_shortened_with_full_id_in_title_and_empty_when_staged(self):
    """A saved layer shows the first 8 characters of its id, the full id in the title; a staged file has no id yet."""
    full_id = "3f2a9c1e-7b4d-4e8a-9c1f-0a1b2c3d4e5f"
    saved = _align([_layers_get(_layer(full_id, 0), max_layers=1)], [])["panelState"][0]
    assert (saved["layerId"], saved["layerIdTitle"]) == ("ID: 3f2a9c1e", full_id)
    staged = _align(_STAGED, [["upload"]])["panelState"][0]
    assert (staged["layerId"], staged["layerIdTitle"]) == ("", "")

  def test_single_layer_is_not_numbered(self):
    """With one layer there is no number on the panel or on the map."""
    res = _align([_layers_get(_layer("layer-1", 0), max_layers=1)], [])
    panel = res["panelState"][0]
    assert panel["badge"] == ""
    assert panel["badgeDisplay"] == "none"
    assert not panel["numbered"]
    assert panel["mapBadge"] is None

  def test_two_layers_are_numbered_in_draw_order(self):
    """Each layer shows its position in draw order on its panel and as a map badge at its NW corner."""
    res = _align([_two_saved_layers()], [])
    first, second = res["panelState"]
    assert (first["badge"], second["badge"]) == ("1", "2")
    assert (first["badgeLabel"], second["badgeLabel"]) == ("Model 1", "Model 2")
    assert first["numbered"] and second["numbered"]
    assert first["badgeDisplay"] == "" and second["badgeDisplay"] == ""
    assert (first["mapBadge"]["text"], second["mapBadge"]["text"]) == ("1", "2")
    assert second["mapBadge"]["label"] == "Model 2"
    assert second["mapBadge"]["display"] == ""
    assert second["mapBadge"]["attached"] is True

  def test_map_badge_sits_on_the_nw_corner_and_follows_the_view(self):
    """The map badge sits on each footprint's NW corner (index 3) and moves with it when the map is panned or zoomed."""
    before = _align([_two_saved_layers()], [], geomapReady=True)
    after = _align([_two_saved_layers()], [["view", {"scale": 2, "dx": 10, "dy": 5}]], geomapReady=True)
    for old, new in zip(before["panelState"], after["panelState"]):
      for panel in (old, new):
        assert panel["mapBadge"]["left"] == panel["nwPoint"]["left"]
        assert panel["mapBadge"]["top"] == panel["nwPoint"]["top"]
      assert new["mapBadge"]["left"] != old["mapBadge"]["left"]

  def test_map_badge_hidden_when_map_is_not_geospatial(self):
    """Off a geospatial map the map badge is hidden; the layer number on the panel still applies."""
    res = _align([_two_saved_layers()], [["mapType", "image_map"]])
    first, second = res["panelState"]
    assert second["mapBadge"]["display"] == "none"
    assert second["badge"] == "2"
    assert second["badgeLabel"] == "Model 2"

  def test_removing_a_layer_leaves_the_other_unnumbered(self):
    """Removing the first layer leaves one layer, which is no longer numbered."""
    res = _align([_two_saved_layers(), {"status": 200, "body": {}}], [["remove"]])
    first, second = res["panelState"]
    assert res["status"] == "3D model removed"
    assert (first["badge"], second["badge"]) == ("", "")
    assert not first["numbered"]
    assert first["layerId"] == "" and first["layerIdTitle"] == ""
    assert second["mapBadge"]["display"] == "none"

  def test_staged_layer_gets_the_next_number(self):
    """A layer staged after a saved one is Model 2 while staged, and its status names the file."""
    res = _align(
      [_layers_get(_layer("layer-1", 0), max_layers=2), _preview_resp("tok2")],
      [["addPanel"], ["stagePanel", 1, "b.glb"]],
    )
    saved, staged = res["panelState"]
    assert saved["badge"] == "1"
    assert staged["badge"] == "2"
    assert staged["badgeLabel"] == "Model 2"
    assert staged["status"] == "b.glb (not saved yet)"
    assert staged["mapBadge"]["text"] == "2"


@pytest.mark.usefixtures("node_runtime")
class TestPanelHits:
  """Map hit-testing returns the topmost layer panel under a point."""

  @pytest.mark.parametrize("layers, panel_count, hits", [
    ([_layer("layer-1", 0), _layer("layer-2", 1)], 2, [1, -1]),
    ([_layer("layer-1", 0)], 1, [0, -1]),
  ], ids=["later-overlapping-panel-wins", "single-layer-hit"])
  def test_topmost_panel_is_hit(self, layers, panel_count, hits):
    """Layers draw in panel order, so the later one is hit where footprints overlap; a point outside hits nothing."""
    res = run_js("panelHits", {"responses": [_layers_get(*layers)], "points": [[37, -122], [37.1, -122]]})
    assert res["ok"]
    assert res["panelCount"] == panel_count
    assert res["hits"] == hits
