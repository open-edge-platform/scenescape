// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

"use strict";

// Trips tab grouping of tripwire form rows by type, with per-group visibility and color.
// Mirrors roi-groups.js so tripwire types behave like ROI types. Boxes and their
// header/body reuse the roi-group-* styles; the controls use tripwire-group-* classes
// so the ROI change handlers never run for tripwires.

import { resolveUniqueGroupColor } from "/static/js/regions/roi-groups.js";

// Label shown for the group of tripwires with no type set
var UNCATEGORIZED_TRIPWIRE_TYPE_LABEL = "Uncategorized";
// Tripwire type-group keys the user has deselected (persists across regroupTripwireFields() re-renders)
var deselectedTripwireGroups = new Set();
// User-picked colors (group key -> "#rrggbb") that override the auto-assigned palette color.
// Keys are user-typed tripwire types, so the maps have no prototype.
var tripwireGroupColorOverrides = Object.create(null);
// Sticky auto-assigned colors (group key -> color), so each type keeps its look across re-renders.
var tripwireGroupAutoColors = Object.create(null);

var hooks = {
  onChange: function () {},
};

/** Register callbacks into sscape.js: re-serialize tripwires after a group change. */
function initTripwireGroups(options) {
  Object.assign(hooks, options);
}

/**
 * Organize tripwire form rows in #tripwire-fields into boxes keyed by their
 * .tripwire-type value. Moves existing rows (via detach/appendTo, no clone) so
 * jQuery data and handlers survive. No-op on the read-only (non-superuser)
 * form, which has no .tripwire-type inputs.
 */
function regroupTripwireFields() {
  var $container = $("#tripwire-fields");
  var $rows = $container.find(".form-tripwire");

  if ($rows.length === 0 || $rows.find(".tripwire-type").length === 0) {
    return;
  }

  var groupsByKey = Object.create(null);
  var orderedKeys = [];

  $rows.each(function () {
    var $row = $(this);
    var key = $row.find(".tripwire-type").val().trim();

    if (!groupsByKey[key]) {
      groupsByKey[key] = [];
      orderedKeys.push(key);
    }
    groupsByKey[key].push($row.detach());
  });

  orderedKeys.sort(function (a, b) {
    if (a === "") return 1;
    if (b === "") return -1;
    return a.localeCompare(b);
  });

  $container.find(".tripwire-group-box").remove();

  var usedColors = new Set();

  orderedKeys.forEach(function (key) {
    var rowsInGroup = groupsByKey[key];
    var selected = !deselectedTripwireGroups.has(key);
    var color = resolveUniqueGroupColor(
      key,
      usedColors,
      tripwireGroupColorOverrides,
      tripwireGroupAutoColors,
    );
    usedColors.add(color);

    var $box = $('<div class="roi-group-box tripwire-group-box"></div>')
      .data("group-key", key)
      .css("border-left-color", color);
    var $header = $('<div class="roi-group-header"></div>');
    var $toggle = $(
      '<input type="checkbox" class="tripwire-group-toggle" title="Show/hide this group on the map. Hidden OSM suggestions are not saved; saved tripwires are kept.">',
    ).prop("checked", selected);
    var $colorInput = $(
      '<input type="color" class="tripwire-group-color-input" title="Change this group\'s color">',
    ).val(color);
    var $typeInput = $(
      '<input type="text" class="tripwire-group-type-input" maxlength="150">',
    )
      .attr("placeholder", UNCATEGORIZED_TRIPWIRE_TYPE_LABEL)
      .val(key);
    var $count = $('<span class="roi-group-count"></span>').text(
      "(" + rowsInGroup.length + ")",
    );
    var $body = $('<div class="roi-group-body"></div>');

    rowsInGroup.forEach(function ($row) {
      $row.appendTo($body);
    });

    $header.append($toggle, $colorInput, $typeInput, $count);
    $box.append($header, $body);
    $container.append($box);

    applyTripwireGroupSelectionState($box, selected);
    applyTripwireGroupColor($box, color);
  });
}

/**
 * Show/hide a group's tripwires on the map and mark them (via SVG group .data())
 * so stringifyTripwires() excludes deselected OSM proposals from what gets saved.
 */
function applyTripwireGroupSelectionState($groupBox, selected) {
  $groupBox.find(".form-tripwire").each(function () {
    var $row = $(this);
    var svgGroup = Snap.select("#" + $row.attr("for"));

    $row.toggleClass("roi-row-deselected", !selected);
    if (svgGroup) {
      if (selected) {
        svgGroup.removeClass("roi-hidden");
      } else {
        svgGroup.addClass("roi-hidden");
      }
      svgGroup.data("deselected", !selected);
    }
  });
}

/**
 * Tint a group's on-map tripwires with its group color. The color is exposed as
 * the --tripwire-color CSS variable on each SVG group (see style.css).
 */
function applyTripwireGroupColor($groupBox, color) {
  $groupBox.find(".form-tripwire").each(function () {
    var svgGroup = Snap.select("#" + $(this).attr("for"));
    if (svgGroup) {
      svgGroup.node.style.setProperty("--tripwire-color", color);
    }
  });
}

// Toggle a whole group's selection: hides its tripwires on the map and excludes
// deselected OSM proposals from the next save, without removing their form rows.
$(document).on("change", ".tripwire-group-toggle", function () {
  var $box = $(this).closest(".tripwire-group-box");
  var key = $box.data("group-key");
  var selected = $(this).is(":checked");

  if (selected) {
    deselectedTripwireGroups.delete(key);
  } else {
    deselectedTripwireGroups.add(key);
  }
  applyTripwireGroupSelectionState($box, selected);
  hooks.onChange();
});

// Let the user override a group's color. Live-updates the box and map lines as
// the picker is dragged, without a full regroup/rebuild.
$(document).on("input", ".tripwire-group-color-input", function () {
  var $box = $(this).closest(".tripwire-group-box");
  var key = $box.data("group-key");
  var color = $(this).val();

  tripwireGroupColorOverrides[key] = color;
  $box.css("border-left-color", color);
  applyTripwireGroupColor($box, color);
});

// Renaming a group's type reassigns that type to every tripwire currently in it,
// then regroups so rows move into (or merge with) the matching box.
$(document).on("change", ".tripwire-group-type-input", function () {
  var $box = $(this).closest(".tripwire-group-box");
  var oldKey = $box.data("group-key");
  var newKey = $(this).val().trim();

  $box.find(".form-tripwire .tripwire-type").val(newKey);

  if (deselectedTripwireGroups.has(oldKey)) {
    deselectedTripwireGroups.delete(oldKey);
    deselectedTripwireGroups.add(newKey);
  }
  if (Object.hasOwn(tripwireGroupColorOverrides, oldKey)) {
    tripwireGroupColorOverrides[newKey] = tripwireGroupColorOverrides[oldKey];
    delete tripwireGroupColorOverrides[oldKey];
  }
  if (Object.hasOwn(tripwireGroupAutoColors, oldKey)) {
    tripwireGroupAutoColors[newKey] = tripwireGroupAutoColors[oldKey];
    delete tripwireGroupAutoColors[oldKey];
  }

  regroupTripwireFields();
  hooks.onChange();
});

// Editing a single tripwire's type moves it into the matching group.
$(document).on("change", "#tripwire-fields .tripwire-type", function () {
  regroupTripwireFields();
  hooks.onChange();
});

export { initTripwireGroups, regroupTripwireFields };
