// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ToastProvider } from "./components/ToastProvider";
import { loadUiBootstrap } from "./lib/uiBootstrap";
import { PipelinesApp } from "./pipelines/PipelinesApp";
import "./tokens/tokens.css";

type Bootstrap = { authToken: string; isSuperuser?: boolean };

async function main(): Promise<void> {
  const bootstrap = await loadUiBootstrap<Bootstrap>(
    "ss-pipelines-bootstrap",
    "pipelines",
  );
  const rootEl = document.getElementById("ss-pipelines-root");
  if (!bootstrap || !rootEl) {
    return;
  }
  createRoot(rootEl).render(
    <StrictMode>
      <ToastProvider>
        <PipelinesApp
          authToken={bootstrap.authToken}
          isSuperuser={Boolean(bootstrap.isSuperuser)}
        />
      </ToastProvider>
    </StrictMode>,
  );
}

void main();
