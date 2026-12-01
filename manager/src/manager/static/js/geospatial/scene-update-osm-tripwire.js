// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * OSM tripwire generation for the Trips tab.
 *
 * Fetches tripwires along the shared boundaries between the selected OSM
 * categories via the scene's osm-tripwire-previews endpoint and draws them on
 * the main 2D canvas as "proposed" tripwires (dashed line, OSM badge).
 *
 * Proposals carry their category pair as the tripwire type, so they are grouped
 * (and colored) in the Trips tab like any other tripwire type. They are persisted
 * only through the standard "Save" flow (stringifyTripwires -> form submission),
 * like OSM ROIs.
 */

import {
  drawOsmTripwire,
  getTripwireSelectionBoundsMeters,
  clearTripwireSelectionArea,
} from "../sscape.js";
import { rotatePointAroundPivot } from "./scene-update-osm-roi.js";

function setStatus(statusDiv, alertClass, message) {
  const alert = document.createElement("div");
  alert.className = `alert ${alertClass}`;
  alert.textContent = message;
  statusDiv.replaceChildren(alert);
}

/**
 * Generate OSM tripwire previews and draw them on the main canvas.
 *
 * Called when user clicks "Suggest Tripwires with OSM" button.
 */
async function generateTripwiresFromOsm() {
  const statusDiv = document.getElementById("osmTripwireStatus");
  const sceneUID = document.getElementById("sceneUID");

  if (!statusDiv || !sceneUID || !sceneUID.value) {
    if (statusDiv) {
      setStatus(statusDiv, "alert-danger", "Scene ID not found");
    }
    return;
  }

  const types = Array.from(
    document.querySelectorAll(".osm-tripwire-type:checked"),
    (checkbox) => checkbox.value,
  );
  if (types.length < 2) {
    setStatus(statusDiv, "alert-warning", "Select at least two categories.");
    return;
  }

  setStatus(statusDiv, "alert-info", "Generating tripwire preview...");

  try {
    const csrfToken = document.querySelector("[name=csrfmiddlewaretoken]");
    if (!csrfToken) {
      throw new Error("CSRF token not found");
    }

    // If the user dragged out a Tripwires-tab selection area, ask the server to keep
    // only tripwires that at least partially overlap it. Known limitation: the box is in
    // the rotated canvas frame, the server matches un-rotated points (map_bearing != 0).
    const selectionBounds = getTripwireSelectionBoundsMeters();

    const previewResponse = await fetch(
      `/api/v1/scene/${encodeURIComponent(sceneUID.value)}/osm-tripwire-previews`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken.value,
        },
        body: JSON.stringify({
          types,
          ...(selectionBounds && { bounds: selectionBounds }),
        }),
      },
    );

    const previewResult = await previewResponse.json();
    if (!previewResponse.ok) {
      throw new Error(
        previewResult.error || `Preview failed (${previewResponse.status})`,
      );
    }

    const tripwires = previewResult.tripwires || [];
    if (tripwires.length === 0) {
      setStatus(
        statusDiv,
        "alert-warning",
        selectionBounds
          ? "No OSM tripwires found for the selected categories in the selected area."
          : "No OSM tripwires found for the selected categories.",
      );
      return;
    }

    const bearing = previewResult.bearing || 0;
    const pivot = previewResult.center || [0, 0];

    for (const tripwire of tripwires) {
      const points = tripwire.points.map((p) =>
        rotatePointAroundPivot(p, pivot, bearing),
      );
      drawOsmTripwire({ ...tripwire, points });
    }

    if (selectionBounds) {
      clearTripwireSelectionArea();
    }

    setStatus(
      statusDiv,
      "alert-success",
      `${tripwires.length} OSM tripwire(s) added. Review them, then save.`,
    );
  } catch (error) {
    console.error("Error generating OSM tripwires:", error);
    setStatus(statusDiv, "alert-danger", error.message);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const button = document.getElementById("generateTripwiresBtn");
  if (button) {
    button.addEventListener("click", generateTripwiresFromOsm);
  }
});
