/** The composer's operations: picking, sending, scheduling, stopping, dictation. */
import type React from "react";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { HarnessScheduledMessage } from "@opencuria/chat-core/harness";
import { sendLaterOptions } from "@opencuria/chat-core/sendLater";
import { appendDictation } from "@opencuria/chat-core/voiceInput";
import type { ComposerAttachment } from "../../platform/pickers";
import { useLatest } from "../../ui/useLatest";
import type {
  ChatComposerProps,
  ComposerSubmission,
} from "./ChatComposer.types";
import type { ComposerEditorModel, Selection } from "./composerEditorModel";

/** The draft or a scheduled message waiting for a custom send time. */
export type TimePicker =
  | { kind: "draft" }
  | { kind: "reschedule"; message: HarnessScheduledMessage }
  | null;

/**
 * Bookkeeping of the operations in flight. A new generation (context
 * change, unmount, host reset) disowns every operation still running.
 */
interface Operations {
  generation: number;
  sending: boolean;
  stopping: boolean;
  /**
   * The stop in flight. Stopping does not depend on the draft, so a host
   * reset keeps it; a new stop, another chat or unmounting disowns it.
   */
  stopRun: number;
  picking: boolean;
  mounted: boolean;
  contextKey: ChatComposerProps["contextKey"];
}

type OperationsRef = React.RefObject<Operations>;
type ReplaceDraft = (text: string, selection: Selection) => void;
type AttachmentPicker = () => Promise<
  ComposerAttachment | ComposerAttachment[] | null
>;

/** Whether an operation started in `generation` still owns the composer. */
function owns(operations: Operations, generation: number): boolean {
  return operations.mounted && generation === operations.generation;
}

/** State of the composer's operations and their bookkeeping. */
export function useComposerOperations(
  contextKey: ChatComposerProps["contextKey"],
) {
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [timePicker, setTimePicker] = useState<TimePicker>(null);
  const opsRef = useRef<Operations>({
    generation: 0,
    sending: false,
    stopping: false,
    stopRun: 0,
    picking: false,
    mounted: true,
    contextKey,
  });
  /** The host replaced the draft: a send in flight no longer owns it. */
  const disown = useCallback(() => {
    opsRef.current.generation += 1;
    opsRef.current.sending = false;
    setSending(false);
  }, []);
  useEffect(() => {
    const operations = opsRef.current;
    operations.mounted = true;
    return () => {
      operations.mounted = false;
      operations.generation += 1;
      operations.sending = false;
      operations.stopping = false;
    };
  }, []);
  return {
    opsRef,
    disown,
    sending,
    setSending,
    stopping,
    setStopping,
    error,
    setError,
    timePicker,
    setTimePicker,
  };
}

export type ComposerOperations = ReturnType<typeof useComposerOperations>;

/** Another chat or workspace: transient work and its state go away. */
export function useContextReset(
  contextKey: ChatComposerProps["contextKey"],
  operations: ComposerOperations,
  resetForContext: () => void,
): void {
  const { opsRef, disown, setStopping, setError, setTimePicker } = operations;
  useEffect(() => {
    if (opsRef.current.contextKey === contextKey) return;
    opsRef.current.contextKey = contextKey;
    resetForContext();
    disown();
    opsRef.current.stopping = false;
    opsRef.current.stopRun += 1;
    setStopping(false);
    setError(null);
    setTimePicker(null);
  }, [
    contextKey,
    disown,
    opsRef,
    resetForContext,
    setError,
    setStopping,
    setTimePicker,
  ]);
}

/**
 * The attachments as the composer last handed them to the host: picks and
 * removals take effect at once, before the host renders them back.
 */
export function useAttachmentList(
  attachments: ComposerAttachment[],
  onAttachmentsChange: ChatComposerProps["onAttachmentsChange"],
) {
  const attachmentsRef = useRef(attachments);
  useLayoutEffect(() => {
    attachmentsRef.current = attachments;
  });
  const setAttachments = useCallback(
    (next: ComposerAttachment[]) => {
      attachmentsRef.current = next;
      onAttachmentsChange?.(next);
    },
    [onAttachmentsChange],
  );
  return { attachmentsRef, setAttachments };
}

export type AttachmentList = ReturnType<typeof useAttachmentList>;

/** Pickers return one record, several or none; every one needs a local file. */
function pickedFiles(
  picked: ComposerAttachment | ComposerAttachment[],
): ComposerAttachment[] {
  const files = Array.isArray(picked) ? picked : [picked];
  if (files.some((file) => !file.uri))
    throw new Error("Picker returned no local file URI.");
  return files;
}

/** Adds what a picker returns, unless the chat changed meanwhile. */
export function useAttachmentPicking({
  operations,
  attachments,
  enabled,
}: {
  operations: ComposerOperations;
  attachments: AttachmentList;
  enabled: boolean;
}) {
  const { opsRef, setError } = operations;
  const { attachmentsRef, setAttachments } = attachments;
  return useCallback(
    async (picker: AttachmentPicker | undefined) => {
      if (!picker || !enabled || opsRef.current.picking) return;
      const generation = opsRef.current.generation;
      const context = opsRef.current.contextKey;
      opsRef.current.picking = true;
      setError(null);
      try {
        const picked = await picker();
        const stale =
          !owns(opsRef.current, generation) ||
          context !== opsRef.current.contextKey;
        if (stale || !picked) return;
        setAttachments([...attachmentsRef.current, ...pickedFiles(picked)]);
      } catch {
        if (owns(opsRef.current, generation))
          setError("Could not add the selected attachment. Please try again.");
      } finally {
        opsRef.current.picking = false;
      }
    },
    [attachmentsRef, enabled, opsRef, setAttachments, setError],
  );
}

/**
 * Stop is an independent control, not a variant of sending. It must work
 * even when the draft is empty or the host has temporarily disabled input.
 */
export function useStopRun(
  operations: ComposerOperations,
  onStop: ChatComposerProps["onStop"],
) {
  const { opsRef, setError, setStopping } = operations;
  return useCallback(async () => {
    if (!onStop || opsRef.current.stopping) return;
    opsRef.current.stopRun += 1;
    const run = opsRef.current.stopRun;
    const owned = () =>
      opsRef.current.mounted && opsRef.current.stopRun === run;
    opsRef.current.stopping = true;
    setStopping(true);
    setError(null);
    try {
      await onStop();
    } catch {
      if (owned())
        setError("Could not stop the current run. Please try again.");
    } finally {
      if (owned()) {
        opsRef.current.stopping = false;
        setStopping(false);
      }
    }
  }, [onStop, opsRef, setError, setStopping]);
}

/** What decides whether the draft may go now. */
interface SubmitState {
  disabled: boolean;
  canSend: boolean;
  missingModel: boolean;
  busy: boolean;
  steering: boolean;
  selectedSkillIds: string[];
}

/** The draft, attachments and skills a send takes, to give back if it fails. */
interface Submitted {
  draft: string;
  selection: Selection;
  files: ComposerAttachment[];
  skillIds: string[];
}

export interface SubmitDeps {
  operations: ComposerOperations;
  attachments: AttachmentList;
  model: ComposerEditorModel;
  replaceDraft: ReplaceDraft;
  clearQuery: () => void;
  setSkillIds: (ids: string[]) => void;
  state: SubmitState;
  dismissKeyboard: (options?: { revealLatest?: boolean }) => void;
}

/** Whether the draft may go: something to send and nothing in the way. */
function mayGo(
  state: SubmitState,
  submitted: Submitted,
  opsRef: OperationsRef,
): boolean {
  const blocked =
    state.disabled ||
    !state.canSend ||
    state.missingModel ||
    (state.busy && !state.steering) ||
    opsRef.current.picking;
  return (
    !blocked &&
    (submitted.draft.trim().length > 0 || submitted.files.length > 0)
  );
}

/** Clears the composer at once, as messengers do; `giveBack` undoes it. */
function takeDraft(
  submitted: Submitted,
  { clearQuery, replaceDraft, attachments, setSkillIds }: SubmitDeps,
): void {
  clearQuery();
  replaceDraft("", { start: 0, end: 0 });
  if (submitted.files.length) attachments.setAttachments([]);
  if (submitted.skillIds.length) setSkillIds([]);
}

/** A failed send gives the draft back, and keeps anything picked meanwhile. */
function giveBack(
  submitted: Submitted,
  { replaceDraft, attachments, setSkillIds, state }: SubmitDeps,
): void {
  const { draft, selection } = submitted;
  replaceDraft(draft, {
    start: Math.min(selection.start, draft.length),
    end: Math.min(selection.end, draft.length),
  });
  const { attachmentsRef, setAttachments } = attachments;
  const missing = submitted.files.filter(
    (file) => !attachmentsRef.current.some((item) => item.id === file.id),
  );
  if (missing.length) setAttachments([...missing, ...attachmentsRef.current]);
  const { skillIds } = submitted;
  if (skillIds.length)
    setSkillIds([
      ...skillIds,
      ...state.selectedSkillIds.filter((id) => !skillIds.includes(id)),
    ]);
}

/** Hands the draft to `deliver`; a failure gives the draft back. */
export function useSubmit(deps: SubmitDeps) {
  const { operations, attachments, model } = deps;
  const { opsRef, setSending, setError } = operations;
  const { attachmentsRef } = attachments;
  const latest = useLatest(deps);
  return useCallback(
    async (
      deliver: (value: ComposerSubmission) => void | Promise<void>,
      failure: string,
    ) => {
      if (opsRef.current.sending) return;
      const { state, dismissKeyboard } = latest();
      const submitted: Submitted = {
        draft: model.draft,
        selection: model.selection,
        files: [...attachmentsRef.current],
        skillIds: [...state.selectedSkillIds],
      };
      if (!mayGo(state, submitted, opsRef)) return;
      const generation = opsRef.current.generation;
      dismissKeyboard({ revealLatest: true });
      opsRef.current.sending = true;
      setSending(true);
      setError(null);
      takeDraft(submitted, latest());
      try {
        await deliver({
          text: submitted.draft.trim(),
          skillIds: submitted.skillIds,
          attachments: submitted.files,
        });
      } catch {
        const untouched = model.draft === "" || model.draft === submitted.draft;
        if (owns(opsRef.current, generation) && untouched) {
          giveBack(submitted, latest());
          setError(failure);
        }
      } finally {
        if (generation === opsRef.current.generation)
          opsRef.current.sending = false;
        if (owns(opsRef.current, generation)) setSending(false);
      }
    },
    [attachmentsRef, latest, model, opsRef, setError, setSending],
  );
}

/** Dictation arrives at the end of the draft; "Stop and send" sends it. */
export function useDictation({
  receive,
  model,
  replaceDraft,
  send,
  operations,
}: {
  receive: NonNullable<ChatComposerProps["voice"]>["receive"] | undefined;
  model: ComposerEditorModel;
  replaceDraft: ReplaceDraft;
  send: () => Promise<void>;
  operations: ComposerOperations;
}): void {
  const latest = useLatest({ replaceDraft, send });
  const { opsRef, setError } = operations;
  useEffect(() => {
    if (!receive) return;
    return receive((text, sendNow, recording) => {
      const next = appendDictation(
        model.draft,
        text,
        recording?.path,
        recording?.kind,
      );
      setError(null);
      latest().replaceDraft(next, { start: next.length, end: next.length });
      // After the draft reached the host and the field shows it.
      if (sendNow)
        requestAnimationFrame(() => {
          if (opsRef.current.mounted) void latest().send();
        });
    });
  }, [latest, model, opsRef, receive, setError]);
}

/** "Send later": a quick choice schedules, "custom" opens the time picker. */
export function useSendLater({
  schedule,
  dismissKeyboard,
  setTimePicker,
}: {
  schedule: (sendAt: Date) => void;
  dismissKeyboard: () => void;
  setTimePicker: (picker: TimePicker) => void;
}) {
  return useCallback(
    (id: string) => {
      if (id === "custom") {
        dismissKeyboard();
        setTimePicker({ kind: "draft" });
        return;
      }
      // Recomputed on selection, so "In 1 hour" counts from now.
      const option = sendLaterOptions().find((item) => item.id === id);
      if (option) schedule(option.at);
    },
    [dismissKeyboard, schedule, setTimePicker],
  );
}
