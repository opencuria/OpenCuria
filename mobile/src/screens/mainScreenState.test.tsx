import { AppState, type AppStateStatus } from "react-native";
import { act, renderHook, waitFor } from "@testing-library/react-native";
import { createClient } from "@opencuria/client/client";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import type { NotificationTarget } from "../notifications/target";
import {
  buildConversation,
  buildRecentEntry,
} from "../workspaceChat/workspaceChat.fixtures";
import {
  newChatWorkspace,
  toolsAvailable,
  useAgentCatalog,
  useClientResources,
  useMainActions,
  useNotificationNavigation,
  useViewedNotification,
  useWidgetAppsRequest,
} from "./mainScreenState";

const mockViewed: (string | null)[] = [];
jest.mock("../notifications/native", () => ({
  setViewedNotificationSession: (id: string | null) => mockViewed.push(id),
}));
const mockReleased: string[] = [];
jest.mock("../tools/terminal/terminalSession", () => ({
  releaseTerminalSessions: () => mockReleased.push("terminal"),
  leaveTerminalSessions: () => mockReleased.push("terminal kept"),
}));
jest.mock("../tools/git/gitController", () => ({
  releaseGitControllers: () => mockReleased.push("git"),
}));
const mockToasts: unknown[] = [];
jest.mock("../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));
const mockWidget = { appsRequested: false, consumeAppsRequest: jest.fn() };
jest.mock("../widgets/AppsWidgetProvider", () => ({
  useAppsWidgetRequests: () => mockWidget,
}));
const mockNotifications = {
  target: null as NotificationTarget | null,
  consumeTarget: jest.fn(),
};
jest.mock("../notifications/NotificationContext", () => ({
  useNotifications: () => ({
    state: { target: mockNotifications.target },
    controller: { consumeTarget: mockNotifications.consumeTarget },
  }),
}));

const IDS = {
  deviceId: "11111111-1111-4111-8111-111111111111",
  organizationId: "22222222-2222-4222-8222-222222222222",
  workspaceId: "44444444-4444-4444-8444-444444444444",
  sessionId: "33333333-3333-4333-8333-333333333333",
};
const target: NotificationTarget = { ...IDS };

/** A client whose REST answers come from `answer` (url -> status and body). */
function restClient(
  answer: (url: string, method: string) => [number, unknown],
) {
  const requests: string[] = [];
  const client = createClient({
    apiBaseUrl: "https://oc.test/api/v1",
    wsBaseUrl: "https://oc.test",
    getAccessToken: () => "access",
    getRefreshToken: () => "refresh",
    setTokens: jest.fn(),
    getOrganizationId: () => IDS.organizationId,
    onAuthenticationExpired: jest.fn(),
    fetch: (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : input.toString();
      const method = init?.method ?? "GET";
      requests.push(`${method} ${url.replace("https://oc.test/api/v1", "")}`);
      const [status, body] = answer(url, method);
      return Promise.resolve(
        new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
      );
    },
  });
  return { client, requests };
}

beforeEach(() => {
  mockViewed.length = 0;
  mockReleased.length = 0;
  mockToasts.length = 0;
  mockWidget.appsRequested = false;
  mockNotifications.target = null;
  jest.clearAllMocks();
});

describe("useClientResources", () => {
  it("closes terminals with the session and leaves them to screens that return", () => {
    const { client } = restClient(() => [200, {}]);
    const disposers = new Set<() => void>();
    const register = jest.fn((dispose: () => void) => {
      disposers.add(dispose);
      return () => disposers.delete(dispose);
    });
    const hook = renderHook(
      (props: { client: typeof client | null }) => {
        useClientResources(props.client, register);
      },
      { initialProps: { client } },
    );
    for (const dispose of disposers) dispose();
    expect(mockReleased).toEqual(["terminal", "git"]);
    hook.rerender({ client: null });
    expect(disposers.size).toBe(0);
    expect(mockReleased).toEqual(["terminal", "git", "terminal kept", "git"]);
    hook.rerender({ client: null });
    expect(register).toHaveBeenCalledTimes(1);
  });
});

describe("useViewedNotification", () => {
  it("hides the notifications of the chat on screen while it shows", () => {
    const hook = renderHook(
      (props: { id: string | null }) => {
        useViewedNotification(props.id);
      },
      { initialProps: { id: "s1" } },
    );
    hook.rerender({ id: "s2" });
    hook.unmount();
    expect(mockViewed).toEqual(["s1", null, "s2", null]);
  });

  it("takes away what arrived while the app was in the background", () => {
    const listeners: ((state: AppStateStatus) => void)[] = [];
    const remove = jest.fn();
    jest
      .spyOn(AppState, "addEventListener")
      .mockImplementation((_event, listener) => {
        listeners.push(listener);
        return { remove };
      });
    mockViewed.length = 0;
    const hook = renderHook(() => {
      useViewedNotification("s1");
    });
    for (const listener of listeners) {
      listener("background");
      listener("active");
    }
    expect(mockViewed).toEqual(["s1", "s1"]);
    hook.unmount();
    expect(remove).toHaveBeenCalledTimes(1);
    jest.restoreAllMocks();
  });
});

describe("useWidgetAppsRequest", () => {
  it("opens every app once the widget asks for them", () => {
    const setSheet = jest.fn();
    const hook = renderHook(() => {
      useWidgetAppsRequest(setSheet);
    });
    expect(setSheet).not.toHaveBeenCalled();
    mockWidget.appsRequested = true;
    hook.rerender({});
    expect(mockWidget.consumeAppsRequest).toHaveBeenCalledTimes(1);
    expect(setSheet).toHaveBeenCalledWith("apps");
  });
});

describe("useNotificationNavigation", () => {
  type Host = Parameters<typeof useNotificationNavigation>[0];

  function navigationHost(
    client: Host["client"],
    overrides: Partial<Host> = {},
  ): Host {
    return {
      client,
      loading: false,
      offline: false,
      session: { organizationId: IDS.organizationId },
      navigationRevision: () => 1,
      setWorkspaces: jest.fn(),
      setSheet: jest.fn(),
      setAttachments: jest.fn(),
      requestNavigation: jest.fn(),
      setError: jest.fn(),
      ...overrides,
    };
  }
  const workspace = buildWorkspace({ id: IDS.workspaceId });
  const answers =
    (sessions: unknown[], workspaceStatus = 200) =>
    (url: string): [number, unknown] =>
      url.includes("/sessions")
        ? [200, sessions]
        : [workspaceStatus, workspaceStatus === 200 ? workspace : {}];

  it("opens the chat a notification points to, after checking it over REST", async () => {
    mockNotifications.target = target;
    const { client, requests } = restClient(answers([{ id: IDS.sessionId }]));
    const chat = navigationHost(client);
    renderHook(() => {
      useNotificationNavigation(chat, 0);
    });
    await waitFor(() => {
      expect(chat.requestNavigation).toHaveBeenCalledWith(IDS.workspaceId, {
        sessionId: IDS.sessionId,
        notificationTarget: target,
      });
    });
    expect(requests.some((line) => line.includes(IDS.workspaceId))).toBe(true);
    expect(chat.setSheet).toHaveBeenCalledWith(null);
    expect(chat.setAttachments).toHaveBeenCalledWith([]);
    // The owner joins the list unless it is listed already.
    const update = jest.mocked(chat.setWorkspaces).mock.calls[0]?.[0];
    if (typeof update !== "function") throw new Error("No list update.");
    expect(update([])).toEqual([workspace]);
    const listed = [workspace];
    expect(update(listed)).toBe(listed);
  });

  it("consumes a notification whose conversation is gone", async () => {
    mockNotifications.target = target;
    const { client } = restClient(answers([{ id: "other" }]));
    const chat = navigationHost(client);
    renderHook(() => {
      useNotificationNavigation(chat, 0);
    });
    await waitFor(() => {
      expect(chat.setError).toHaveBeenCalledWith(
        "This notification's conversation is no longer available.",
      );
    });
    expect(mockNotifications.consumeTarget).toHaveBeenCalledWith(target);
    expect(chat.requestNavigation).not.toHaveBeenCalled();
  });

  it("does not open another account's workspace", async () => {
    mockNotifications.target = target;
    const { client } = restClient(answers([{ id: IDS.sessionId }], 403));
    const chat = navigationHost(client);
    renderHook(() => {
      useNotificationNavigation(chat, 0);
    });
    await waitFor(() => {
      expect(mockNotifications.consumeTarget).toHaveBeenCalledWith(target);
    });
    expect(chat.requestNavigation).not.toHaveBeenCalled();
  });

  it("asks to retry when the server stays away", async () => {
    jest.useFakeTimers();
    mockNotifications.target = target;
    const { client } = restClient(answers([], 503));
    const chat = navigationHost(client);
    renderHook(() => {
      useNotificationNavigation(chat, 0);
    });
    // A server that restarts is asked again for a while.
    await act(() => jest.advanceTimersByTimeAsync(10_000));
    expect(chat.setError).not.toHaveBeenCalled();
    await act(() => jest.advanceTimersByTimeAsync(60_000));
    expect(chat.setError).toHaveBeenCalledWith(
      "Could not open this conversation. Check your connection and retry.",
    );
    expect(mockNotifications.consumeTarget).not.toHaveBeenCalled();
    jest.useRealTimers();
  });

  it("waits for the notification's organization, a loaded screen and a connection", () => {
    mockNotifications.target = target;
    const { client, requests } = restClient(answers([{ id: IDS.sessionId }]));
    for (const overrides of [
      { session: { organizationId: "other-org" } },
      { loading: true },
      { offline: true },
      { client: null },
    ])
      renderHook(() => {
        useNotificationNavigation(navigationHost(client, overrides), 0);
      });
    expect(requests).toEqual([]);
  });

  it("drops the answer when a newer navigation started meanwhile", async () => {
    mockNotifications.target = target;
    const { client } = restClient(answers([{ id: IDS.sessionId }]));
    let revision = 1;
    const chat = navigationHost(client, {
      navigationRevision: () => revision,
    });
    renderHook(() => {
      useNotificationNavigation(chat, 0);
    });
    revision = 2;
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(chat.requestNavigation).not.toHaveBeenCalled();
    expect(chat.setError).not.toHaveBeenCalled();
  });
});

describe("useMainActions", () => {
  type Host = Parameters<typeof useMainActions>[0];
  const running = buildWorkspace({ id: "w1", status: "running" });
  const stopped = buildWorkspace({ id: "w2", status: "stopped" });
  const removed = buildWorkspace({ id: "w3", status: "deleted" });
  const previewed = buildWorkspace({ id: "w4", access: "previews" });

  function actionsHost(overrides: Partial<Host> = {}): Host {
    return {
      client: null,
      workspaces: [running, stopped, removed, previewed],
      offline: false,
      conversations: [],
      openConversation: jest.fn(),
      setAttachments: jest.fn(),
      setSheet: jest.fn(),
      setError: jest.fn(),
      requestNavigation: jest.fn(),
      loadOverview: jest.fn(() => Promise.resolve()),
      ...overrides,
    };
  }
  const actions = (chat: Host, setDrawerError = jest.fn()) =>
    renderHook(() => useMainActions(chat, setDrawerError)).result.current;

  it("opens a sidebar chat of a known workspace, also offline without it", () => {
    const setDrawerError = jest.fn();
    const chat = actionsHost();
    const row = buildConversation("s1", { workspace_id: "w1" });
    actions(chat, setDrawerError).openConversation(row);
    expect(chat.openConversation).toHaveBeenCalledWith(row);
    expect(setDrawerError).toHaveBeenCalledWith(null);
    const unknown = buildConversation("s2", { workspace_id: "gone" });
    actions(chat, setDrawerError).openConversation(unknown);
    expect(setDrawerError).toHaveBeenLastCalledWith(
      "This conversation’s workspace is no longer available.",
    );
    expect(chat.openConversation).toHaveBeenCalledTimes(1);
    const offline = actionsHost({ offline: true });
    actions(offline).openConversation(unknown);
    expect(offline.openConversation).toHaveBeenCalledWith(unknown);
  });

  it("opens a scheduled run's chat unless its workspace is gone or unshared", () => {
    const chat = actionsHost();
    const { openRunChat } = actions(chat);
    openRunChat("w2", "s9");
    expect(chat.requestNavigation).toHaveBeenCalledWith("w2", {
      sessionId: "s9",
    });
    expect(chat.setSheet).toHaveBeenCalledWith(null);
    expect(chat.setError).toHaveBeenCalledWith(null);
    openRunChat("w3", "s9");
    openRunChat("missing", "s9");
    openRunChat("w4", "s9");
    expect(chat.requestNavigation).toHaveBeenCalledTimes(1);
    expect(mockToasts).toEqual([
      expect.objectContaining({ title: "Chat unavailable", tone: "error" }),
      expect.objectContaining({ title: "Chat unavailable", tone: "error" }),
      expect.objectContaining({ title: "Chat unavailable", tone: "error" }),
    ]);
  });

  it("marks the unread chats of running workspaces read and reloads", async () => {
    const { client, requests } = restClient(() => [200, {}]);
    const chat = actionsHost({
      client,
      conversations: [
        buildConversation("a", { workspace_id: "w1", unread: true }),
        buildConversation("b", { workspace_id: "w1", unread: false }),
        buildConversation("c", { workspace_id: "w2", unread: true }),
      ],
    });
    await actions(chat).markAllRead();
    expect(requests.filter((line) => line.startsWith("POST"))).toEqual([
      expect.stringContaining("/a/"),
    ]);
    expect(chat.loadOverview).toHaveBeenCalledWith(true);
  });

  it("explains a failed mark-all-read", async () => {
    const { client } = restClient(() => [500, { detail: "" }]);
    const setDrawerError = jest.fn();
    const chat = actionsHost({
      client,
      conversations: [
        buildConversation("a", { workspace_id: "w1", unread: true }),
      ],
    });
    await actions(chat, setDrawerError).markAllRead();
    expect(setDrawerError).toHaveBeenCalledWith(expect.any(String));
    expect(chat.loadOverview).not.toHaveBeenCalled();
    // Without a client (signed out meanwhile) there is nothing to mark.
    const signedOut = actionsHost({
      conversations: [
        buildConversation("a", { workspace_id: "w1", unread: true }),
      ],
    });
    await actions(signedOut, setDrawerError).markAllRead();
    expect(setDrawerError).toHaveBeenCalledTimes(1);
    expect(signedOut.loadOverview).not.toHaveBeenCalled();
  });
});

describe("useAgentCatalog", () => {
  it("offers the catalogs and the recent models' ids", () => {
    const catalog = {
      engines: [],
      models: [],
      engineModels: {},
      agentConfigs: [],
      recentModels: [buildRecentEntry("gpt-5"), buildRecentEntry("opus")],
      catalogError: "Offline",
    };
    expect(renderHook(() => useAgentCatalog(catalog)).result.current).toEqual({
      engines: [],
      models: [],
      engineModels: {},
      agentConfigs: [],
      recentModelIds: ["gpt-5", "opus"],
      error: "Offline",
    });
  });
});

describe("newChatWorkspace", () => {
  type Host = Parameters<typeof newChatWorkspace>[0];
  const workspace = buildWorkspace({
    id: "w1",
    name: "API",
    status: "running",
  });
  const host = (overrides: Partial<Host> = {}): Host => ({
    workspace,
    offline: false,
    navigation: null,
    workspaces: [workspace, buildWorkspace({ id: "w2", name: "Web" })],
    moveNewChat: jest.fn(),
    chat: { activeSessionId: null },
    ...overrides,
  });

  it("lets a new chat pick another workspace", () => {
    const chat = host();
    const picker = newChatWorkspace(chat);
    expect(picker?.name).toBe("API");
    expect(picker?.actions.map(({ id }) => id)).toEqual(
      expect.arrayContaining(["w1", "w2"]),
    );
    expect(picker?.onSelect).toBe(chat.moveNewChat);
  });

  it("keeps the workspace of a chat that started, offline or without one", () => {
    expect(
      newChatWorkspace(host({ chat: { activeSessionId: "s1" } })),
    ).toBeUndefined();
    expect(
      newChatWorkspace(
        host({
          navigation: { workspaceId: "w1", sessionId: "s1", revision: 1 },
        }),
      ),
    ).toBeUndefined();
    expect(newChatWorkspace(host({ offline: true }))).toBeUndefined();
    expect(newChatWorkspace(host({ workspace: null }))).toBeUndefined();
  });
});

describe("toolsAvailable", () => {
  const ready = buildWorkspace({ status: "running", runner_online: true });

  it("needs a running workspace on an online runner, online and settled", () => {
    expect(
      toolsAvailable({
        workspace: ready,
        offline: false,
        isTransitioning: false,
      }),
    ).toBe(true);
    for (const chat of [
      { workspace: ready, offline: true, isTransitioning: false },
      { workspace: ready, offline: false, isTransitioning: true },
      { workspace: null, offline: false, isTransitioning: false },
      {
        workspace: { ...ready, runner_online: false },
        offline: false,
        isTransitioning: false,
      },
      {
        workspace: { ...ready, status: "stopped" as const },
        offline: false,
        isTransitioning: false,
      },
      // Shared for its web previews only.
      {
        workspace: { ...ready, access: "previews" as const },
        offline: false,
        isTransitioning: false,
      },
    ])
      expect(toolsAvailable(chat)).toBe(false);
  });
});
