// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Drawer } from "../components/Drawer";
import { Button } from "../components/Button";
import { useAppToast } from "../components/ToastProvider";
import { api, errorMessage, type RestError } from "../lib/rest";
import type { SceneOption } from "./ChildSheet";

type Props = {
  open: boolean;
  sceneId: string;
  scenes: SceneOption[];
  authToken: string;
  onClose: () => void;
  onSaved: () => void;
};

type ItemError = { child: string; error: string };

/** Pick georeferenced scenes that are not yet children of this scene. */
function attachCandidates(
  scenes: SceneOption[],
  sceneId: string,
  linkedIds: ReadonlySet<string>,
): SceneOption[] {
  return scenes.filter(
    (s) => s.id !== sceneId && s.georeferenced && !linkedIds.has(s.id),
  );
}

/** Batch-attach georeferenced scenes as children (all-or-nothing on the server). */
export function ChildAttachSheet({
  open,
  sceneId,
  scenes,
  authToken,
  onClose,
  onSaved,
}: Props) {
  const toast = useAppToast();
  const [linkedIds, setLinkedIds] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [itemErrors, setItemErrors] = useState<ItemError[]>([]);

  useEffect(() => {
    if (!open) {
      return;
    }
    let cancelled = false;
    setSelected(new Set());
    setError(null);
    setItemErrors([]);
    api
      .getChildLinks(authToken, sceneId)
      .then((data) => {
        if (!cancelled) {
          setLinkedIds(new Set(data.results.map((r) => r.child)));
        }
      })
      .catch((e: RestError) => {
        if (!cancelled) {
          setError(errorMessage(e, "Failed to load child scenes"));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, sceneId, authToken]);

  const candidates = useMemo(
    () => attachCandidates(scenes, sceneId, linkedIds),
    [scenes, sceneId, linkedIds],
  );

  const toggle = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const submit = async (ev: FormEvent) => {
    ev.preventDefault();
    if (selected.size === 0) {
      setError("Select at least one scene");
      return;
    }
    setBusy(true);
    setError(null);
    setItemErrors([]);
    try {
      await api.attachChildren(authToken, sceneId, [...selected]);
      toast.show("Child scenes attached", "ok");
      onSaved();
      onClose();
    } catch (err) {
      const body = (err as RestError).body as
        | { errors?: ItemError[] }
        | undefined;
      if (body?.errors?.length) {
        setItemErrors(body.errors);
        setError("No scenes were attached. Fix the errors and retry.");
      } else {
        setError(errorMessage(err, "Attach failed"));
      }
    } finally {
      setBusy(false);
    }
  };

  const nameOf = (id: string) =>
    scenes.find((s) => s.id === id)?.name ?? id;

  return (
    <Drawer
      open={open}
      title="Attach georeferenced scenes"
      onClose={onClose}
      wide
      actions={
        <Button
          variant="primary"
          disabled={busy || candidates.length === 0}
          form="ss-child-attach-form"
          type="submit"
        >
          {busy ? "Attaching…" : "Attach selected"}
        </Button>
      }
    >
      <form
        id="ss-child-attach-form"
        className="ss-drawer-form"
        onSubmit={submit}
      >
        {error ? <p className="ss-drawer-error">{error}</p> : null}
        {itemErrors.map((item) => (
          <p key={item.child} className="ss-drawer-error">
            {nameOf(item.child)}: {item.error}
          </p>
        ))}
        {candidates.length === 0 ? (
          <p>No georeferenced scenes are available to attach.</p>
        ) : (
          <fieldset disabled={busy}>
            <legend>Scenes</legend>
            {candidates.map((s) => (
              <label key={s.id} className="ss-drawer-checkbox">
                <input
                  type="checkbox"
                  checked={selected.has(s.id)}
                  onChange={() => toggle(s.id)}
                />{" "}
                {s.name}
              </label>
            ))}
          </fieldset>
        )}
      </form>
    </Drawer>
  );
}
