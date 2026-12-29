import { act } from "@testing-library/react-native";
import { filterMentionCandidates } from "@opencuria/chat-core/harnessMentions";
import { ApiRequestError } from "@opencuria/client/api";
import { ConnectionError } from "@opencuria/client/connection";
import { MessageWaits } from "../state/messageOutbox";
import { showToast } from "../ui/toast";
import { ChatNavigator } from "./chatNavigator";
import {
  finishPromptEdit,
  scheduleSubmission,
  sendSubmission,
  submitPromptEdit,
} from "./composerSubmit";
import {
  client,
  composer,
  found,
  open,
  prompt,
  type FindResult,
} from "./useChatComposer.fixtures";

// Submitting itself is composerSubmit's (composerSubmit.test.ts); this hook
// decides what is submitted, when, and what the composer shows meanwhile.
jest.mock("./composerSubmit", () => ({
  sendSubmission: jest.fn(() => Promise.resolve()),
  scheduleSubmission: jest.fn(() => Promise.resolve()),
  submitPromptEdit: jest.fn(() => Promise.resolve()),
  finishPromptEdit: jest.fn(() => Promise.resolve()),
}));
jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

const submission = { text: "hello", skillIds: [], attachments: [] };
const photo = { id: "photo", uri: "file:///photo.jpg", name: "photo.jpg" };
const other = { id: "other", uri: "file:///other.jpg", name: "other.jpg" };

beforeEach(() => jest.clearAllMocks());

/** A request of composerSubmit that a test ends itself. */
function pendingRequest() {
  let resolve: () => void = () => undefined;
  let reject: (error: unknown) => void = () => undefined;
  const promise = new Promise<void>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

describe("useChatComposer: sending", () => {
  it("sends with the chat on screen as the context", async () => {
    const { hook, input } = composer();
    await act(() => hook.result.current.send(submission));
    expect(sendSubmission).toHaveBeenCalledWith(
      expect.objectContaining({ activeSessionId: "s1", model: "smart" }),
      submission,
      expect.any(Function),
    );
    expect(input.setError).toHaveBeenCalledWith(null);
    expect(input.outbox.takeBack("s1").text).toBe("");
  });

  it("sends one message of a chat at a time and gives the next one back", async () => {
    const first = pendingRequest();
    jest.mocked(sendSubmission).mockReturnValueOnce(first.promise);
    const { hook, input, rerender } = composer();
    let sent: Promise<void> | undefined;
    act(() => {
      sent = hook.result.current.send(submission);
    });
    await act(() =>
      hook.result.current.send({ ...submission, text: "and this" }),
    );
    expect(sendSubmission).toHaveBeenCalledTimes(1);
    expect(input.outbox.takeBack("s1").text).toBe("and this");
    expect(input.setError).toHaveBeenLastCalledWith(
      "Your last message is still on its way.",
    );

    // Another chat does not wait for it.
    rerender(open({ activeSessionId: "s2" }));
    await act(() => hook.result.current.send(submission));
    expect(sendSubmission).toHaveBeenCalledTimes(2);
    rerender(open());
    await act(async () => {
      first.resolve();
      await sent;
    });
    await act(() => hook.result.current.send(submission));
    expect(sendSubmission).toHaveBeenCalledTimes(3);
  });

  it("gives text, files and skills of a failed message back with the reason", async () => {
    jest.mocked(sendSubmission).mockRejectedValueOnce(new ConnectionError());
    const { hook, input, state } = composer();
    state.files = [other];
    await act(() =>
      hook.result.current.send({
        ...submission,
        skillIds: ["s1"],
        attachments: [photo],
      }),
    );
    expect(input.outbox.takeBack("s1")).toEqual({
      ...{ text: "hello", skillIds: ["s1"], arrived: [] },
    });
    expect(state.files).toEqual([photo, other]);
    expect(input.setError).toHaveBeenLastCalledWith(
      "The server did not answer. Your text is kept; try again.",
    );
    await act(() => hook.result.current.send(submission));
    expect(sendSubmission).toHaveBeenCalledTimes(2);
  });

  it("leaves files that were uploaded to the text that names them", async () => {
    jest.mocked(sendSubmission).mockImplementationOnce((_, __, onNoted) => {
      // From here on the outbox gives back what does not get through.
      onNoted();
      return Promise.reject(new Error("Not allowed."));
    });
    const { hook, input, state } = composer();
    await act(() =>
      hook.result.current.send({
        ...submission,
        skillIds: ["s1"],
        attachments: [photo],
      }),
    );
    expect(input.outbox.takeBack("s1").text).toBe("");
    expect(state.files).toEqual([]);
    expect(input.setError).toHaveBeenLastCalledWith("Not allowed.");
  });

  it("reports a message of a chat that is no longer on screen", async () => {
    const request = pendingRequest();
    jest.mocked(sendSubmission).mockReturnValueOnce(request.promise);
    const { hook, input, state, rerender } = composer();
    let sent: Promise<void> | undefined;
    act(() => {
      sent = hook.result.current.send({
        ...submission,
        skillIds: ["s1"],
        attachments: [photo],
      });
    });
    rerender(open({ activeSessionId: "s2" }));
    await act(async () => {
      request.reject(new Error("Not allowed."));
      await sent;
    });
    expect(input.outbox.takeBack("s1")).toMatchObject({
      ...{ text: "hello", skillIds: ["s1"] },
    });
    expect(state.files).toEqual([]);
    expect(input.setError).toHaveBeenCalledTimes(1);
    expect(showToast).toHaveBeenCalledWith({
      title: "Message not sent",
      message: "Not allowed.",
      tone: "error",
    });
  });

  it.each<[string, Error]>([
    ["waits for the next sign-in", new MessageWaits()],
    [
      "came after a stop of the run",
      new ApiRequestError(409, "No run.", "no_active_run"),
    ],
  ])("stays quiet about a message that %s", async (_reason, error) => {
    jest.mocked(sendSubmission).mockImplementationOnce((_, __, onNoted) => {
      onNoted();
      return Promise.reject(error);
    });
    const { hook, input, state } = composer();
    await act(() =>
      hook.result.current.send({ ...submission, skillIds: ["s1"] }),
    );
    expect(state.skills).toEqual([]);
    expect(input.setError).toHaveBeenCalledTimes(1);
    expect(input.setError).toHaveBeenCalledWith(null);
    expect(showToast).not.toHaveBeenCalled();
  });

  it("gives a message back that could not be scheduled", async () => {
    jest
      .mocked(scheduleSubmission)
      .mockRejectedValueOnce(new Error("Too many."));
    const { hook, input } = composer();
    await act(() =>
      hook.result.current.scheduleDraft(submission, new Date("2099-01-01")),
    );
    expect(input.outbox.takeBack("s1").text).toBe("hello");
    expect(input.setError).toHaveBeenLastCalledWith("Too many.");
  });

  it("schedules a draft with the chat on screen", async () => {
    const { hook } = composer();
    const at = new Date("2026-12-09T09:00:00Z");
    await act(() => hook.result.current.scheduleDraft(submission, at));
    expect(scheduleSubmission).toHaveBeenCalledWith(
      expect.objectContaining({ activeSessionId: "s1" }),
      submission,
      at,
      expect.any(Function),
    );
  });
});

describe("useChatComposer: editing a sent prompt", () => {
  it("moves the prompt into the composer and types into it instead of the draft", () => {
    const sent = prompt("m1", "fix it", "local-1");
    const { hook, input, rerender } = composer({
      ...open({ messages: [sent] }),
    });
    act(() => {
      hook.result.current.startEdit(sent);
    });
    expect(hook.result.current.activeEdit).toMatchObject({
      messageId: "m1",
      bubbleKey: "local-1",
      sessionId: "s1",
      text: "fix it",
      attachments: [],
    });
    const appendPlease = (text: string) => `${text} please`;
    act(() => {
      hook.result.current.setComposerText(appendPlease);
    });
    act(() => {
      hook.result.current.setComposerAttachments([
        { id: "a", uri: "file:///a", name: "a" },
      ]);
    });
    expect(hook.result.current.activeEdit).toMatchObject({
      text: "fix it please",
      attachments: [{ id: "a" }],
    });
    expect(input.setDraft).not.toHaveBeenCalled();
    expect(input.setAttachments).not.toHaveBeenCalled();
    rerender(open({ messages: [sent] }));
    expect(hook.result.current.activeEdit).not.toBeNull();
  });

  it("types into the chat's draft without an edit", () => {
    const { hook, input, state } = composer();
    act(() => {
      hook.result.current.setComposerText("draft");
    });
    act(() => {
      hook.result.current.setComposerAttachments([]);
    });
    expect(state.draft).toBe("draft");
    expect(input.setAttachments).toHaveBeenCalledWith([]);
  });

  it("starts no edit without a chat on screen", () => {
    const sent = prompt("m1", "x");
    const { hook } = composer({
      ...open({ activeSessionId: null, messages: [sent] }),
    });
    act(() => {
      hook.result.current.startEdit(sent);
    });
    expect(hook.result.current.activeEdit).toBeNull();
  });

  it("ends the edit in another chat, offline or once its bubble is gone", () => {
    const sent = prompt("m1", "fix it");
    const other = composer(open({ messages: [sent] }));
    act(() => {
      other.hook.result.current.startEdit(sent);
    });
    other.rerender(open({ activeSessionId: "s2", messages: [sent] }));
    expect(other.hook.result.current.activeEdit).toBeNull();
    other.rerender(open({ messages: [sent] }));
    expect(other.hook.result.current.activeEdit).toBeNull();

    const offline = composer(open({ messages: [sent] }));
    act(() => {
      offline.hook.result.current.startEdit(sent);
    });
    offline.rerender({ ...open({ messages: [sent] }), offline: true });
    expect(offline.hook.result.current.activeEdit).toBeNull();

    const gone = composer(open({ messages: [sent] }));
    act(() => {
      gone.hook.result.current.startEdit(sent);
    });
    gone.rerender(open({ messages: [] }));
    expect(gone.hook.result.current.activeEdit).toBeNull();
  });

  it("ends the edit when its bubble's key changes", () => {
    const sent = prompt("m1", "fix it", "local-1");
    const { hook, rerender } = composer(open({ messages: [sent] }));
    act(() => {
      hook.result.current.startEdit(sent);
    });
    rerender({
      ...open({ messages: [{ ...sent, client_key: "local-2" }] }),
    });
    expect(hook.result.current.activeEdit).toBeNull();
  });

  it("keeps the edit while the chat is still loading its messages", () => {
    const sent = prompt("m1", "fix it");
    const { hook, rerender } = composer(open({ messages: [sent] }));
    act(() => {
      hook.result.current.startEdit(sent);
    });
    rerender({ ...open({ messages: [] }), navigationReady: false });
    expect(hook.result.current.activeEdit).toMatchObject({ messageId: "m1" });
  });

  /** The composer with prompt m1 opened for editing. */
  function editing() {
    const sent = prompt("m1", "fix it");
    const view = composer(open({ messages: [sent] }));
    act(() => {
      view.hook.result.current.startEdit(sent);
    });
    return { ...view, sent };
  }

  it("sends the edit, marks it sending, then ends it and finishes the restart", async () => {
    const request = pendingRequest();
    jest.mocked(submitPromptEdit).mockReturnValueOnce(request.promise);
    const { hook } = editing();
    let done: Promise<void> | undefined;
    act(() => {
      done = hook.result.current.submitEdit({ ...submission, text: "fix all" });
    });
    expect(hook.result.current.activeEdit).toMatchObject({ sending: true });
    expect(submitPromptEdit).toHaveBeenCalledWith(
      expect.objectContaining({ activeSessionId: "s1" }),
      expect.objectContaining({ messageId: "m1" }),
      { ...submission, text: "fix all" },
      expect.any(Function),
    );
    await act(async () => {
      request.resolve();
      await done;
    });
    expect(hook.result.current.activeEdit).toBeNull();
    expect(finishPromptEdit).toHaveBeenCalledTimes(1);
  });

  it("gives a failed edit back for editing with its files, skills and the reason", async () => {
    jest.mocked(submitPromptEdit).mockRejectedValueOnce(new Error("conflict"));
    const { hook, input, state } = editing();
    act(() => {
      // The composer hands the text over and starts an empty one.
      hook.result.current.setComposerText("");
    });
    await act(() =>
      hook.result.current.submitEdit({
        ...submission,
        skillIds: ["s1"],
        attachments: [photo],
      }),
    );
    expect(state.skills).toEqual(["s1"]);
    expect(hook.result.current.activeEdit).toMatchObject({
      messageId: "m1",
      sending: false,
      text: "hello",
      attachments: [photo],
    });
    expect(input.setError).toHaveBeenLastCalledWith("conflict");
    expect(finishPromptEdit).not.toHaveBeenCalled();
  });

  it("goes on with the text of an edit that failed after it was closed", async () => {
    const request = pendingRequest();
    jest.mocked(submitPromptEdit).mockReturnValueOnce(request.promise);
    const { hook, sent } = editing();
    let done: Promise<void> | undefined;
    act(() => {
      done = hook.result.current.submitEdit({ ...submission, text: "fix all" });
    });
    act(() => {
      hook.result.current.setEditing(null);
    });
    await act(async () => {
      request.reject(new Error("conflict"));
      await done;
    });
    expect(hook.result.current.activeEdit).toBeNull();
    act(() => {
      hook.result.current.startEdit(sent);
    });
    expect(hook.result.current.activeEdit?.text).toBe("fix all");
    act(() => {
      hook.result.current.setEditing(null);
    });
    act(() => {
      hook.result.current.startEdit(sent);
    });
    expect(hook.result.current.activeEdit?.text).toBe("fix it");
  });

  it("sends nothing without an edit on screen", async () => {
    const { hook } = composer();
    await act(() => hook.result.current.submitEdit(submission));
    expect(submitPromptEdit).not.toHaveBeenCalled();
  });
});

describe("useChatComposer: mentions", () => {
  it("searches the workspace's files and keeps only workspace paths", async () => {
    const { hook, input } = composer();
    const found = await act(() => hook.result.current.searchMentions("app"));
    expect(input.client?.files.findFiles).toHaveBeenCalledWith("w1", "app");
    expect(found.map((candidate) => candidate.label)).toEqual(["src/app.ts"]);
    expect(JSON.stringify(found)).not.toContain("app.log");
  });

  it("does not search files for agent mentions, offline clients or without a workspace", async () => {
    const findFiles = jest.fn<Promise<FindResult>, [string, string]>(() =>
      Promise.resolve(found([])),
    );
    const { hook } = composer({ client: client(findFiles) });
    await act(() => hook.result.current.searchMentions("agent:ex"));
    expect(findFiles).not.toHaveBeenCalled();
    const offline = composer({ client: null });
    await act(() => offline.hook.result.current.searchMentions("app"));
    const navigator = new ChatNavigator();
    const none = composer({ client: client(findFiles), navigator });
    await act(() => none.hook.result.current.searchMentions("app"));
    expect(findFiles).not.toHaveBeenCalled();
  });

  it("drops a search a newer one overtook and treats a failed search as no files", async () => {
    let answer: (value: FindResult) => void = () => undefined;
    const findFiles = jest
      .fn<Promise<FindResult>, [string, string]>()
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            answer = resolve;
          }),
      )
      .mockRejectedValueOnce(new Error("down"));
    const { hook } = composer({ client: client(findFiles) });
    let older: Promise<unknown> | undefined;
    act(() => {
      older = hook.result.current.searchMentions("app");
    });
    // A failed search still offers the agents (no files).
    const newer = await act(() => hook.result.current.searchMentions(""));
    answer(found(["/workspace/app.ts"]));
    await expect(older).resolves.toEqual([]);
    expect(newer).toEqual(filterMentionCandidates("", []));
    expect(newer).not.toHaveLength(0);
  });

  it("drops results of a search whose workspace changed meanwhile, and errors reported by the server", async () => {
    const navigator = new ChatNavigator();
    navigator.request({ workspaceId: "w1" });
    let answer: (value: FindResult) => void = () => undefined;
    const findFiles = jest
      .fn<Promise<FindResult>, [string, string]>()
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            answer = resolve;
          }),
      )
      .mockResolvedValueOnce(found(["/workspace/app.ts"], "too many"));
    const { hook } = composer({ client: client(findFiles), navigator });
    let pending: Promise<unknown> | undefined;
    act(() => {
      pending = hook.result.current.searchMentions("app");
    });
    navigator.request({ workspaceId: "w2" });
    answer(found(["/workspace/app.ts"]));
    await expect(pending).resolves.toEqual([]);
    const reported = await act(() => hook.result.current.searchMentions("app"));
    expect(JSON.stringify(reported)).not.toContain("/workspace/");
  });
});
