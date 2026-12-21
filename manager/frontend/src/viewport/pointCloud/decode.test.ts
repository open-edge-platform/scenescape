// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import {
  MAX_POINT_CLOUD_POINTS,
  decodePointCloudMessage,
  decodePointCloudPayload,
  maxDecodedBytes,
  openCvToRigLocal,
} from "./decode";

function encodeFloats(values: number[]): string {
  const bytes = new Uint8Array(new Float32Array(values).buffer);
  let bin = "";
  for (const b of bytes) {
    bin += String.fromCharCode(b);
  }
  return btoa(bin);
}

describe("decodePointCloudPayload", () => {
  it("decodes stride-4 xyz + intensity", () => {
    const b64 = encodeFloats([1, 2, 3, 0.5, 4, 5, 6, 0.75]);
    const out = decodePointCloudPayload(b64, 2, 4);
    expect(out).not.toBeNull();
    expect(Array.from(out!.positions)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(Array.from(out!.intensities!)).toEqual([0.5, 0.75]);
  });

  it("decodes stride-3 without intensities", () => {
    const b64 = encodeFloats([1, 2, 3, 4, 5, 6]);
    const out = decodePointCloudPayload(b64, 2, 3);
    expect(Array.from(out!.positions)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(out!.intensities).toBeNull();
  });

  it("defaults to stride 4", () => {
    const out = decodePointCloudPayload(encodeFloats([1, 2, 3, 9]), 1);
    expect(Array.from(out!.intensities!)).toEqual([9]);
  });

  it("rejects unsupported strides", () => {
    const b64 = encodeFloats([1, 2, 3, 4, 5]);
    expect(decodePointCloudPayload(b64, 1, 5)).toBeNull();
    expect(decodePointCloudPayload(b64, 1, 2)).toBeNull();
  });

  it("rejects missing, empty, and non-string payloads", () => {
    expect(decodePointCloudPayload("", 1, 3)).toBeNull();
    expect(decodePointCloudPayload(null, 1, 3)).toBeNull();
    expect(decodePointCloudPayload(42, 1, 3)).toBeNull();
  });

  it("rejects non-positive or non-numeric counts", () => {
    const b64 = encodeFloats([1, 2, 3]);
    expect(decodePointCloudPayload(b64, 0, 3)).toBeNull();
    expect(decodePointCloudPayload(b64, -1, 3)).toBeNull();
    expect(decodePointCloudPayload(b64, "abc", 3)).toBeNull();
  });

  it("rejects invalid base64", () => {
    expect(decodePointCloudPayload("!!!not base64!!!", 1, 3)).toBeNull();
  });

  it("rejects byte lengths that are not float-aligned", () => {
    expect(decodePointCloudPayload(btoa("abcde"), 1, 3)).toBeNull();
  });

  it("clamps count to the decoded buffer", () => {
    const out = decodePointCloudPayload(encodeFloats([1, 2, 3]), 50, 3);
    expect(out!.positions.length).toBe(3);
  });

  it("returns null when the buffer holds less than one point", () => {
    expect(decodePointCloudPayload(encodeFloats([1, 2]), 1, 3)).toBeNull();
  });

  it("rejects payloads larger than the point cap", () => {
    expect(maxDecodedBytes(3)).toBe(MAX_POINT_CLOUD_POINTS * 12);
    const tooMany = new Array((MAX_POINT_CLOUD_POINTS + 1) * 3).fill(0);
    expect(decodePointCloudPayload(encodeFloats(tooMany), 1, 3)).toBeNull();
  });
});

describe("openCvToRigLocal", () => {
  it("flips y and z and drops non-finite points", () => {
    const frame = openCvToRigLocal({
      positions: new Float32Array([1, 2, 3, NaN, 0, 0, 4, -5, 6]),
      intensities: new Float32Array([0.1, 0.2, 0.3]),
    });
    expect(frame!.count).toBe(2);
    expect(Array.from(frame!.positions.subarray(0, 6))).toEqual([
      1, -2, -3, 4, 5, -6,
    ]);
    expect(frame!.intensities![0]).toBeCloseTo(0.1);
    expect(frame!.intensities![1]).toBeCloseTo(0.3);
  });

  it("returns null when every point is invalid", () => {
    expect(
      openCvToRigLocal({
        positions: new Float32Array([NaN, 0, 0]),
        intensities: null,
      }),
    ).toBeNull();
  });
});

describe("decodePointCloudMessage", () => {
  it("decodes a JSON message into a rig-local frame", () => {
    const frame = decodePointCloudMessage({
      points: encodeFloats([1, 2, 3, 0.5]),
      count: 1,
      stride: 4,
    });
    expect(frame!.count).toBe(1);
    expect(Array.from(frame!.positions)).toEqual([1, -2, -3]);
    expect(Array.from(frame!.intensities!)).toEqual([0.5]);
  });

  it("treats a missing stride as 4", () => {
    const frame = decodePointCloudMessage({
      points: encodeFloats([1, 2, 3, 0.5]),
      count: 1,
    });
    expect(frame!.intensities).not.toBeNull();
  });

  it("rejects malformed messages", () => {
    expect(decodePointCloudMessage(null)).toBeNull();
    expect(decodePointCloudMessage("text")).toBeNull();
    expect(decodePointCloudMessage({ count: 1 })).toBeNull();
    expect(
      decodePointCloudMessage({ points: encodeFloats([1, 2, 3]), count: 0 }),
    ).toBeNull();
    expect(
      decodePointCloudMessage({
        points: encodeFloats([1, 2, 3]),
        count: 1,
        stride: 6,
      }),
    ).toBeNull();
  });
});
