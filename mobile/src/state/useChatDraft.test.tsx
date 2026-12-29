import { act, renderHook, waitFor } from "@testing-library/react-native";
import { AppState } from "react-native";
import type { ChatInputScope } from "@opencuria/chat-core/chatInputCache";
import type { SavedDraft } from "../offline/offlineStore";
import { chatDraftStore } from "./chatDrafts";
import { useChatDraft } from "./useChatDraft";
import { actAsync } from "../ui/testing.fixtures";

function account(saved: SavedDraft[] = []) {
  let release: () => void = () => undefined;
  const loaded = new Promise<void>((resolve) => {
    release = resolve;
  });
  return {
    release,
    loadDrafts: jest.fn(async () => {
      await loaded;
      return saved;
    }),
    saveDrafts: jest.fn<Promise<void>, [SavedDraft[]]>(() => Promise.resolve()),
  };
}

const newChat: ChatInputScope = { workspaceId: "w1" };
const chat: ChatInputScope = { workspaceId: "w1", sessionId: "s1" };

function renderDraft(
  device: ReturnType<typeof account>,
  scope: ChatInputScope | null,
  addSkills: (skillIds: string[]) => void = jest.fn(),
) {
  return renderHook(
    ({ current }: { current: ChatInputScope | null }) =>
      useChatDraft(chatDraftStore(device), current, addSkills),
    { initialProps: { current: scope } },
  );
}

it("shows each chat's own draft again", () => {
  const device = account();
  device.release();
  const view = renderDraft(device, newChat);

  act(() => {
    view.result.current.setDraft("idea");
  });
  view.rerender({ current: chat });
  expect(view.result.current.draft).toBe("");
  act(() => {
    view.result.current.setDraft((text) => `${text}reply`);
  });

  view.rerender({ current: newChat });
  expect(view.result.current.draft).toBe("idea");
  view.rerender({ current: { ...chat, harnessId: "claude" } });
  expect(view.result.current.draft).toBe("");
  view.rerender({ current: chat });
  expect(view.result.current.draft).toBe("reply");
});

it("moves the draft along with the next chat a rule allows", () => {
  const device = account();
  device.release();
  const view = renderDraft(device, newChat);
  act(() => {
    view.result.current.setDraft("carried");
  });

  act(() => {
    view.result.current.followNext((_from, to) => to.harnessId === "claude");
  });
  const claude = { ...newChat, harnessId: "claude" as const };
  view.rerender({ current: claude });
  expect(view.result.current.draft).toBe("carried");

  // The rule applied once; the draft left the native new chat.
  view.rerender({ current: newChat });
  expect(view.result.current.draft).toBe("");
  view.rerender({ current: claude });
  expect(view.result.current.draft).toBe("carried");

  let withdraw = (): void => undefined;
  act(() => {
    withdraw = view.result.current.followNext(() => true);
  });
  withdraw();
  view.rerender({ current: chat });
  expect(view.result.current.draft).toBe("");
  act(() => {
    view.result.current.setDraft("typed here");
    view.result.current.followNext(() => true);
  });
  // It goes on after the draft that is there.
  view.rerender({ current: claude });
  expect(view.result.current.draft).toBe("carried\n\ntyped here");
});

it("shows saved drafts once loaded, unless something was typed", async () => {
  const saved = [
    {
      key: "chat-input-w1-default-native",
      text: "saved idea",
      editedAt: new Date().toISOString(),
    },
    {
      key: "chat-input-w1-s1-native",
      text: "saved reply",
      editedAt: new Date().toISOString(),
    },
  ];
  const quiet = account(saved);
  const view = renderDraft(quiet, newChat);
  expect(view.result.current.draft).toBe("");
  await actAsync(() => {
    quiet.release();
  });
  expect(view.result.current.draft).toBe("saved idea");

  const busy = account(saved);
  const typing = renderDraft(busy, chat);
  act(() => {
    typing.result.current.setDraft("typed first");
  });
  await actAsync(() => {
    busy.release();
  });
  expect(typing.result.current.draft).toBe("typed first");
});

it("saves when the app leaves the foreground and on unmount", async () => {
  const listeners: ((state: string) => void)[] = [];
  jest
    .spyOn(AppState, "addEventListener")
    .mockImplementation((_type, listener) => {
      listeners.push(listener as (state: string) => void);
      return { remove: jest.fn() };
    });
  const device = account();
  device.release();
  const view = renderDraft(device, chat);
  act(() => {
    view.result.current.setDraft("almost done");
  });

  act(() => {
    listeners.forEach((listener) => {
      listener("background");
    });
  });
  await waitFor(() => {
    expect(device.saveDrafts).toHaveBeenCalledWith([
      expect.objectContaining({
        key: "chat-input-w1-s1-native",
        text: "almost done",
      }),
    ]);
  });

  act(() => {
    view.result.current.setDraft("");
  });
  view.unmount();
  await waitFor(() => {
    expect(device.saveDrafts).toHaveBeenLastCalledWith([]);
  });
});

it("adds to the draft of a chat that is not on screen without hiding its saved text", async () => {
  const device = account([
    {
      key: "chat-input-w1-s1-native",
      text: "Saved reply",
      editedAt: new Date().toISOString(),
    },
  ]);
  const view = renderDraft(device, newChat);
  let edited!: Promise<void>;
  act(() => {
    edited = view.result.current.editDraft(
      chat,
      (text) => `${text}\nDictated.`,
    );
  });
  device.release();
  await act(() => edited);
  expect(view.result.current.draft).toBe("");
  expect(device.saveDrafts).toHaveBeenLastCalledWith([
    expect.objectContaining({
      key: "chat-input-w1-s1-native",
      text: "Saved reply\nDictated.",
    }),
  ]);
  view.rerender({ current: chat });
  expect(view.result.current.draft).toBe("Saved reply\nDictated.");

  // The chat on screen changes as if typed.
  await act(() =>
    view.result.current.editDraft(chat, (text) => `${text} More.`),
  );
  expect(view.result.current.draft).toBe("Saved reply\nDictated. More.");
});

describe("text that was sent but did not get through", () => {
  it("goes on in the chat on screen below what was typed since", () => {
    const device = account();
    device.release();
    const view = renderDraft(device, chat);
    const { outbox } = chatDraftStore(device);
    const held = outbox.hold("s1", "Run the tests");
    act(() => {
      view.result.current.setDraft("And lint ");
    });
    act(() => {
      held.giveBack();
    });
    expect(view.result.current.draft).toBe("And lint\n\nRun the tests");
    expect(outbox.takeBack("s1").text).toBe("");
  });

  it("waits for its chat, also for a new one", async () => {
    const device = account();
    const view = renderDraft(device, chat);
    const { outbox } = chatDraftStore(device);
    act(() => {
      outbox.hold("new:w1", "Start here").giveBack();
      outbox.hold("s2", "Elsewhere").giveBack();
    });
    await actAsync(() => {
      device.release();
    });
    expect(view.result.current.draft).toBe("");

    view.rerender({ current: newChat });
    await actAsync(() => undefined);
    expect(view.result.current.draft).toBe("Start here");
    view.rerender({ current: null });
    await actAsync(() => undefined);
    expect(view.result.current.draft).toBe("");
    view.rerender({ current: { workspaceId: "w1", sessionId: "s2" } });
    await actAsync(() => undefined);
    expect(view.result.current.draft).toBe("Elsewhere");
  });

  it("brings its skills along, only into its own chat", () => {
    const device = account();
    device.release();
    const addSkills = jest.fn();
    const view = renderDraft(device, newChat, addSkills);
    const { outbox } = chatDraftStore(device);
    act(() => {
      outbox.hold("s1", "Use pnpm", ["skill-1"]).giveBack();
      outbox.hold("s1", "Add tests", ["skill-1", "skill-2"]).giveBack();
      outbox.hold("new:w1", "Plain").giveBack();
    });
    expect(view.result.current.draft).toBe("Plain");
    expect(addSkills).not.toHaveBeenCalled();
    view.rerender({ current: chat });
    return waitFor(() => {
      expect(view.result.current.draft).toBe("Use pnpm\n\nAdd tests");
      expect(addSkills.mock.calls).toEqual([[["skill-1", "skill-2"]]]);
    });
  });

  it("leaves again once the chat shows the message", () => {
    const device = account();
    device.release();
    const view = renderDraft(device, chat);
    const { outbox } = chatDraftStore(device);
    act(() => {
      outbox.hold("s1", "Run the tests", [], ["sent-1"]).giveBack();
      view.result.current.setDraft("Run the tests\n\nAnd lint");
    });
    expect(view.result.current.draft).toBe("Run the tests\n\nAnd lint");
    act(() => {
      outbox.settle(["s1"], new Set(["sent-1"]));
    });
    expect(view.result.current.draft).toBe("And lint");
  });
});
