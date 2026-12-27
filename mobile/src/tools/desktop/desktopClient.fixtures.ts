/**
 * A client double for the desktop panel tests: desktop lease calls that
 * hold the viewer, control this viewer takes and gives back, the logins of
 * the browser's active tab, the workspace's desktop size and realtime events
 * the test emits.
 */
import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  DesktopLoginFill,
  DesktopLoginFillResult,
  DesktopLogins,
} from "@opencuria/client/logins";
import { buildClient } from "@opencuria/client/client.fixtures";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { DesktopStatus } from "@opencuria/chat-core/desktopViewer";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";

type Handler = (event: Record<string, unknown>) => void;

interface Control {
  user_control: boolean;
  own_control: boolean;
}

function heldStatus(revision: number, control: Control): DesktopStatus {
  return {
    active: true,
    proxy_url: "/ws/desktop/ws/",
    viewer_held: true,
    computer_use_active: false,
    viewer_lease_state: "held",
    revision,
    epoch: "epoch",
    holder_count: 1,
    mcp_active: false,
    ...control,
  };
}

export function fakeClient() {
  const handlers = new Map<string, Set<Handler>>();
  const reconnects = new Set<() => void>();
  let revision = 0;
  let control: Control = { user_control: false, own_control: false };
  const held = () => heldStatus(revision, control);
  /** Who controls the input, as the server reports it from now on. */
  const setControl = (next: Control) => {
    control = next;
    return Promise.resolve(control);
  };
  const desktop = {
    start: jest.fn((_id: string, intent: { intent_revision: number }) => {
      revision = intent.intent_revision;
      return Promise.resolve({ task_id: "start" });
    }),
    stop: jest.fn(() => Promise.resolve({ task_id: "stop" })),
    renew: jest.fn(() => Promise.resolve(held())),
    status: jest.fn(() =>
      Promise.resolve(revision ? held() : { ...held(), active: false }),
    ),
    takeControl: jest.fn<Promise<Control>, [string, string]>(() =>
      setControl({ user_control: true, own_control: true }),
    ),
    releaseControl: jest.fn<Promise<Control>, [string, string]>(() =>
      setControl({ user_control: false, own_control: false }),
    ),
    readClipboard: jest.fn(() => Promise.resolve({ text: "from desktop" })),
    writeClipboard: jest.fn((_id: string, text: string) =>
      Promise.resolve({ text }),
    ),
    viewerUrl: jest.fn(
      (
        _workspaceId: string,
        proxy: string,
        intent?: { intent_revision: number },
      ) =>
        Promise.resolve(
          `https://curia.test${proxy}?intent_revision=${String(intent?.intent_revision)}`,
        ),
    ),
  };
  const logins = {
    desktop: jest.fn<Promise<DesktopLogins>, [string]>(() =>
      Promise.resolve({
        origin: "https://example.com",
        test_logins: [],
        website_logins: [{ id: "cred-1", name: "Example", username: "ada" }],
      }),
    ),
    fillDesktop: jest.fn<
      Promise<DesktopLoginFillResult>,
      [string, DesktopLoginFill]
    >((_id, fill) =>
      Promise.resolve({ status: "filled", origin: fill.origin, filled: [] }),
    ),
  };
  const workspaces = {
    get: jest.fn<Promise<Workspace>, [string, AbortSignal?]>(() =>
      Promise.resolve(
        buildWorkspace({ desktop_width: 1280, desktop_height: 720 }),
      ),
    ),
  };
  const realtime = {
    subscribeWorkspace: jest.fn(() => () => undefined),
    on: jest.fn((event: string, handler: Handler) => {
      const set = handlers.get(event) ?? new Set();
      set.add(handler);
      handlers.set(event, set);
      return () => set.delete(handler);
    }),
    onReconnect: jest.fn((callback: () => void) => {
      reconnects.add(callback);
      return () => reconnects.delete(callback);
    }),
  };
  const client: OpenCuriaClient = buildClient({
    desktop,
    logins,
    workspaces,
    realtime,
  });
  const emit = (event: string, data: Record<string, unknown>) =>
    handlers.get(event)?.forEach((handler) => {
      handler(data);
    });
  /** The server is back after it was away. */
  const reconnect = () => {
    for (const callback of reconnects) callback();
  };
  return {
    ...{ client, desktop, logins, workspaces, realtime },
    ...{ emit, reconnect, setControl },
  };
}
