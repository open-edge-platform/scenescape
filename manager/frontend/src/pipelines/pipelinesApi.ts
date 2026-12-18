// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { restJson } from "../lib/rest";

export type PipelineRow = {
  id: number;
  name: string;
  vippetPipelineId: string | null;
  pipeline: string;
};

export type PipelineLibrary = {
  enabled: boolean;
  disabledHint: string;
  pipelines: PipelineRow[];
  syncFilter: { tags: string; tagMatch: string };
};

export type SyncOutcome = {
  summary: string;
  skipped: string[];
  warnings: string[];
};

export const pipelineApi = {
  list: (token: string) =>
    restJson<PipelineLibrary>("GET", "/pipelines", token),
  create: (token: string, data: { name: string; pipeline: string }) =>
    restJson<PipelineRow>("POST", "/pipelines", token, data),
  update: (
    token: string,
    id: number,
    data: { name: string; pipeline: string },
  ) =>
    restJson<PipelineRow & { warnings: string[] }>(
      "PUT",
      `/pipelines/${id}`,
      token,
      data,
    ),
  remove: (token: string, id: number) =>
    restJson<{ warnings: string[] }>("DELETE", `/pipelines/${id}`, token),
  sync: (token: string, tags: string, tagMatch: string) =>
    restJson<SyncOutcome>("POST", "/pipelines/sync", token, {
      tags,
      tag_match: tagMatch,
    }),
};
