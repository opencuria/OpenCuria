import { useState } from "react";
import { act, renderHook } from "@testing-library/react-native";
import { sendLaterOptions } from "@opencuria/chat-core/sendLater";
import type { ComposerAttachment } from "../../platform/pickers";
import type { ComposerVoiceReceiver } from "../../voice/composerVoice";
import { ComposerEditorModel, type Selection } from "./composerEditorModel";
import {
  useAttachmentList,
  useAttachmentPicking,
  useComposerOperations,
  useContextReset,
  useDictation,
  useSendLater,
  useStopRun,
  useSubmit,
} from "./useComposerActions";

const file = (id: string, uri = `file:///tmp/${id}`): ComposerAttachment => ({
  id,
  uri,
  name: id,
});

function deferred<T = undefined>() {
  let resolve: (value: T) => void = () => undefined;
  let reject: (error: unknown) => void = () => undefined;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** A picker or delivery that answers `value`. */
const resolved =
  <T,>(value: T) =>
  () =>
    Promise.resolve(value);
/** A picker or delivery that answers once `pending` settles. */
const later =
  <T,>(pending: { promise: Promise<T> }) =>
  () =>
    pending.promise;

interface HarnessProps {
  contextKey: string;
  initial: ComposerAttachment[];
  enabled: boolean;
  onStop?: () => Promise<void>;
}

/** The operations, attachment and stop hooks as ChatComposer composes them. */
function renderOperations(props: Partial<HarnessProps> = {}) {
  const resetForContext = jest.fn();
  const onAttachmentsChange = jest.fn();
  const view = renderHook(
    (current: HarnessProps) => {
      const operations = useComposerOperations(current.contextKey);
      useContextReset(current.contextKey, operations, resetForContext);
      const attachments = useAttachmentList(
        current.initial,
        onAttachmentsChange,
      );
      const pick = useAttachmentPicking({
        operations,
        attachments,
        enabled: current.enabled,
      });
      const stop = useStopRun(operations, current.onStop);
      return { operations, attachments, pick, stop };
    },
    {
      initialProps: {
        contextKey: "chat-1",
        initial: [],
        enabled: true,
        ...props,
      },
    },
  );
  return { ...view, resetForContext, onAttachmentsChange };
}

describe("useContextReset", () => {
  it("drops transient state and disowns work for another chat", () => {
    const { result, rerender, resetForContext } = renderOperations();
    act(() => {
      result.current.operations.setError("Failed");
      result.current.operations.setStopping(true);
      result.current.operations.setTimePicker({ kind: "draft" });
    });
    const generation = result.current.operations.opsRef.current.generation;
    rerender({ contextKey: "chat-1", initial: [], enabled: true });
    expect(resetForContext).not.toHaveBeenCalled();
    expect(result.current.operations.error).toBe("Failed");

    rerender({ contextKey: "chat-2", initial: [], enabled: true });
    expect(resetForContext).toHaveBeenCalledTimes(1);
    expect(result.current.operations.error).toBeNull();
    expect(result.current.operations.stopping).toBe(false);
    expect(result.current.operations.timePicker).toBeNull();
    expect(result.current.operations.opsRef.current.generation).toBe(
      generation + 1,
    );
  });
});

describe("useAttachmentPicking", () => {
  it("adds one or several picked files after those already there", async () => {
    const { result, onAttachmentsChange } = renderOperations({
      initial: [file("a")],
    });
    await act(() => result.current.pick(resolved(file("b"))));
    await act(() => result.current.pick(resolved([file("c"), file("d")])));
    expect(onAttachmentsChange).toHaveBeenLastCalledWith([
      file("a"),
      file("b"),
      file("c"),
      file("d"),
    ]);
    expect(result.current.attachments.attachmentsRef.current).toHaveLength(4);
  });

  it("adds nothing for a cancelled picker or when attaching is off", async () => {
    const { result, rerender, onAttachmentsChange } = renderOperations();
    await act(() => result.current.pick(resolved(null)));
    await act(() => result.current.pick(undefined));
    rerender({ contextKey: "chat-1", initial: [], enabled: false });
    const picker = jest.fn(() => Promise.resolve(file("a")));
    await act(() => result.current.pick(picker));
    expect(picker).not.toHaveBeenCalled();
    expect(onAttachmentsChange).not.toHaveBeenCalled();
    expect(result.current.operations.error).toBeNull();
  });

  it("reports a picker failure or a file without a local URI", async () => {
    const { result, onAttachmentsChange } = renderOperations();
    const rejectedPick = deferred<ComposerAttachment | null>();
    rejectedPick.reject(new Error("broken"));
    await act(() => result.current.pick(later(rejectedPick)));
    expect(result.current.operations.error).toBe(
      "Could not add the selected attachment. Please try again.",
    );
    await act(() => result.current.pick(resolved([file("a"), file("b", "")])));
    expect(result.current.operations.error).toBe(
      "Could not add the selected attachment. Please try again.",
    );
    expect(onAttachmentsChange).not.toHaveBeenCalled();
  });

  it("opens one picker at a time and clears an old error when it opens", async () => {
    const { result } = renderOperations();
    act(() => {
      result.current.operations.setError("Old");
    });
    const first = deferred<ComposerAttachment | null>();
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.pick(later(first));
    });
    expect(result.current.operations.error).toBeNull();
    const second = jest.fn(() => Promise.resolve(file("b")));
    await act(() => result.current.pick(second));
    expect(second).not.toHaveBeenCalled();
    await act(async () => {
      first.resolve(null);
      await pending;
    });
    await act(() => result.current.pick(second));
    expect(second).toHaveBeenCalled();
  });

  it("drops a pick that returns after the chat changed", async () => {
    const { result, rerender, onAttachmentsChange } = renderOperations();
    const picked = deferred<ComposerAttachment | null>();
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.pick(later(picked));
    });
    rerender({ contextKey: "chat-2", initial: [], enabled: true });
    await act(async () => {
      picked.resolve(file("a"));
      await pending;
    });
    expect(onAttachmentsChange).not.toHaveBeenCalled();
  });
});

describe("useStopRun", () => {
  it("stops once at a time and shows that it is stopping", async () => {
    const stopped = deferred();
    const onStop = jest.fn(() => stopped.promise);
    const { result } = renderOperations({ onStop });
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.stop();
    });
    expect(result.current.operations.stopping).toBe(true);
    await act(() => result.current.stop());
    expect(onStop).toHaveBeenCalledTimes(1);
    await act(async () => {
      stopped.resolve(undefined);
      await pending;
    });
    expect(result.current.operations.stopping).toBe(false);
    expect(result.current.operations.error).toBeNull();
  });

  it("reports a failed stop and allows another try", async () => {
    const onStop = jest
      .fn<Promise<void>, []>()
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(undefined);
    const { result } = renderOperations({ onStop });
    await act(() => result.current.stop());
    expect(result.current.operations.error).toBe(
      "Could not stop the current run. Please try again.",
    );
    await act(() => result.current.stop());
    expect(onStop).toHaveBeenCalledTimes(2);
    expect(result.current.operations.error).toBeNull();
  });

  it("does nothing without a stop handler", async () => {
    const { result } = renderOperations();
    await act(() => result.current.stop());
    expect(result.current.operations.stopping).toBe(false);
  });

  it("ends stopping although the host replaced the draft meanwhile", async () => {
    const stopped = deferred();
    const { result } = renderOperations({ onStop: () => stopped.promise });
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.stop();
    });
    // A withdrawn steer comes back into the composer while Stop is on its way.
    act(() => {
      result.current.operations.disown();
    });
    await act(async () => {
      stopped.reject(new Error("offline"));
      await pending;
    });
    expect(result.current.operations.stopping).toBe(false);
    expect(result.current.operations.error).toBe(
      "Could not stop the current run. Please try again.",
    );
  });

  it("keeps the new chat's stop when an old one ends", async () => {
    const first = deferred();
    const second = deferred();
    const onStop = jest
      .fn<Promise<void>, []>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise)
      .mockResolvedValue(undefined);
    const { result, rerender } = renderOperations({ onStop });
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.stop();
    });
    rerender({ contextKey: "chat-2", initial: [], enabled: true, onStop });
    act(() => {
      void result.current.stop();
    });
    await act(async () => {
      first.resolve(undefined);
      await pending;
    });
    expect(result.current.operations.stopping).toBe(true);
    // Still one stop at a time for the new chat.
    await act(() => result.current.stop());
    expect(onStop).toHaveBeenCalledTimes(2);
    await act(async () => {
      second.resolve(undefined);
      await second.promise;
    });
  });

  it("leaves a stop that ends after a chat change to the new chat", async () => {
    const stopped = deferred();
    const { result, rerender } = renderOperations({
      onStop: () => stopped.promise,
    });
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.stop();
    });
    rerender({ contextKey: "chat-2", initial: [], enabled: true });
    expect(result.current.operations.stopping).toBe(false);
    await act(async () => {
      stopped.reject(new Error("offline"));
      await pending;
    });
    expect(result.current.operations.error).toBeNull();
  });
});

interface SubmitOptions {
  draft?: string;
  files?: ComposerAttachment[];
  state?: Partial<Parameters<typeof useSubmit>[0]["state"]>;
}

/** useSubmit over a real editor model, as the composer drives it. */
function renderSubmit(options: SubmitOptions = {}) {
  const model = new ComposerEditorModel(options.draft ?? "  Ship it  ");
  model.replace(model.draft, { start: 4, end: 20 });
  const replaceDraft = jest.fn((text: string, selection: Selection) => {
    model.replace(text, selection);
  });
  const clearQuery = jest.fn();
  const dismissKeyboard = jest.fn();
  const onAttachmentsChange = jest.fn();
  const setSkillIds = jest.fn();
  const view = renderHook(() => {
    const operations = useComposerOperations("chat-1");
    // Like the host, which owns the picked skills and files.
    const [skillIds, changeSkillIds] = useState(["review"]);
    setSkillIds.mockImplementation(changeSkillIds);
    const [files, changeFiles] = useState(options.files ?? []);
    onAttachmentsChange.mockImplementation(changeFiles);
    const attachments = useAttachmentList(files, onAttachmentsChange);
    const submit = useSubmit({
      operations,
      attachments,
      model,
      replaceDraft,
      clearQuery,
      dismissKeyboard,
      setSkillIds,
      state: {
        disabled: false,
        canSend: true,
        missingModel: false,
        busy: false,
        steering: false,
        selectedSkillIds: skillIds,
        ...options.state,
      },
    });
    return { operations, attachments, submit };
  });
  return {
    ...view,
    model,
    replaceDraft,
    clearQuery,
    dismissKeyboard,
    onAttachmentsChange,
    setSkillIds,
  };
}

describe("useSubmit", () => {
  it("clears the draft at once and delivers the trimmed text with skills and files", async () => {
    const sent = deferred();
    const deliver = jest.fn(() => sent.promise);
    const view = renderSubmit({ files: [file("a")] });
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = view.result.current.submit(deliver, "Could not send.");
    });
    expect(deliver).toHaveBeenCalledWith({
      text: "Ship it",
      skillIds: ["review"],
      attachments: [file("a")],
    });
    expect(view.model.draft).toBe("");
    expect(view.clearQuery).toHaveBeenCalled();
    expect(view.onAttachmentsChange).toHaveBeenLastCalledWith([]);
    expect(view.setSkillIds).toHaveBeenLastCalledWith([]);
    expect(view.dismissKeyboard).toHaveBeenCalledWith({ revealLatest: true });
    expect(view.result.current.operations.sending).toBe(true);

    // A second send while the first is on its way does nothing.
    await act(() => view.result.current.submit(deliver, "Could not send."));
    expect(deliver).toHaveBeenCalledTimes(1);
    await act(async () => {
      sent.resolve(undefined);
      await pending;
    });
    expect(view.result.current.operations.sending).toBe(false);
  });

  it("sends attachments without text", async () => {
    const deliver = jest.fn(() => Promise.resolve());
    const view = renderSubmit({ draft: "   ", files: [file("a")] });
    await act(() => view.result.current.submit(deliver, "x"));
    expect(deliver).toHaveBeenCalledWith(
      expect.objectContaining({ text: "", attachments: [file("a")] }),
    );
  });

  it.each<[string, SubmitOptions]>([
    ["an empty draft", { draft: "   " }],
    ["a disabled composer", { state: { disabled: true } }],
    ["a chat that cannot take a message", { state: { canSend: false } }],
    ["a new chat without a model", { state: { missingModel: true } }],
    ["a busy run that cannot be steered", { state: { busy: true } }],
  ])("keeps %s", async (_, options) => {
    const deliver = jest.fn();
    const view = renderSubmit(options);
    const draft = view.model.draft;
    await act(() => view.result.current.submit(deliver, "x"));
    expect(deliver).not.toHaveBeenCalled();
    expect(view.model.draft).toBe(draft);
    expect(view.dismissKeyboard).not.toHaveBeenCalled();
  });

  it("steers a busy run that takes steers", async () => {
    const deliver = jest.fn(() => Promise.resolve());
    const view = renderSubmit({ state: { busy: true, steering: true } });
    await act(() => view.result.current.submit(deliver, "x"));
    expect(deliver).toHaveBeenCalled();
  });

  it("waits for a picker that is still open", async () => {
    const deliver = jest.fn();
    const view = renderSubmit();
    view.result.current.operations.opsRef.current.picking = true;
    await act(() => view.result.current.submit(deliver, "x"));
    expect(deliver).not.toHaveBeenCalled();
  });

  it("gives a failed draft back with its selection and keeps new picks", async () => {
    const sent = deferred();
    const view = renderSubmit({ files: [file("a")] });
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = view.result.current.submit(later(sent), "Not sent.");
    });
    act(() => {
      view.result.current.attachments.setAttachments([file("b")]);
      view.setSkillIds(["deploy"]);
    });
    await act(async () => {
      sent.reject(new Error("offline"));
      await pending;
    });
    expect(view.model.draft).toBe("  Ship it  ");
    // The selection is clamped to the draft it belongs to.
    expect(view.model.selection).toEqual({ start: 4, end: 11 });
    expect(view.onAttachmentsChange).toHaveBeenLastCalledWith([
      file("a"),
      file("b"),
    ]);
    expect(view.setSkillIds).toHaveBeenLastCalledWith(["review", "deploy"]);
    expect(view.result.current.operations.error).toBe("Not sent.");
    expect(view.result.current.operations.sending).toBe(false);
  });

  it("does not give attachments back twice", async () => {
    const view = renderSubmit({ files: [file("a")] });
    let pending: Promise<void> = Promise.resolve();
    const sent = deferred();
    act(() => {
      pending = view.result.current.submit(later(sent), "Not sent.");
    });
    act(() => {
      view.result.current.attachments.setAttachments([file("a")]);
    });
    view.onAttachmentsChange.mockClear();
    await act(async () => {
      sent.reject(new Error("offline"));
      await pending;
    });
    expect(view.onAttachmentsChange).not.toHaveBeenCalled();
  });

  it("keeps a newer send's state when a disowned one ends", async () => {
    const first = deferred();
    const view = renderSubmit();
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = view.result.current.submit(later(first), "Not sent.");
    });
    act(() => {
      view.result.current.operations.disown();
    });
    view.model.replace("Second", { start: 6, end: 6 });
    const second = deferred();
    act(() => {
      void view.result.current.submit(later(second), "Not sent.");
    });
    await act(async () => {
      first.resolve(undefined);
      await pending;
    });
    expect(view.result.current.operations.sending).toBe(true);
    await act(async () => {
      second.resolve(undefined);
      await second.promise;
    });
  });

  it("keeps what the user wrote meanwhile when a send fails", async () => {
    const sent = deferred();
    const view = renderSubmit();
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = view.result.current.submit(later(sent), "Not sent.");
    });
    view.model.replace("Next message", { start: 12, end: 12 });
    await act(async () => {
      sent.reject(new Error("offline"));
      await pending;
    });
    expect(view.model.draft).toBe("Next message");
    expect(view.result.current.operations.error).toBeNull();
  });

  it("leaves a send that fails after the host disowned it", async () => {
    const sent = deferred();
    const view = renderSubmit();
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = view.result.current.submit(later(sent), "Not sent.");
    });
    act(() => {
      view.result.current.operations.disown();
    });
    expect(view.result.current.operations.sending).toBe(false);
    await act(async () => {
      sent.reject(new Error("offline"));
      await pending;
    });
    expect(view.model.draft).toBe("");
    expect(view.result.current.operations.error).toBeNull();
  });
});

describe("useDictation", () => {
  function renderDictation(draft: string) {
    let receiver: ComposerVoiceReceiver | null = null;
    const unsubscribe = jest.fn();
    const receive = jest.fn((next: ComposerVoiceReceiver) => {
      receiver = next;
      return unsubscribe;
    });
    const model = new ComposerEditorModel(draft);
    const replaceDraft = jest.fn((text: string, selection: Selection) => {
      model.replace(text, selection);
    });
    const send = jest.fn(() => Promise.resolve());
    const view = renderHook(() => {
      const operations = useComposerOperations("chat-1");
      useDictation({ receive, model, replaceDraft, send, operations });
      return operations;
    });
    const deliver: ComposerVoiceReceiver = (...args) => {
      if (!receiver) throw new Error("not subscribed");
      receiver(...args);
    };
    return { ...view, deliver, model, send, unsubscribe };
  }

  it("adds a transcript to the end of the draft with the caret after it", () => {
    jest.useFakeTimers();
    const view = renderDictation("Hello");
    act(() => {
      view.result.current.setError("Old");
    });
    act(() => {
      view.deliver("world", false);
      jest.runOnlyPendingTimers();
    });
    jest.useRealTimers();
    // chat-core's appendDictation starts a new line after earlier text.
    expect(view.model.draft).toBe("Hello\nworld");
    expect(view.model.selection).toEqual({ start: 11, end: 11 });
    expect(view.result.current.error).toBeNull();
    expect(view.send).not.toHaveBeenCalled();
  });

  it("sends after the next frame when asked, unless the composer is gone", () => {
    jest.useFakeTimers();
    try {
      const view = renderDictation("");
      act(() => {
        view.deliver("Ship it", true);
      });
      expect(view.send).not.toHaveBeenCalled();
      act(() => {
        jest.runOnlyPendingTimers();
      });
      expect(view.send).toHaveBeenCalledTimes(1);

      act(() => {
        view.deliver("again", true);
      });
      view.unmount();
      jest.runOnlyPendingTimers();
      expect(view.send).toHaveBeenCalledTimes(1);
      expect(view.unsubscribe).toHaveBeenCalled();
    } finally {
      jest.useRealTimers();
    }
  });
});

describe("useSendLater", () => {
  function renderSendLater() {
    const schedule = jest.fn();
    const dismissKeyboard = jest.fn();
    const setTimePicker = jest.fn();
    const { result } = renderHook(() =>
      useSendLater({ schedule, dismissKeyboard, setTimePicker }),
    );
    return { choose: result.current, schedule, dismissKeyboard, setTimePicker };
  }

  it("schedules a preset at its time", () => {
    const view = renderSendLater();
    view.choose("tomorrow");
    const tomorrow = sendLaterOptions().find((item) => item.id === "tomorrow");
    expect(view.schedule).toHaveBeenCalledWith(tomorrow?.at);
    expect(view.setTimePicker).not.toHaveBeenCalled();
  });

  it("opens the time picker for a custom time", () => {
    const view = renderSendLater();
    view.choose("custom");
    expect(view.dismissKeyboard).toHaveBeenCalled();
    expect(view.setTimePicker).toHaveBeenCalledWith({ kind: "draft" });
    expect(view.schedule).not.toHaveBeenCalled();
  });

  it("ignores an unknown choice", () => {
    const view = renderSendLater();
    view.choose("someday");
    expect(view.schedule).not.toHaveBeenCalled();
    expect(view.setTimePicker).not.toHaveBeenCalled();
  });
});
