// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { api, flattenRestErrorValue, type RestError } from "../lib/rest";
import { useAppToast } from "../components/ToastProvider";

type Props = {
  open: boolean;
  authToken: string;
  onClose: () => void;
  onImported: () => void;
};

type ImportSummary = {
  scene?: unknown;
  cameras?: unknown;
  tripwires?: unknown;
  regions?: unknown;
  sensors?: unknown;
  calibration_markers?: unknown;
  cameras_relinked?: Array<{ name?: string } | string> | null;
  cameras_created?: unknown;
  regions_created?: unknown;
  tripwires_created?: unknown;
  sensors_created?: unknown;
  calibration_markers_created?: unknown;
  warnings?: string[] | null;
};

function resourceNames(
  rows: Array<{ name?: string } | string> | null | undefined,
): string[] {
  if (!Array.isArray(rows)) {
    return [];
  }
  return rows
    .map((row) =>
      typeof row === "string"
        ? row
        : typeof row?.name === "string"
          ? row.name
          : "",
    )
    .filter(Boolean);
}

function formatImportFailure(err: RestError): string {
  if (err.body && typeof err.body === "object") {
    const parts = flattenRestErrorValue(err.body);
    if (parts.length) {
      return Array.from(new Set(parts)).join("; ");
    }
  }
  return err.message || "Import failed";
}

function formatImportNotes(summary: ImportSummary): string[] {
  const notes: string[] = [];
  const relinked = resourceNames(summary.cameras_relinked);
  if (relinked.length) {
    notes.push(`Relinked orphaned cameras: ${relinked.join(", ")}`);
  }
  if (Array.isArray(summary.warnings)) {
    for (const warning of summary.warnings) {
      if (typeof warning === "string" && warning.trim()) {
        notes.push(warning.trim());
      }
    }
  }
  return notes;
}

/** Import uses dialog chrome (upload), not a side drawer. */
export function SceneImportDialog({
  open,
  authToken,
  onClose,
  onImported,
}: Props) {
  const toast = useAppToast();
  const [file, setFile] = useState<File | null>(null);
  const [credentials, setCredentials] = useState<File | null>(null);
  const [reuseExisting, setReuseExisting] = useState(false);
  const [restoreIds, setRestoreIds] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notes, setNotes] = useState<string[]>([]);

  const submit = async () => {
    if (!file) {
      setError("Choose a scene zip file");
      return;
    }
    setBusy(true);
    setError(null);
    setNotes([]);
    const form = new FormData();
    form.append("zipFile", file);
    form.append("reuse_existing", String(reuseExisting));
    form.append("restore_ids", String(restoreIds));
    if (credentials) {
      form.append("remote_credentials", credentials);
    }
    try {
      const summary = (await api.importScene(
        authToken,
        form,
      )) as ImportSummary;
      const importNotes = formatImportNotes(summary);
      if (importNotes.length) {
        setNotes(importNotes);
        toast.show(importNotes[0], "ok");
      } else {
        toast.show("Scene imported", "ok");
      }
      onImported();
      onClose();
    } catch (err) {
      setError(formatImportFailure(err as RestError));
    } finally {
      setBusy(false);
    }
  };

  return (
    <ConfirmDialog
      open={open}
      title="Import scene"
      confirmLabel={busy ? "Importing…" : "Import"}
      cancelLabel="Cancel"
      danger={false}
      busy={busy}
      onConfirm={submit}
      onCancel={() => {
        if (!busy) {
          onClose();
        }
      }}
    >
      <p>Upload a SceneScape scene export (.zip).</p>
      <label className="ss-text-field-label" htmlFor="ss-scene-import-file">
        Scene archive
      </label>
      <input
        id="ss-scene-import-file"
        type="file"
        accept=".zip,application/zip"
        disabled={busy}
        onChange={(ev) => setFile(ev.target.files?.[0] || null)}
      />
      <div className="form-check mt-2">
        <input
          id="ss-scene-import-reuse"
          className="form-check-input"
          type="checkbox"
          checked={reuseExisting}
          disabled={busy}
          onChange={(ev) => setReuseExisting(ev.target.checked)}
        />
        <label className="form-check-label" htmlFor="ss-scene-import-reuse">
          Reuse existing scenes
        </label>
        <small className="form-text text-muted d-block">
          Keep existing resources and restore missing hierarchy links.
        </small>
      </div>
      <div className="form-check mt-2">
        <input
          id="ss-scene-import-restore-ids"
          className="form-check-input"
          type="checkbox"
          checked={restoreIds}
          disabled={busy}
          onChange={(ev) => setRestoreIds(ev.target.checked)}
        />
        <label
          className="form-check-label"
          htmlFor="ss-scene-import-restore-ids"
        >
          Restore original scene IDs
        </label>
        <small className="form-text text-muted d-block">
          Rejects UUID collisions; leave unchecked to create new IDs.
        </small>
      </div>
      <label
        className="ss-text-field-label mt-2"
        htmlFor="ss-scene-import-credentials"
      >
        Remote MQTT credentials (JSON)
      </label>
      <input
        id="ss-scene-import-credentials"
        type="file"
        accept=".json,application/json"
        disabled={busy}
        onChange={(ev) => setCredentials(ev.target.files?.[0] || null)}
      />
      <small className="form-text text-muted d-block">
        Required for remote children; keyed by remote scene UUID.
      </small>
      {error ? <p className="ss-confirm-error">{error}</p> : null}
      {notes.length
        ? notes.map((note) => (
            <p key={note} className="form-text text-muted">
              {note}
            </p>
          ))
        : null}
    </ConfirmDialog>
  );
}
