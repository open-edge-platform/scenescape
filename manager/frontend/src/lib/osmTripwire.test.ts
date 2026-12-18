// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";
import { restJson } from "./rest";
import { getCsrfToken } from "./session";
import { upsertTripMeta } from "../scene/map/geometryModel";
import {
  addOsmTripwirePreviews,
  fetchOsmTripwireCategories,
  suggestOsmTripwires,
} from "./osmTripwire";

vi.mock("./rest", () => ({ restJson: vi.fn() }));
vi.mock("./session", () => ({ getCsrfToken: vi.fn() }));
vi.mock("../scene/map/geometryModel", () => ({ upsertTripMeta: vi.fn() }));

const restJsonMock = vi.mocked(restJson);
const csrfMock = vi.mocked(getCsrfToken);
const upsertTripMock = vi.mocked(upsertTripMeta);
const dispatchMock = vi.fn();

const SMALL_BOX = { south: 45.0, west: 7.0, north: 45.02, east: 7.02 };
const OVERSIZE_BOX = { south: 45.0, west: 7.0, north: 45.1, east: 7.02 };
const TYPES = ["road", "pedestrian"];

beforeEach(() => {
  vi.stubGlobal("window", { dispatchEvent: dispatchMock });
  restJsonMock.mockReset();
  restJsonMock.mockResolvedValue({ tripwires: [] });
  csrfMock.mockReset();
  upsertTripMock.mockReset();
  dispatchMock.mockReset();
});

describe("fetchOsmTripwireCategories", () => {
  it("GETs the category list with the auth token", async () => {
    restJsonMock.mockResolvedValue({
      categories: [],
      way_types: [],
      limits: {},
    });

    await fetchOsmTripwireCategories("auth");

    expect(restJsonMock).toHaveBeenCalledWith(
      "GET",
      "/osm-tripwire-categories",
      "auth",
    );
  });
});

describe("suggestOsmTripwires", () => {
  it("rejects fewer than two categories locally without sending a request", async () => {
    const result = await suggestOsmTripwires("auth", "scene-1", ["road"], null);

    expect(result).toEqual({
      ok: false,
      message: "Select at least 2 categories.",
    });
    expect(restJsonMock).not.toHaveBeenCalled();
  });

  it("rejects an oversize bbox locally without sending a request", async () => {
    const result = await suggestOsmTripwires(
      "auth",
      "scene-1",
      TYPES,
      OVERSIZE_BOX,
    );

    expect(result.ok).toBe(false);
    expect(result.message).toContain("larger than");
    expect(restJsonMock).not.toHaveBeenCalled();
  });

  it("POSTs the types and bbox with the CSRF header", async () => {
    csrfMock.mockReturnValue("csrf-token");

    await suggestOsmTripwires("auth", "scene-1", TYPES, SMALL_BOX);

    expect(restJsonMock).toHaveBeenCalledWith(
      "POST",
      "/scene/scene-1/osm-tripwire-previews",
      "auth",
      {
        types: TYPES,
        bbox: { south: 45.0, west: 7.0, north: 45.02, east: 7.02 },
      },
      { "X-CSRFToken": "csrf-token" },
    );
  });

  it("sends only the types when no bbox is given", async () => {
    csrfMock.mockReturnValue("");

    await suggestOsmTripwires("auth", "scene-1", TYPES);

    expect(restJsonMock).toHaveBeenCalledWith(
      "POST",
      "/scene/scene-1/osm-tripwire-previews",
      "auth",
      { types: TYPES },
      {},
    );
  });

  it("reports the server message from a RestError-shaped rejection", async () => {
    restJsonMock.mockRejectedValue({
      status: 400,
      message: "types must list at least 2 distinct categories",
      body: {},
    });

    const result = await suggestOsmTripwires("auth", "scene-1", TYPES);

    expect(result).toEqual({
      ok: false,
      message: "types must list at least 2 distinct categories",
    });
  });

  it("falls back to a generic message when the rejection has no message", async () => {
    restJsonMock.mockRejectedValue(new Error(""));

    const result = await suggestOsmTripwires("auth", "scene-1", TYPES);

    expect(result).toEqual({
      ok: false,
      message: "OSM tripwire request failed.",
    });
  });

  it("reports no tripwires when the response is empty", async () => {
    restJsonMock.mockResolvedValue({ tripwires: [] });

    const result = await suggestOsmTripwires("auth", "scene-1", TYPES);

    expect(result).toEqual({ ok: true, message: "No OSM tripwires found." });
  });
});

describe("addOsmTripwirePreviews", () => {
  it("adds each preview as an OSM-derived tripwire with its group as type", () => {
    const count = addOsmTripwirePreviews({
      tripwires: [
        {
          uuid: "t-1",
          name: "Main St / Sidewalk",
          type: "Road -> Pedestrian",
          group: "Road -> Pedestrian",
          points: [
            [0, 0],
            [5, 0],
          ],
        },
      ],
    });

    expect(count).toBe(1);
    expect(upsertTripMock).toHaveBeenCalledWith("t-1", {
      title: "Main St / Sidewalk",
      points: [
        [0, 0],
        [5, 0],
      ],
      tripwire_type: "Road -> Pedestrian",
      osm_derived: true,
    });
    expect(dispatchMock).toHaveBeenCalledWith(
      expect.objectContaining({ type: "ss-trip-dirty" }),
    );
  });

  it("adds nothing and does not mark dirty when the response is empty", () => {
    const count = addOsmTripwirePreviews({ tripwires: [] });

    expect(count).toBe(0);
    expect(upsertTripMock).not.toHaveBeenCalled();
    expect(dispatchMock).not.toHaveBeenCalled();
  });
});
