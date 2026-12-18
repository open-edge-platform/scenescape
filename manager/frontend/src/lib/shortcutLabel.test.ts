// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from "vitest";
import { shortcutLabel } from "./shortcutLabel";

describe("shortcutLabel", () => {
  it("uses the command key on Apple platforms", () => {
    expect(shortcutLabel("MacIntel")).toBe("⌘O");
    expect(shortcutLabel("macOS")).toBe("⌘O");
    expect(shortcutLabel("iPhone")).toBe("⌘O");
  });

  it("uses Ctrl elsewhere", () => {
    expect(shortcutLabel("Win32")).toBe("Ctrl+O");
    expect(shortcutLabel("Linux x86_64")).toBe("Ctrl+O");
    expect(shortcutLabel("")).toBe("Ctrl+O");
  });
});
