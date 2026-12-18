// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { PageHeader } from "../components/PageHeader";
import { Button } from "../components/Button";
import { Drawer } from "../components/Drawer";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { TextField } from "../components/TextField";
import { FormShell } from "../components/FormShell";
import { useFormDirty } from "../components/useFormDirty";
import { useAppToast } from "../components/ToastProvider";
import type { RestError } from "../lib/rest";
import {
  pipelineApi,
  type PipelineLibrary,
  type PipelineRow,
} from "./pipelinesApi";
import "./PipelinesApp.css";

type Props = { authToken: string; isSuperuser: boolean };

type Editing = { mode: "create" } | { mode: "edit"; row: PipelineRow } | null;

function fieldErrors(err: unknown): string {
  const re = err as RestError;
  const body = re.body as Record<string, unknown> | undefined;
  if (body && typeof body === "object" && typeof body.error === "string") {
    return body.error;
  }
  return re.message || "Request failed";
}

export function PipelinesApp({ authToken, isSuperuser }: Props) {
  const toast = useAppToast();
  const [library, setLibrary] = useState<PipelineLibrary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tags, setTags] = useState("");
  const [tagMatch, setTagMatch] = useState("any");
  const [syncing, setSyncing] = useState(false);
  const [editing, setEditing] = useState<Editing>(null);
  const [name, setName] = useState("");
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<PipelineRow | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const { dirty, markDirty, resetDirty } = useFormDirty(Boolean(editing));

  const reload = useCallback(async () => {
    try {
      const lib = await pipelineApi.list(authToken);
      setLibrary(lib);
      setTags(lib.syncFilter?.tags ?? "");
      setTagMatch(lib.syncFilter?.tagMatch ?? "any");
      setError(null);
    } catch (err) {
      setError(fieldErrors(err));
    }
  }, [authToken]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const enabled = Boolean(library?.enabled);
  const hint = library?.disabledHint || "";

  const openEditor = (target: Editing) => {
    setEditing(target);
    setName(target?.mode === "edit" ? target.row.name : "");
    setText(target?.mode === "edit" ? target.row.pipeline : "");
    setFormError(null);
    resetDirty();
  };

  const save = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!editing) {
      return;
    }
    setSaving(true);
    setFormError(null);
    try {
      const data = { name: name.trim(), pipeline: text };
      if (editing.mode === "create") {
        await pipelineApi.create(authToken, data);
        toast.show("Pipeline created", "ok");
      } else {
        const result = await pipelineApi.update(
          authToken,
          editing.row.id,
          data,
        );
        toast.show("Pipeline updated", "ok");
        result.warnings.forEach((w) => toast.show(w, "info"));
      }
      resetDirty();
      setEditing(null);
      await reload();
    } catch (err) {
      const body = (err as RestError).body as
        Record<string, string[]> | undefined;
      const parts =
        body && typeof body === "object"
          ? Object.entries(body)
              .filter(([, v]) => Array.isArray(v))
              .map(([k, v]) => `${k}: ${v[0]}`)
          : [];
      setFormError(parts.length ? parts.join("; ") : fieldErrors(err));
    } finally {
      setSaving(false);
    }
  };

  const sync = async () => {
    setSyncing(true);
    try {
      const out = await pipelineApi.sync(authToken, tags, tagMatch);
      toast.show(out.summary, "ok");
      if (out.skipped.length) {
        toast.show(`Skipped: ${out.skipped.join("; ")}`, "info");
      }
      out.warnings.forEach((w) => toast.show(w, "info"));
      await reload();
    } catch (err) {
      toast.show(fieldErrors(err), "bad");
    } finally {
      setSyncing(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleting) {
      return;
    }
    setDeleteBusy(true);
    try {
      const out = await pipelineApi.remove(authToken, deleting.id);
      toast.show("Pipeline deleted", "ok");
      out.warnings.forEach((w) => toast.show(w, "info"));
      setDeleting(null);
      await reload();
    } catch (err) {
      toast.show(fieldErrors(err), "bad");
    } finally {
      setDeleteBusy(false);
    }
  };

  const actions = isSuperuser ? (
    <Button
      variant="primary"
      id="pipeline-create"
      disabled={!enabled}
      title={enabled ? "Create a pipeline" : hint}
      onClick={() => openEditor({ mode: "create" })}
    >
      + New Pipeline
    </Button>
  ) : null;

  return (
    <div className="ss-admin-list hide-fullscreen">
      <PageHeader
        title="Pipelines"
        breadcrumbs={[{ label: "Pipelines" }]}
        actions={actions}
      />
      <p className="ss-pipelines-note">
        Pipelines imported from ViPPET are refreshed by &ldquo;Sync with
        ViPPET&rdquo;. Selecting a pipeline on a camera starts it on DL Streamer
        Pipeline Server.
      </p>
      {library && !enabled ? (
        <p className="ss-pipelines-note" id="mlops-flow-disabled-note">
          The MLOps Flow is disabled; pipelines are shown read-only. {hint}
        </p>
      ) : null}
      {error ? <p className="ss-table-empty">{error}</p> : null}
      <div
        className="ss-pipelines-toolbar"
        id="pipeline-actions"
        title={enabled ? undefined : hint}
      >
        <div className="ss-pipelines-sync">
          <input
            type="text"
            className="form-control form-control-sm"
            aria-label="Filter ViPPET pipelines by tags (comma-separated)"
            placeholder="Filter by tags, e.g. Scenescape, Retail"
            maxLength={2000}
            value={tags}
            disabled={!enabled || syncing}
            onChange={(ev) => setTags(ev.target.value)}
          />
          {["any", "all"].map((value) => (
            <div key={value} className="form-check form-check-inline m-0">
              <input
                id={`pipeline-tag-match-${value}`}
                type="radio"
                className="form-check-input"
                name="pipeline-tag-match"
                value={value}
                checked={tagMatch === value}
                disabled={!enabled || syncing}
                onChange={() => setTagMatch(value)}
              />
              <label
                className="form-check-label"
                htmlFor={`pipeline-tag-match-${value}`}
              >
                {value === "any" ? "Any" : "All"}
              </label>
            </div>
          ))}
          <Button
            id="pipeline-sync"
            disabled={!enabled || syncing}
            onClick={() => void sync()}
          >
            {syncing ? "Syncing…" : "Sync with ViPPET"}
          </Button>
        </div>
      </div>
      <div className="ss-table-card ss-admin-table-card">
        {library && library.pipelines.length === 0 ? (
          <p className="ss-table-empty">No pipelines have been created.</p>
        ) : (
          <table className="table ss-admin-table pipeline-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>ViPPET pipeline / variant ID</th>
                <th>Pipeline string</th>
                {isSuperuser ? <th>Actions</th> : null}
              </tr>
            </thead>
            <tbody>
              {(library?.pipelines ?? []).map((row) => (
                <tr key={row.id}>
                  <td>{row.name}</td>
                  <td className="text-muted">
                    {row.vippetPipelineId ?? "Not assigned"}
                  </td>
                  <td>
                    <pre
                      className="ss-pipeline-string"
                      tabIndex={0}
                      aria-label={`Pipeline string of ${row.name}`}
                    >
                      {row.pipeline}
                    </pre>
                  </td>
                  {isSuperuser ? (
                    <td>
                      <div className="ss-table-actions">
                        <button
                          type="button"
                          className="ss-table-action is-icon"
                          aria-label={`Update ${row.name}`}
                          title={enabled ? "Update" : hint}
                          disabled={!enabled}
                          onClick={() => openEditor({ mode: "edit", row })}
                        >
                          <i className="bi bi-wrench" aria-hidden="true" />
                        </button>
                        <button
                          type="button"
                          className="ss-table-action is-icon is-danger"
                          aria-label={`Delete ${row.name}`}
                          title={enabled ? "Delete" : hint}
                          disabled={!enabled}
                          onClick={() => setDeleting(row)}
                        >
                          <i className="bi bi-trash" aria-hidden="true" />
                        </button>
                      </div>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <Drawer
        open={Boolean(editing)}
        title={editing?.mode === "edit" ? "Update pipeline" : "New pipeline"}
        wide
        dirty={dirty}
        onClose={() => setEditing(null)}
        actions={
          <Button
            variant="primary"
            type="submit"
            form="ss-pipeline-form"
            disabled={saving || !dirty}
          >
            {saving ? "Saving…" : "Save"}
          </Button>
        }
      >
        <FormShell
          id="ss-pipeline-form"
          className="ss-drawer-form"
          error={formError}
          busy={saving}
          onSubmit={save}
        >
          <TextField
            id="ss-pipeline-name"
            label="Name"
            value={name}
            maxLength={200}
            required
            disabled={saving}
            onChange={(ev) => {
              setName(ev.target.value);
              markDirty();
            }}
          />
          <label className="ss-text-field-label" htmlFor="ss-pipeline-string">
            Pipeline string
          </label>
          <textarea
            id="ss-pipeline-string"
            className="form-control ss-pipeline-textarea"
            spellCheck={false}
            rows={12}
            value={text}
            disabled={saving}
            onChange={(ev) => {
              setText(ev.target.value);
              markDirty();
            }}
          />
        </FormShell>
      </Drawer>

      <ConfirmDialog
        open={Boolean(deleting)}
        title="Delete pipeline"
        confirmLabel="Delete"
        busy={deleteBusy}
        onConfirm={() => void confirmDelete()}
        onCancel={() => {
          if (!deleteBusy) {
            setDeleting(null);
          }
        }}
      >
        <p>
          Delete pipeline <strong>{deleting?.name}</strong>? Cameras using it
          stop their DLSPS instance.
        </p>
      </ConfirmDialog>
    </div>
  );
}
