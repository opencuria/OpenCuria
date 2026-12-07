import { act, renderHook, waitFor } from "@testing-library/react-native";
import type { HarnessMessage } from "@opencuria/chat-core/harness";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import { EMPTY_CHAT } from "../state/chat/chatSnapshot";
import { ChatNavigator, type ChatNavigationRequest } from "./chatNavigator";
import { buildConversation } from "./workspaceChat.fixtures";
import {
  useChatLifecycle,
  useChatRefresh,
  type LifecycleInput,
  type ChatHostCallbacks,
} from "./useChatLifecycle";

const session = buildHarnessSession({ id: "s1", workspace_id: "w1" });
const reply: HarnessMessage = {
  id: "m1",
  session_id: "s1",
  role: "assistant",
  content: "Done",
  parts: [],
};

function lifecycleInput(overrides: Partial<LifecycleInput> = {}) {
  const navigator = new ChatNavigator();
  const latest = {
    offline: false,
    options: {} as ChatHostCallbacks,
    workspaces: [buildWorkspace({ id: "w1", name: "API" })],
    conversations: [] as ReturnType<typeof buildConversation>[],
  };
  const controller = {
    newChat: jest.fn<Promise<void>, [string]>(() => Promise.resolve()),
    openWorkspace: jest.fn<Promise<void>, [string, string?]>(() =>
      Promise.resolve(),
    ),
    refresh: jest.fn(() => Promise.resolve()),
    subscribe: jest.fn(() => () => undefined),
    getSnapshot: jest.fn(() => EMPTY_CHAT),
  };
  const input: LifecycleInput = {
    controller,
    navigator,
    offline: false,
    saved: { saveChat: jest.fn(() => Promise.resolve()) },
    savedView: { open: jest.fn(() => Promise.resolve()) },
    loadOverview: jest.fn(() => Promise.resolve()),
    loadCatalogs: jest.fn(() => Promise.resolve()),
    setError: jest.fn(),
    latest: () => latest,
    ...overrides,
  };
  return { input, controller, navigator, latest };
}

function runLifecycle(input: LifecycleInput) {
  return renderHook(
    (props: {
      navigation: ChatNavigationRequest | null;
      input: LifecycleInput;
    }) => {
      useChatLifecycle(props.navigation, props.input);
    },
    { initialProps: { navigation: null, input } },
  );
}

describe("useChatLifecycle: loads", () => {
  it("loads the lists and catalogs per client and retires the navigation on unmount", () => {
    const { input, navigator } = lifecycleInput();
    const hook = runLifecycle(input);
    expect(input.loadOverview).toHaveBeenCalledWith();
    expect(input.loadCatalogs).toHaveBeenCalledTimes(1);
    const generation = navigator.generation;
    hook.unmount();
    expect(navigator.generation).toBe(generation + 1);
  });

  it("reloads the lists when going offline, and the catalogs when back online", () => {
    const { input } = lifecycleInput();
    const hook = runLifecycle(input);
    hook.rerender({ navigation: null, input: { ...input, offline: true } });
    expect(input.loadOverview).toHaveBeenLastCalledWith(true);
    expect(input.loadCatalogs).toHaveBeenCalledTimes(1);
    hook.rerender({ navigation: null, input: { ...input, offline: false } });
    expect(input.loadCatalogs).toHaveBeenCalledTimes(2);
    expect(input.loadOverview).toHaveBeenCalledTimes(3);
  });
});

describe("useChatLifecycle: navigations", () => {
  it("opens a requested chat and reports the completed navigation", async () => {
    const onNavigated = jest.fn();
    const { input, controller, navigator, latest } = lifecycleInput();
    latest.options = { onNavigated };
    const hook = runLifecycle(input);
    const request = navigator.request({ workspaceId: "w1", sessionId: "s1" });
    hook.rerender({ navigation: request, input });
    expect(controller.openWorkspace).toHaveBeenCalledWith("w1", "s1");
    await waitFor(() => {
      expect(onNavigated).toHaveBeenCalledWith(request);
    });
    expect(input.setError).toHaveBeenCalledWith(null);
    expect(navigator.getSnapshot().completedRevision).toBe(request.revision);
  });

  it("starts a new chat", () => {
    const { input, controller, navigator } = lifecycleInput();
    const hook = runLifecycle(input);
    hook.rerender({
      navigation: navigator.request({ workspaceId: "w1", newChat: true }),
      input,
    });
    expect(controller.newChat).toHaveBeenCalledWith("w1");
  });

  it("opens the saved copy offline, without a session for a new chat", () => {
    const { input, navigator } = lifecycleInput({ offline: true });
    const hook = runLifecycle(input);
    const offline = { ...input, offline: true };
    hook.rerender({
      navigation: navigator.request({ workspaceId: "w1", sessionId: "s1" }),
      input: offline,
    });
    hook.rerender({
      navigation: navigator.request({
        workspaceId: "w1",
        sessionId: "s1",
        newChat: true,
      }),
      input: offline,
    });
    expect(jest.mocked(input.savedView.open).mock.calls).toEqual([
      ["w1", "s1"],
      ["w1", undefined],
    ]);
  });

  it("shows why a navigation failed, unless a newer one started", async () => {
    const { input, controller, navigator } = lifecycleInput();
    controller.openWorkspace.mockRejectedValueOnce(new Error(""));
    const hook = runLifecycle(input);
    hook.rerender({
      navigation: navigator.request({ workspaceId: "w1", sessionId: "s1" }),
      input,
    });
    await waitFor(() => {
      expect(input.setError).toHaveBeenCalledWith(
        "Could not load conversations.",
      );
    });
    jest.mocked(input.setError).mockClear();
    let fail: (error: Error) => void = () => undefined;
    controller.openWorkspace.mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          fail = reject;
        }),
    );
    const stale = navigator.request({ workspaceId: "w1", sessionId: "s2" });
    hook.rerender({ navigation: stale, input });
    navigator.request({ workspaceId: "w1", sessionId: "s3" });
    await act(async () => {
      fail(new Error("Gone"));
      await Promise.resolve();
    });
    expect(input.setError).not.toHaveBeenCalled();
  });

  it("does not complete a navigation that a newer one replaced", async () => {
    const onNavigated = jest.fn();
    const { input, navigator, latest } = lifecycleInput();
    latest.options = { onNavigated };
    const hook = runLifecycle(input);
    const old = navigator.request({ workspaceId: "w1", sessionId: "s1" });
    hook.rerender({ navigation: old, input });
    navigator.request({ workspaceId: "w1", sessionId: "s2" });
    await act(() => Promise.resolve());
    expect(onNavigated).not.toHaveBeenCalled();
  });

  it("waits for a controller", () => {
    const { input, navigator } = lifecycleInput({ controller: null });
    const hook = runLifecycle(input);
    hook.rerender({
      navigation: navigator.request({ workspaceId: "w1", sessionId: "s1" }),
      input,
    });
    expect(input.savedView.open).not.toHaveBeenCalled();
  });
});

describe("useChatLifecycle: saved chats", () => {
  it("saves the chat being read with its list row", async () => {
    const { input, controller, latest } = lifecycleInput();
    controller.getSnapshot.mockReturnValue({
      ...EMPTY_CHAT,
      workspaceId: "w1",
      activeSessionId: "s1",
      activeSession: session,
      messages: [reply],
    });
    const row = buildConversation("s1", { workspace_id: "w1", title: "Row" });
    latest.conversations = [row];
    const saveChat = jest.fn(() => Promise.resolve());
    const hook = runLifecycle({ ...input, saved: { saveChat } });
    hook.unmount();
    await waitFor(() => {
      expect(saveChat).toHaveBeenCalled();
    });
    expect(JSON.stringify(saveChat.mock.calls)).toContain('"title":"Row"');
  });

  it("saves nothing offline", () => {
    const { input, controller } = lifecycleInput({ offline: true });
    runLifecycle(input);
    expect(controller.subscribe).not.toHaveBeenCalled();
  });
});

describe("useChatRefresh", () => {
  function refreshing(
    overrides: Partial<LifecycleInput> = {},
    hasClient = true,
  ) {
    const setup = lifecycleInput(overrides);
    const refreshers: (() => Promise<void>)[] = [];
    const retry = jest.fn(() => Promise.resolve());
    const hook = renderHook(() =>
      useChatRefresh({
        ...setup.input,
        hasClient,
        retry,
        registerForegroundRefresh: (refresh) => {
          refreshers.push(refresh);
          return () => undefined;
        },
      }),
    );
    // A navigation that never completed waits for a retry.
    const pending = setup.navigator.request({ workspaceId: "w1" });
    return { ...setup, hook, refreshers, retry, pending };
  }

  it("reloads lists and chat, then retries a stuck navigation", async () => {
    const onRetryNavigation = jest.fn();
    const { hook, input, controller, navigator, latest, pending } =
      refreshing();
    latest.options = { onRetryNavigation };
    await act(() => hook.result.current());
    expect(input.loadOverview).toHaveBeenCalledWith(true);
    expect(controller.refresh).toHaveBeenCalled();
    expect(navigator.getSnapshot().navigation?.revision).toBe(
      pending.revision + 1,
    );
    expect(onRetryNavigation).toHaveBeenCalled();
  });

  it("leaves a blocked navigation to its owner", async () => {
    const onRetryNavigation = jest.fn();
    const { hook, navigator, latest, pending } = refreshing();
    latest.options = { navigationBlocked: true, onRetryNavigation };
    await act(() => hook.result.current());
    expect(navigator.getSnapshot().navigation?.revision).toBe(pending.revision);
    expect(onRetryNavigation).toHaveBeenCalled();
  });

  it("reconnects offline instead of reloading", async () => {
    const { hook, input, latest, retry } = refreshing();
    latest.offline = true;
    await act(() => hook.result.current());
    expect(retry).toHaveBeenCalled();
    expect(input.loadOverview).not.toHaveBeenCalledWith(true);
  });

  it("does nothing without a client", async () => {
    const { hook, input, retry } = refreshing({}, false);
    await act(() => hook.result.current());
    expect(retry).not.toHaveBeenCalled();
    expect(input.loadOverview).not.toHaveBeenCalledWith(true);
  });

  it("refreshes lists, chat, catalogs and the host in the foreground", async () => {
    const onForegroundRefresh = jest.fn(() => Promise.resolve());
    const { refreshers, input, controller, latest } = refreshing();
    latest.options = { onForegroundRefresh };
    await act(() => refreshers.at(-1)?.() ?? Promise.resolve());
    expect(input.loadOverview).toHaveBeenCalledWith(true);
    expect(controller.refresh).toHaveBeenCalled();
    expect(input.loadCatalogs).toHaveBeenCalledTimes(1);
    expect(onForegroundRefresh).toHaveBeenCalled();
    latest.offline = true;
    controller.refresh.mockClear();
    await act(() => refreshers.at(-1)?.() ?? Promise.resolve());
    expect(controller.refresh).not.toHaveBeenCalled();
  });
});
