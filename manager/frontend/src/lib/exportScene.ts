// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { readAuthToken } from "./authToken";

type SceneExport = {
  uid: string;
  name: string;
  map?: string;
  children?: SceneExport[];
  map_file?: string;
};

type JSZipLike = {
  file: (name: string, data: Blob | string) => void;
  generateAsync: (opts: { type: "blob" }) => Promise<Blob>;
};

function jszipCtor(): (new () => JSZipLike) | null {
  const g = window as unknown as { JSZip?: new () => JSZipLike };
  return g.JSZip || null;
}

async function addSceneMaps(
  zip: JSZipLike,
  scene: SceneExport,
): Promise<void> {
  if (!scene.map) {
    throw new Error(`Missing map for scene ${scene.name}`);
  }
  const response = await fetch(scene.map);
  if (!response.ok) {
    throw new Error(`Failed to fetch map for scene ${scene.name}`);
  }
  const extension =
    new URL(scene.map, window.location.origin).pathname.split(".").pop() ||
    "png";
  scene.map_file = `${scene.uid}.${extension}`;
  zip.file(scene.map_file, await response.blob());
  for (const child of scene.children || []) {
    await addSceneMaps(zip, child);
  }
}

async function runExport(sceneId: string): Promise<void> {
  const token = readAuthToken();
  if (!token) {
    window.alert("Scene export failed: not signed in.");
    return;
  }
  const Zip = jszipCtor();
  if (!Zip) {
    window.alert("Scene export failed: JSZip is not loaded.");
    return;
  }
  const response = await fetch(
    `/api/v1/scene/${encodeURIComponent(sceneId)}/export`,
    {
      headers: { Authorization: `Token ${token}`, Accept: "application/json" },
    },
  );
  if (!response.ok) {
    throw new Error(`Failed to fetch scene (${response.status})`);
  }
  const scene = (await response.json()) as SceneExport;
  const zip = new Zip();
  await addSceneMaps(zip, scene);
  zip.file(`${scene.uid}.json`, JSON.stringify(scene, null, 2));
  const zipBlob = await zip.generateAsync({ type: "blob" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(zipBlob);
  link.download = `${scene.name}.zip`;
  link.click();
  URL.revokeObjectURL(link.href);
}

/** Bind #export-scene for React map pages (sscape.js not loaded). */
export function bindSceneExport(sceneId: string): () => void {
  const onClick = (ev: Event) => {
    const target = (ev.target as HTMLElement | null)?.closest("#export-scene");
    if (!target) {
      return;
    }
    ev.preventDefault();
    void runExport(sceneId).catch((error: Error) => {
      console.error("Error exporting scene:", error);
      window.alert(`Scene export failed: ${error.message || String(error)}`);
    });
  };
  document.addEventListener("click", onClick);
  return () => document.removeEventListener("click", onClick);
}
