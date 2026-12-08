// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { beforeEach, describe, expect, it, vi } from "vitest";
import { restJson } from "./rest";
import { getCsrfToken } from "./session";
import {
  fetchOsmRoiPreviews,
  rotatePointAroundPivot,
  suggestOsmRois,
} from "./osmRoi";

vi.mock("./rest", () => ({ restJson: vi.fn() }));
vi.mock("./session", () => ({ getCsrfToken: vi.fn() }));
vi.mock("../scene/map/geometryModel", () => ({ upsertRoiMeta: vi.fn() }));

const restJsonMock = vi.mocked(restJson);
const csrfMock = vi.mocked(getCsrfToken);

const SMALL_BOX = { south: 45.0, west: 7.0, north: 45.02, east: 7.02 };
const OVERSIZE_BOX = { south: 45.0, west: 7.0, north: 45.1, east: 7.02 };

describe("rotatePointAroundPivot", () => {
  it("returns the point unchanged without a bearing", () => {
    expect(rotatePointAroundPivot([3, 4], [1, 1], 0)).toEqual([3, 4]);
  });

  it("rotates a quarter turn around the pivot", () => {
    const [x, y] = rotatePointAroundPivot([2, 1], [1, 1], 90);
    expect(x).toBeCloseTo(1);
    expect(y).toBeCloseTo(2);
  });
});

describe("fetchOsmRoiPreviews", () => {
  beforeEach(() => {
    restJsonMock.mockReset();
    restJsonMock.mockResolvedValue({ rois: [] });
    csrfMock.mockReset();
  });

  it("sends the bbox as south/west/north/east with the CSRF header", async () => {
    csrfMock.mockReturnValue("csrf-token");

    await fetchOsmRoiPreviews("auth", "scene-1", SMALL_BOX);

    expect(restJsonMock).toHaveBeenCalledWith(
      "POST",
      "/scene/scene-1/osm-roi-previews",
      "auth",
      { bbox: { south: 45.0, west: 7.0, north: 45.02, east: 7.02 } },
      { "X-CSRFToken": "csrf-token" },
    );
  });

  it("sends an empty body when no bbox is given", async () => {
    csrfMock.mockReturnValue("");

    await fetchOsmRoiPreviews("auth", "scene-1");

    expect(restJsonMock).toHaveBeenCalledWith(
      "POST",
      "/scene/scene-1/osm-roi-previews",
      "auth",
      {},
      {},
    );
  });
});

describe("suggestOsmRois", () => {
  beforeEach(() => {
    restJsonMock.mockReset();
    restJsonMock.mockResolvedValue({ rois: [] });
    csrfMock.mockReset();
  });

  it("rejects an oversize bbox locally without sending a request", async () => {
    const result = await suggestOsmRois("auth", "scene-1", OVERSIZE_BOX);

    expect(result.ok).toBe(false);
    expect(result.message).toContain("larger than");
    expect(restJsonMock).not.toHaveBeenCalled();
  });

  it("reports the server message from a RestError-shaped rejection", async () => {
    restJsonMock.mockRejectedValue({
      status: 400,
      message: "bbox span exceeds 0.05 degrees",
      body: {},
    });

    const result = await suggestOsmRois("auth", "scene-1", SMALL_BOX);

    expect(result).toEqual({
      ok: false,
      message: "bbox span exceeds 0.05 degrees",
    });
  });

  it("falls back to a generic message when the rejection has no message", async () => {
    restJsonMock.mockRejectedValue(new Error(""));

    const result = await suggestOsmRois("auth", "scene-1");

    expect(result).toEqual({ ok: false, message: "OSM ROI request failed." });
  });

  it("reports no ROIs when the response is empty", async () => {
    restJsonMock.mockResolvedValue({ rois: [] });

    const result = await suggestOsmRois("auth", "scene-1", SMALL_BOX);

    expect(result).toEqual({ ok: true, message: "No OSM ROIs found." });
  });
});
