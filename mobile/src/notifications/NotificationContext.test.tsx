import { StrictMode } from "react";
import { Text } from "react-native";
import { act, render, screen } from "@testing-library/react-native";
import type { NotificationState } from "./controller";
import { NotificationProvider, useNotifications } from "./NotificationContext";

interface MockControllerDouble {
  readonly options: Record<string, unknown>;
  readonly calls: string[];
  set(state: Partial<NotificationState>): void;
}
const mockControllers: MockControllerDouble[] = [];
const mockEmpty: NotificationState = {
  ready: false,
  busy: false,
  notifications: false,
  liveActivities: false,
  permissionGranted: false,
  capabilities: null,
  availability: null,
  error: null,
  target: null,
};
/** The controller double: its options, lifecycle calls and a settable state. */
jest.mock("./controller", () => ({
  NotificationController: class implements MockControllerDouble {
    readonly options: Record<string, unknown>;
    readonly calls: string[] = [];
    private readonly listeners = new Set<() => void>();
    private state: NotificationState = { ...mockEmpty, ready: true };
    constructor(options: Record<string, unknown>) {
      this.options = options;
      mockControllers.push(this);
    }
    subscribe = (listener: () => void) => {
      this.listeners.add(listener);
      return () => this.listeners.delete(listener);
    };
    getSnapshot = () => this.state;
    set(state: Partial<NotificationState>) {
      this.state = { ...this.state, ...state };
      for (const listener of [...this.listeners]) listener();
    }
    start() {
      this.calls.push("start");
      return Promise.resolve();
    }
    revoke() {
      this.calls.push("revoke");
      return Promise.resolve();
    }
    dispose() {
      this.calls.push("dispose");
    }
  },
}));
jest.mock("./native", () => ({ nativeNotifications: { native: true } }));
jest.mock("./liveActivity", () => ({ liveActivities: { activities: true } }));
jest.mock("./storage", () => ({
  NotificationStorage: class {
    readonly scope: string;
    constructor(scope: string) {
      this.scope = scope;
    }
  },
}));
jest.mock("./pushProxy", () => ({
  createPushProxy: (url: string) => ({ url }),
}));
jest.mock("expo-constants", () => ({
  __esModule: true,
  default: { expoConfig: { extra: { pushProxyUrl: "https://push.test" } } },
}));

/** The signed-in session: resources and sign-out cleanups it runs later. */
const mockSession = {
  value: {} as Record<string, unknown>,
  resources: new Set<() => void>(),
  cleanups: new Set<() => Promise<void>>(),
};
jest.mock("../state/session/SessionContext", () => ({
  useSession: () => mockSession.value,
}));
const client = { name: "client" };
function signIn(overrides: Record<string, unknown> = {}) {
  mockSession.value = {
    client,
    session: { organizationId: "org-1", serverUrl: "https://oc.test" },
    user: { id: 7 },
    offline: false,
    registerResource: (dispose: () => void) => {
      mockSession.resources.add(dispose);
      return () => mockSession.resources.delete(dispose);
    },
    registerSignOutCleanup: (cleanup: () => Promise<void>) => {
      mockSession.cleanups.add(cleanup);
      return () => mockSession.cleanups.delete(cleanup);
    },
    ...overrides,
  };
}

function Probe() {
  const { controller, state } = useNotifications();
  return (
    <Text>
      {controller ? "controller" : "none"} {state.ready ? "ready" : "idle"}{" "}
      {state.notifications ? "on" : "off"}
    </Text>
  );
}
const tree = () => (
  <NotificationProvider>
    <Probe />
  </NotificationProvider>
);
const flushMicrotasks = () => act(() => Promise.resolve());

beforeEach(() => {
  mockControllers.length = 0;
  mockSession.resources.clear();
  mockSession.cleanups.clear();
  signIn();
});

describe("NotificationProvider", () => {
  it("runs a controller for the signed-in account and organization, with the configured push proxy", () => {
    render(tree());
    const [controller] = mockControllers;
    expect(controller?.options).toEqual({
      client,
      organizationId: "org-1",
      storage: { scope: "https://oc.test:7:org-1" },
      native: { native: true },
      activities: { activities: true },
      pushProxy: { url: "https://push.test" },
    });
    expect(controller?.calls).toEqual(["start"]);
    expect(screen.getByText("controller ready off")).toBeTruthy();
    act(() => {
      controller?.set({ notifications: true });
    });
    expect(screen.getByText("controller ready on")).toBeTruthy();
  });

  it.each([
    ["offline", { offline: true }],
    ["without a client", { client: null }],
    ["without a user", { user: null }],
    ["without an organization", { session: { serverUrl: "https://oc.test" } }],
  ])("has no controller %s", (_case, overrides) => {
    signIn(overrides);
    render(tree());
    expect(mockControllers).toHaveLength(0);
    expect(screen.getByText("none idle off")).toBeTruthy();
  });

  it("revokes this device when the user signs out and disposes with the session", async () => {
    render(tree());
    const [controller] = mockControllers;
    for (const cleanup of mockSession.cleanups) await cleanup();
    for (const dispose of mockSession.resources) dispose();
    expect(controller?.calls).toEqual(["start", "revoke", "dispose"]);
  });

  it("disposes the controller after the last unmount", async () => {
    const view = render(tree());
    const [controller] = mockControllers;
    view.unmount();
    expect(mockSession.resources.size).toBe(0);
    expect(mockSession.cleanups.size).toBe(0);
    await flushMicrotasks();
    expect(controller?.calls).toEqual(["start", "dispose"]);
  });

  it("keeps a controller that strict mode mounts twice", async () => {
    render(<StrictMode>{tree()}</StrictMode>);
    await flushMicrotasks();
    const running = mockControllers.filter(({ calls }) =>
      calls.includes("start"),
    );
    expect(running).toHaveLength(1);
    expect(running[0]?.calls).toEqual(["start", "start"]);
  });

  it("disposes a replaced controller and the last one after unmounting", async () => {
    const view = render(tree());
    const [controller] = mockControllers;
    // A new organization makes a new controller; the old one goes.
    signIn({
      session: { organizationId: "org-2", serverUrl: "https://oc.test" },
    });
    view.rerender(tree());
    await flushMicrotasks();
    expect(controller?.calls).toEqual(["start", "dispose"]);
    const second = mockControllers[1];
    view.unmount();
    await flushMicrotasks();
    expect(second?.calls).toEqual(["start", "dispose"]);
  });
});
