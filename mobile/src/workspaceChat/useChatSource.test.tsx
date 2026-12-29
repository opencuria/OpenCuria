import { AppState } from "react-native";
import { act, renderHook } from "@testing-library/react-native";
import { createClient } from "@opencuria/client/client";
import { EMPTY_CHAT } from "../state/chat/chatSnapshot";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import type { ChatController } from "../state/chat/chatController";
import type { ChatControllerOptions } from "../state/chat/chatStore";
import { showToast } from "../ui/toast";
import { useChatSource } from "./useChatSource";

type ResumeCallbacks = Parameters<ChatController["resumeMessages"]>;

interface MockController {
  client: unknown;
  isVisible: () => boolean;
  onRunSent: NonNullable<ChatControllerOptions["onRunSent"]>;
  onMoved: NonNullable<ChatControllerOptions["onMoved"]>;
  outbox: NonNullable<ChatControllerOptions["outbox"]>;
  knowsMessageIds: NonNullable<ChatControllerOptions["knowsMessageIds"]>;
  /** Told why a message of an earlier start did not get through. */
  resumed: ResumeCallbacks[];
  snapshot: object;
  listeners: Set<() => void>;
  disposed: number;
}
const mockControllers: MockController[] = [];
jest.mock("../state/chat/chatController", () => ({
  ChatController: class {
    readonly state: MockController;
    constructor(client: unknown, options: Required<ChatControllerOptions>) {
      this.state = {
        client,
        isVisible: options.isVisible,
        onRunSent: options.onRunSent,
        onMoved: options.onMoved,
        outbox: options.outbox,
        knowsMessageIds: options.knowsMessageIds,
        resumed: [],
        snapshot: { live: true },
        listeners: new Set(),
        disposed: 0,
      };
      mockControllers.push(this.state);
    }
    subscribe = (listener: () => void) => {
      this.state.listeners.add(listener);
      return () => this.state.listeners.delete(listener);
    };
    getSnapshot = () => this.state.snapshot;
    resumeMessages(...callbacks: ResumeCallbacks) {
      this.state.resumed.push(callbacks);
      return Promise.resolve();
    }
    dispose() {
      this.state.disposed += 1;
    }
  },
}));
jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));
const mockAccounts: string[] = [];
jest.mock("../offline/offlineStore", () => ({
  offlineStore: () => ({
    account: (scope: string) => {
      mockAccounts.push(scope);
      return {
        scope,
        loadChat: jest.fn(),
        markOpened: jest.fn(),
        loadDrafts: () => Promise.resolve([]),
        saveDrafts: () => Promise.resolve(),
      };
    },
  }),
}));

const makeClient = (server: string) =>
  createClient({
    apiBaseUrl: `${server}/api/v1`,
    wsBaseUrl: server,
    getAccessToken: () => "access",
    getRefreshToken: () => "refresh",
    setTokens: jest.fn(),
    getOrganizationId: () => "org",
    onAuthenticationExpired: jest.fn(),
    fetch: () => Promise.reject(new Error("No requests in this test.")),
  });
const first = makeClient("https://a.test");
const second = makeClient("https://b.test");

interface Props {
  client: typeof first | null;
  userId: number | undefined;
  offline: boolean;
  onRunSent?: ChatControllerOptions["onRunSent"];
  onMoved?: ChatControllerOptions["onMoved"];
  onResumed?: NonNullable<ResumeCallbacks[1]>;
}

function source(initialProps: Partial<Props> = {}) {
  const disposers = new Set<() => void>();
  const hook = renderHook(
    (props: Props) =>
      useChatSource({
        ...props,
        organizationId: "org",
        registerResource: (dispose) => {
          disposers.add(dispose);
          return () => disposers.delete(dispose);
        },
      }),
    {
      initialProps: {
        client: first,
        userId: 7,
        offline: false,
        ...initialProps,
      },
    },
  );
  return { hook, disposers };
}

function publish(controller: MockController | undefined, snapshot: object) {
  act(() => {
    if (!controller) return;
    controller.snapshot = snapshot;
    for (const listener of controller.listeners) listener();
  });
}

beforeEach(() => {
  mockControllers.length = 0;
  mockAccounts.length = 0;
});

describe("useChatSource", () => {
  it("shows the live chat of a controller per client", () => {
    const { hook } = source();
    const [controller] = mockControllers;
    expect(controller?.client).toBe(first);
    expect(hook.result.current.chat).toEqual({ live: true });
    publish(controller, { live: "updated" });
    expect(hook.result.current.chat).toEqual({ live: "updated" });
  });

  it("leaves the messages to the transcript, so a token renders nothing here", () => {
    const { hook } = source();
    const [controller] = mockControllers;
    publish(controller, { busy: true, messages: ["Hel"] });
    const { chat, transcript } = hook.result.current;
    expect(chat).toEqual({ busy: true });
    publish(controller, { busy: true, messages: ["Hello"] });
    expect(hook.result.current.chat).toBe(chat);
    expect(hook.result.current.transcript).toBe(transcript);
    expect(transcript.getSnapshot()).toBe(controller?.snapshot);
  });

  it("counts the chat as visible only while the app is active", () => {
    source();
    const [controller] = mockControllers;
    // React Native's Jest mock has no app state of its own.
    const original = Object.getOwnPropertyDescriptor(AppState, "currentState");
    const setState = (value: string) => {
      Object.defineProperty(AppState, "currentState", {
        value,
        configurable: true,
      });
    };
    setState("background");
    expect(controller?.isVisible()).toBe(false);
    setState("active");
    expect(controller?.isVisible()).toBe(true);
    if (original) Object.defineProperty(AppState, "currentState", original);
  });

  it("announces sent runs and moves to the newest listener with one controller", () => {
    const run = { sessionId: "s1", workspaceId: "w1", title: "Chat" };
    const request = Promise.resolve();
    const { hook } = source();
    mockControllers[0]?.onRunSent(run, request);
    mockControllers[0]?.onMoved(null, "s1");
    const listeners = { onRunSent: jest.fn(), onMoved: jest.fn() };
    hook.rerender({ client: first, userId: 7, offline: false, ...listeners });
    mockControllers[0]?.onRunSent(run, request);
    mockControllers[0]?.onMoved("s1", null);
    expect(listeners.onRunSent.mock.calls).toEqual([[run, request]]);
    expect(listeners.onMoved.mock.calls).toEqual([["s1", null]]);
    expect(mockControllers).toHaveLength(1);
  });

  it("sends what was on its way once the server answers, and reports what fails", () => {
    const { hook } = source({ offline: true });
    const [controller] = mockControllers;
    expect(controller?.resumed).toEqual([]);
    hook.rerender({ client: first, userId: 7, offline: false });
    expect(controller?.resumed).toHaveLength(1);
    // Again after an interruption: it may have left some behind.
    hook.rerender({ client: first, userId: 7, offline: true });
    hook.rerender({ client: first, userId: 7, offline: false });
    expect(controller?.resumed).toHaveLength(2);

    act(() => {
      controller?.resumed[0]?.[0](new Error("Not allowed."));
    });
    expect(showToast).toHaveBeenCalledWith({
      title: "Message not sent",
      message: "Not allowed.",
      tone: "error",
    });
  });

  it("reports what was on its way and runs now to the latest listener", () => {
    const { hook } = source();
    const onAccepted = mockControllers[0]?.resumed[0]?.[1];
    const chat = buildHarnessSession();
    expect(() => onAccepted?.(chat, "m")).not.toThrow();
    const onResumed = jest.fn();
    hook.rerender({ client: first, userId: 7, offline: false, onResumed });
    onAccepted?.(chat, "m");
    expect(onResumed).toHaveBeenCalledWith(chat, "m");
  });

  it("gives the controller the account's outbox and its server's abilities", async () => {
    const { hook } = source();
    const [controller] = mockControllers;
    expect(controller?.outbox()).toBe(hook.result.current.drafts.outbox);
    const version = jest
      .spyOn(first.instance, "version")
      .mockResolvedValue({ version: "1.2", major: 1 });
    await expect(controller?.knowsMessageIds()).resolves.toBe(true);
    version.mockRestore();

    hook.rerender({ client: first, userId: 8, offline: false });
    expect(controller?.outbox()).toBe(hook.result.current.drafts.outbox);
    expect(mockControllers).toHaveLength(1);
  });

  it("shows the copy saved on this device for the account while offline", () => {
    const { hook } = source({ offline: true });
    const { savedView } = hook.result.current;
    expect(hook.result.current.transcript).toBe(savedView);
    expect({ ...hook.result.current.chat, messages: [] }).toEqual(
      savedView.getSnapshot(),
    );
    expect(hook.result.current.accountScope).toBe(
      "https://a.test/api/v1|org|7",
    );
    expect(mockAccounts).toEqual(["https://a.test/api/v1|org|7"]);
    expect(hook.result.current.hasUser).toBe(true);
  });

  it("saves nothing without a signed-in user", () => {
    const { hook } = source({ userId: undefined });
    expect(hook.result.current.saved).toBeNull();
    expect(hook.result.current.hasUser).toBe(false);
    expect(mockAccounts).toEqual([]);
  });

  it("has no controller and an empty chat without a client", () => {
    const { hook } = source({ client: null });
    expect(hook.result.current.controller).toBeNull();
    expect(hook.result.current.transcript.getSnapshot()).toBe(EMPTY_CHAT);
    expect(hook.result.current.chat).toMatchObject({ activeSessionId: null });
  });

  it("disposes the controller with its client, the session or an unmount", () => {
    const { hook, disposers } = source();
    hook.rerender({ client: second, userId: 7, offline: false });
    expect(mockControllers[0]?.disposed).toBe(1);
    expect(mockControllers[1]?.client).toBe(second);
    for (const dispose of disposers) dispose();
    expect(mockControllers[1]?.disposed).toBe(1);
    hook.unmount();
    expect(disposers.size).toBe(0);
  });
});
