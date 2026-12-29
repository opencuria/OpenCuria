/** What the composer shows besides its text: messages on their way and notices. */
import { act } from "@testing-library/react-native";
import {
  harnessMessageIn,
  type HarnessMessage,
} from "@opencuria/chat-core/harness";
import { ConnectionError } from "@opencuria/client/connection";
import {
  SHOW_SENDING_AFTER_MS,
  type MessageServer,
} from "../state/messageOutbox";
import { showToast } from "../ui/toast";
import {
  buildSteer,
  composer,
  controller,
  message,
  open,
  prompt,
} from "./useChatComposer.fixtures";

jest.mock("../platform/pickers", () => ({ uploadAttachments: jest.fn() }));
jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

beforeEach(() => jest.clearAllMocks());

describe("useChatComposer: queue and notice", () => {
  it("offers the outgoing queue and the run notice once the chat is shown", () => {
    const steer = buildSteer({ content: "also this" });
    const failed: HarnessMessage = {
      ...message("a1", "assistant", ""),
      session_id: "s1",
      error: "model overloaded",
    };
    const { hook, input } = composer({
      ...open({
        messages: [failed],
        steers: [steer],
      }),
    });
    expect(hook.result.current.outgoing).toMatchObject({
      steers: [steer],
      canSendNow: true,
    });
    expect(hook.result.current.notice?.notice).toMatchObject({
      messageId: "a1",
      text: "model overloaded",
      tone: "error",
    });
    const dismiss = hook.result.current.notice?.onDismiss;
    act(() => {
      void dismiss?.("a1");
    });
    expect(input.controller?.dismissNotice).toHaveBeenCalledWith("a1");
  });

  it("shows a message that takes long to reach the server, once", async () => {
    jest.useFakeTimers();
    const { hook, input, rerender } = composer();
    const message = {
      kind: "steer" as const,
      sessionId: "s1",
      input: harnessMessageIn("Use pnpm", {}),
    };
    let arrive: () => void = () => undefined;
    let sent: Promise<unknown> | undefined;
    act(() => {
      sent = input.outbox.deliver(
        {
          harness: {} as MessageServer["harness"],
          knowsMessageIds: () => Promise.resolve(true),
          isGone: () => false,
        },
        message,
        () =>
          new Promise<void>((resolve) => {
            arrive = resolve;
          }),
      );
    });
    expect(hook.result.current.outgoing?.sending).toEqual([]);
    act(() => {
      jest.advanceTimersByTime(SHOW_SENDING_AFTER_MS);
    });
    expect(hook.result.current.outgoing?.sending).toMatchObject([
      { content: "Use pnpm" },
    ]);
    // The queue has it before the request is answered.
    const queued = buildSteer({ content: "Use pnpm" });
    rerender(open({ steers: [queued] }));
    expect(hook.result.current.outgoing).toMatchObject({
      steers: [queued],
      sending: [],
    });
    await act(async () => {
      arrive();
      await sent;
    });
    expect(hook.result.current.outgoing?.sending).toEqual([]);
    jest.useRealTimers();
  });

  it("shows every message on its way offline, where the transcript lacks it", async () => {
    const { hook, input, rerender } = composer({ offline: true });
    const message = {
      kind: "send" as const,
      sessionId: "s1",
      input: harnessMessageIn("Use pnpm", {}),
    };
    let fail: (error: Error) => void = () => undefined;
    let sent: Promise<unknown> | undefined;
    act(() => {
      sent = input.outbox
        .deliver(
          {
            harness: {} as MessageServer["harness"],
            knowsMessageIds: () => Promise.resolve(true),
            isGone: () => false,
          },
          message,
          () =>
            new Promise<void>((_, reject) => {
              fail = reject;
            }),
        )
        .catch(() => undefined);
    });
    expect(hook.result.current.outgoing?.sending).toMatchObject([
      { content: "Use pnpm" },
    ]);
    // Online the transcript shows it in its place.
    rerender({ offline: false });
    expect(hook.result.current.outgoing?.sending).toEqual([]);
    rerender({ offline: true });
    await act(async () => {
      fail(new ConnectionError());
      await sent;
    });
    expect(hook.result.current.outgoing?.sending).toEqual([]);
    expect(input.outbox.takeBack("s1").text).toBe("Use pnpm");
  });

  it("follows the run notice and stays as it is while a reply streams", () => {
    const reply = message("a1", "assistant", "On it");
    const chat = open({ messages: [reply] });
    const { hook, renders } = composer(chat);
    const before = renders();
    act(() => {
      chat.transcript.publish({ messages: [{ ...reply, content: "On it." }] });
    });
    expect(renders()).toBe(before);
    const failed = { ...reply, error: "model overloaded" };
    act(() => {
      chat.transcript.publish({ messages: [failed] });
    });
    const shown = hook.result.current.notice?.notice;
    expect(shown).toMatchObject({ messageId: "a1", text: "model overloaded" });
    act(() => {
      chat.transcript.publish({ messages: [{ ...failed, content: "" }] });
    });
    expect(hook.result.current.notice?.notice).toBe(shown);
    act(() => {
      chat.transcript.publish({ messages: [prompt("m2", "again")] });
    });
    expect(hook.result.current.notice?.notice).toBeNull();
  });

  it("offers no notice offline, and nothing before the chat is shown or without a controller", () => {
    expect(
      composer({ offline: true }).hook.result.current.notice,
    ).toBeUndefined();
    expect(
      composer({ navigationReady: false }).hook.result.current.notice,
    ).toBeUndefined();
    expect(
      composer({ controller: null }).hook.result.current.outgoing,
    ).toBeUndefined();
    expect(
      composer({ chatUnavailable: true }).hook.result.current.outgoing,
    ).toMatchObject({
      canSendNow: false,
    });
  });

  it("withdraws, sends, reschedules, edits and deletes queued messages", async () => {
    const { hook, input } = composer();
    const at = new Date("2026-12-09T09:00:00Z");
    await act(async () => {
      await hook.result.current.outgoing?.onSendNow("m1");
      await hook.result.current.outgoing?.onReschedule("m1", at);
      await hook.result.current.outgoing?.onDelete("m2");
      await hook.result.current.outgoing?.onEdit("m3");
      await hook.result.current.outgoing?.onWithdrawSteer("q1");
    });
    expect(input.controller?.sendScheduledNow).toHaveBeenCalledWith("m1");
    expect(input.controller?.reschedule).toHaveBeenCalledWith("m1", at);
    expect(input.controller?.deleteScheduled).toHaveBeenCalledWith("m2");
    expect(input.controller?.withdrawScheduled).toHaveBeenCalledWith("m3");
    expect(input.controller?.withdrawSteer).toHaveBeenCalledWith("q1");
  });

  it("turns a failed queue action into a toast with a fallback text", async () => {
    const failing = controller();
    failing.sendScheduledNow.mockRejectedValueOnce(new Error(""));
    failing.withdrawSteer.mockRejectedValueOnce(new Error("gone"));
    const { hook } = composer({ controller: failing });
    await act(async () => {
      await hook.result.current.outgoing?.onSendNow("m1");
      await hook.result.current.outgoing?.onWithdrawSteer("q1");
    });
    expect(showToast).toHaveBeenCalledWith({
      title: "Couldn’t send the message",
      message: "Please try again.",
      tone: "error",
    });
    expect(showToast).toHaveBeenCalledWith({
      title: "Couldn’t withdraw the message",
      message: "gone",
      tone: "error",
    });
  });
});
