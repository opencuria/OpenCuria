import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { showToast } from "../ui/toast";
import { useLatest } from "../ui/useLatest";
import { errorMessage } from "@opencuria/client/failures";

type AutosaveStatus = "saved" | "waiting" | "saving" | "error" | "invalid";

export interface Autosave {
  status: AutosaveStatus;
  error: string | null;
  /** Saves the current value again after a failure. */
  retry: () => void;
}

interface AutosaveOptions {
  valid?: boolean;
  enabled?: boolean;
  delay?: number;
  /** Toast title when a save fails. */
  failure?: string;
}

interface SaveState {
  saving: boolean;
  error: string | null;
  /** The value last saved (or first seen) as JSON; `null` before any value. */
  saved: string | null;
}

/** What a write needs from the latest render. */
interface WriteInputs<T> {
  value: T | null | undefined;
  save: (value: T) => Promise<void>;
  valid: boolean;
  enabled: boolean;
  saved: string | null;
  failure: string;
}

const INITIAL: SaveState = { saving: false, error: null, saved: null };

const DEFAULTS: Required<AutosaveOptions> = {
  valid: true,
  enabled: true,
  delay: 500,
  failure: "Could not save these settings",
};

function autosaveStatus(
  state: SaveState,
  dirty: boolean,
  valid: boolean,
): AutosaveStatus {
  if (state.saving) return "saving";
  if (state.error) return "error";
  if (!dirty) return "saved";
  return valid ? "waiting" : "invalid";
}

/** One write at a time of the latest value, unless it is already saved. */
function useWrite<T>(
  latest: () => WriteInputs<T>,
  setState: React.Dispatch<React.SetStateAction<SaveState>>,
): () => Promise<void> {
  const saving = useRef(false);
  return useCallback(async () => {
    const { value, save, valid, enabled, saved, failure } = latest();
    if (value == null || !valid || !enabled || saving.current) return;
    const snapshot = JSON.stringify(value);
    if (snapshot === saved) return;
    saving.current = true;
    setState((previous) => ({ ...previous, saving: true, error: null }));
    try {
      await save(value);
      setState({ saving: false, error: null, saved: snapshot });
    } catch (cause) {
      const message = errorMessage(cause, failure);
      showToast({ title: failure, message, tone: "error" });
      setState((previous) => ({ ...previous, saving: false, error: message }));
    } finally {
      saving.current = false;
    }
  }, [latest, setState]);
}

/**
 * Saves a settings value shortly after it changes, as the webapp does: one
 * write at a time, newer edits saved after it, nothing saved while invalid,
 * and a pending change still saved when the page closes. The first value
 * seen is the saved baseline.
 */
export function useAutosave<T>(
  value: T | null | undefined,
  save: (value: T) => Promise<void>,
  options: AutosaveOptions = {},
): Autosave {
  const { valid, enabled, delay, failure } = { ...DEFAULTS, ...options };
  const [state, setState] = useState<SaveState>(INITIAL);

  const key = value == null ? null : JSON.stringify(value);
  if (state.saved === null && key !== null)
    setState((previous) => ({ ...previous, saved: key }));
  const dirty = key !== null && state.saved !== null && key !== state.saved;

  const latest = useLatest({
    value,
    save,
    valid,
    enabled,
    saved: state.saved,
    failure,
    failed: Boolean(state.error),
  });
  const write = useWrite(latest, setState);

  // Debounce edits; a newer edit made during a save is written afterwards.
  useEffect(() => {
    if (!dirty || !valid || !enabled || state.saving || state.error) return;
    const timer = setTimeout(() => void write(), delay);
    return () => {
      clearTimeout(timer);
    };
  }, [key, dirty, valid, enabled, delay, state.saving, state.error, write]);

  // Leaving the page saves a pending edit unless the last attempt failed.
  useEffect(
    () => () => {
      if (!latest().failed) void write();
    },
    [write, latest],
  );

  const retry = useCallback(() => {
    setState((previous) => ({ ...previous, error: null }));
    void write();
  }, [write]);

  return {
    status: autosaveStatus(state, dirty, valid),
    error: state.error,
    retry,
  };
}

/** Footer text for a section that saves automatically. */
export function autosaveText(autosave: Autosave): string {
  switch (autosave.status) {
    case "saving":
      return "Saving…";
    case "waiting":
      return "Waiting to save…";
    case "invalid":
      return "Check your input";
    case "error":
      return `Changes not saved: ${autosave.error ?? ""}`;
    default:
      return "All changes saved";
  }
}
