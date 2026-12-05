// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { cameraIdError, sceneNameError } from "./validators";

describe("sceneNameError", () => {
  it("accepts names the server accepts", () => {
    for (const name of ["Retail 1", "lab_a-2.v3", "Café"]) {
      expect(sceneNameError(name)).toBeNull();
    }
  });

  it("rejects unsafe names", () => {
    for (const name of ["", "..", ".hidden", "a..b", "scene/name", "../x"]) {
      expect(sceneNameError(name)).not.toBeNull();
    }
  });
});

describe("cameraIdError", () => {
  it("accepts a plain id", () => {
    expect(cameraIdError("cam-1")).toBeNull();
  });

  it("rejects ids that are not one MQTT topic level or are too long", () => {
    for (const id of ["", "a/b", "a+b", "a#b", "x".repeat(21)]) {
      expect(cameraIdError(id)).not.toBeNull();
    }
  });
});
