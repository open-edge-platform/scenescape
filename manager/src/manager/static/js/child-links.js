// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

function csrfToken() {
  const field = document.querySelector("[name=csrfmiddlewaretoken]");
  return field ? field.value : "";
}

function showErrors(list, messages) {
  if (!list) {
    return;
  }
  list.replaceChildren(
    ...messages.map((text) => {
      const item = document.createElement("li");
      item.textContent = text;
      return item;
    }),
  );
  list.hidden = messages.length === 0;
}

function errorsFrom(payload, status) {
  if (Array.isArray(payload.errors)) {
    return payload.errors.map((entry) => entry.error);
  }
  if (typeof payload.error === "string") {
    return [payload.error];
  }
  if (payload.error && typeof payload.error === "object") {
    return Object.entries(payload.error).map(
      ([field, detail]) => `${field}: ${[].concat(detail).join(" ")}`,
    );
  }
  return [`Request failed (${status})`];
}

async function postJson(url, body) {
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": csrfToken(),
    },
    body: JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  return { ok: response.ok, status: response.status, payload };
}

async function markStalePlacements(sceneId) {
  const response = await fetch(`/api/v1/scene/${sceneId}/child-links`);
  if (!response.ok) {
    return [];
  }
  const { results } = await response.json();
  const staleIds = results
    .filter((entry) => entry.stale)
    .map((entry) => entry.child);
  for (const childId of staleIds) {
    const card = document.querySelector(
      `[data-child-id="${CSS.escape(childId)}"]`,
    );
    const badge = card ? card.querySelector(".child-stale") : null;
    if (badge) {
      badge.hidden = false;
    }
  }
  return staleIds;
}

async function attachSelected(sceneId, errors) {
  const select = document.getElementById("bulk_attach_select");
  const children = [...select.selectedOptions].map((option) => ({
    child: option.value,
  }));
  if (children.length === 0) {
    showErrors(errors, ["Select at least one scene."]);
    return;
  }
  const result = await postJson(`/api/v1/scene/${sceneId}/child-links`, {
    children,
  });
  if (!result.ok) {
    showErrors(errors, errorsFrom(result.payload, result.status));
    return;
  }
  window.location.reload();
}

async function placeChild(sceneId, errors, area) {
  if (!area) {
    showErrors(errors, ["Drag a rectangle on the map first."]);
    return;
  }
  const result = await postJson(`/api/v1/scene/${sceneId}/child-links/placed`, {
    name: document.getElementById("placed_child_name").value,
    x: area.minX,
    y: area.minY,
    width: area.maxX - area.minX,
    height: area.maxY - area.minY,
  });
  if (!result.ok) {
    showErrors(errors, errorsFrom(result.payload, result.status));
    return;
  }
  window.location.reload();
}

async function recomputeStale(sceneId, staleIds, errors) {
  const children = staleIds.map((child) => ({ child }));
  const result = await postJson(`/api/v1/scene/${sceneId}/child-links`, {
    children,
  });
  if (!result.ok) {
    showErrors(errors, errorsFrom(result.payload, result.status));
    return;
  }
  window.location.reload();
}

function bindClick(id, handler) {
  const button = document.getElementById(id);
  if (button) {
    button.addEventListener("click", handler);
  }
}

export function setupChildLinks({ startPlacing, cancelPlacing, placedArea }) {
  const list = document.getElementById("childrenlist");
  if (!list || !list.dataset.sceneId) {
    return;
  }
  const sceneId = list.dataset.sceneId;
  const attachErrors = document.getElementById("bulk_attach_errors");
  const placedErrors = document.getElementById("placed_child_errors");
  const recomputeErrors = document.getElementById("child_links_errors");
  let staleIds = [];

  markStalePlacements(sceneId)
    .then((ids) => {
      staleIds = ids;
      const recompute = document.getElementById("recompute_placements");
      if (recompute && ids.length > 0) {
        recompute.hidden = false;
      }
    })
    .catch(() =>
      showErrors(recomputeErrors, ["Could not load placement status."]),
    );

  bindClick("bulk_attach_submit", () => attachSelected(sceneId, attachErrors));
  bindClick("placed_child_open", startPlacing);
  bindClick("placed_child_cancel", cancelPlacing);
  bindClick("placed_child_submit", () =>
    placeChild(sceneId, placedErrors, placedArea()),
  );
  bindClick("recompute_placements", () =>
    recomputeStale(sceneId, staleIds, recomputeErrors),
  );
}
