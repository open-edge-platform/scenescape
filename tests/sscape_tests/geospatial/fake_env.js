// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/* Fakes and source loading shared by the geospatial JS harnesses. */
/* global require, module, process, console, __dirname */

"use strict";

const vm = require("vm");
const fs = require("fs");
const path = require("path");

const GEO_JS_DIR = path.join(
  __dirname,
  "../../../manager/src/manager/static/js/geospatial",
);

const NON_FINITE = { NaN: NaN, Infinity: Infinity };

// JSON has no NaN/Infinity literals, so the harnesses receive them as strings.
function numOrNaN(x) {
  return typeof x === "string" && Object.hasOwn(NON_FINITE, x)
    ? NON_FINITE[x]
    : x;
}

class FakeEl {
  constructor() {
    this.style = {};
    this.value = "";
    this.children = [];
    this._text = "";
    this.disabled = false;
    this.dataset = {};
    this.files = [];
    this.listeners = {};
    this.attrs = {};
    this.parentNode = null;
    this.captured = null;
    const classes = new Set();
    this.classList = {
      toggle: (name, force) => {
        if (force) classes.add(name);
        else classes.delete(name);
      },
      contains: (name) => classes.has(name),
    };
  }

  setAttribute(name, value) {
    this.attrs[name] = String(value);
  }

  getAttribute(name) {
    return this.attrs[name] ?? null;
  }

  contains(el) {
    return el === this || this.children.some((c) => c.contains(el));
  }

  setPointerCapture(id) {
    this.captured = id;
  }

  get textContent() {
    return this._text + this.children.map((c) => c.textContent).join("");
  }

  set textContent(v) {
    this._text = String(v);
    this.children = [];
  }

  appendChild(el) {
    el.parent = this;
    el.parentNode = this;
    this.children.push(el);
    return el;
  }

  replaceChildren(...els) {
    this.children = [];
    els.forEach((el) => this.appendChild(el));
  }

  addEventListener(type, fn) {
    if (!this.listeners[type]) this.listeners[type] = [];
    this.listeners[type].push(fn);
  }

  fire(type, ev) {
    if (this.listeners[type])
      for (const fn of this.listeners[type]) fn.call(this, ev);
  }

  remove() {
    if (this.parent)
      this.parent.children = this.parent.children.filter((c) => c !== this);
  }

  getBoundingClientRect() {
    return { left: 0, top: 0 };
  }

  querySelectorAll() {
    return [];
  }

  cloneNode() {
    return new FakeEl();
  }
}

class FakeForm extends FakeEl {
  querySelector(sel) {
    const name = sel.match(/name="([^"]+)"/)?.[1];
    return this.children.find((c) => c.name === name) ?? null;
  }
}

class FakeFormData {
  constructor() {
    this.entries = [];
  }

  append(k, v) {
    this.entries.push([k, v]);
  }
}

// Fetch response for a scripted reply; json() rejects when nonJson is set.
function fakeResponse(resp) {
  return {
    ok: resp.status < 400,
    status: resp.status,
    json: async () => {
      if (resp.nonJson) throw new SyntaxError("Unexpected token <");
      return resp.body;
    },
  };
}

// Runs files (relative to static/js/geospatial), then tail, in one vm context.
function loadSources(sandbox, files, tail = "") {
  const ctx = vm.createContext(sandbox);
  ctx.globalThis = ctx;
  for (const file of files) {
    const src = fs.readFileSync(path.join(GEO_JS_DIR, file), "utf8");
    vm.runInContext(src, ctx);
  }
  if (tail) vm.runInContext(tail, ctx);
  return ctx;
}

// Serves {scenario, args} from stdin and prints the JSON result or the error.
function serveScenarios(scenarios, describeError = (e) => e.message) {
  let input = "";
  process.stdin.on("data", (d) => (input += d));
  process.stdin.on("end", async () => {
    try {
      const { scenario, args } = JSON.parse(input);
      const handler = scenarios[scenario];
      if (!handler) throw new Error(`Unknown scenario: ${scenario}`);
      console.log(JSON.stringify(await handler(args)));
    } catch (e) {
      console.log(JSON.stringify({ ok: false, error: describeError(e) }));
    }
  });
}

module.exports = {
  FakeEl,
  FakeForm,
  FakeFormData,
  fakeResponse,
  loadSources,
  numOrNaN,
  serveScenarios,
};
