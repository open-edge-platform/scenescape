// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/* Test harness for requestJson/getCsrfToken from js/request.js */

"use strict";

const fs = require("fs");
const { FakeFormData, fakeResponse, loadSources } = require("./fake_env.js");

const input = JSON.parse(fs.readFileSync(0, "utf-8"));

const sent = [];
const sandbox = {
  document: {
    querySelector: () => (input.csrf == null ? null : { value: input.csrf }),
  },
  FormData: FakeFormData,
  fetch: async (url, init) => {
    sent.push({
      url,
      method: init.method,
      headers: init.headers,
      body:
        init.body instanceof FakeFormData
          ? "<FormData>"
          : init.body === undefined
            ? null
            : init.body,
    });
    const resp = input.response;
    return fakeResponse(resp);
  },
};
const ctx = loadSources(sandbox, ["../request.js"]);

const options = { ...(input.options || {}) };
if (options.body === "<FormData>") options.body = new FakeFormData();
const template = options.errorMessageTemplate;
delete options.errorMessageTemplate;
if (template) {
  options.errorMessage = (status) => template.replace("{status}", status);
}

(async () => {
  const out = {};
  try {
    out.result = await ctx.requestJson(input.url, options);
  } catch (error) {
    out.error = {
      message: error.message,
      status: error.status ?? null,
      data: error.data ?? null,
    };
  }
  out.sent = sent;
  process.stdout.write(JSON.stringify(out));
})();
