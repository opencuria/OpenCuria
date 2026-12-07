/**
 * A client double for the desktop panel tests: desktop lease calls that
 * hold the viewer, the workspace's desktop size and realtime events the test
 * emits.
 */
import type { OpenCuriaClient } from "@opencuria/client/client";

type Handler = (event: Record<string, unknown>) => void;

export function heldStatus(revision: number) {
  return {
    active: true,
    proxy_url: "/ws/desktop/ws/",
    viewer_held: true,
    computer_use_active: false,
    viewer_lease_state: "held",
    revision,
    epoch: "epoch",
  };
}

export function fakeClient() {
  const handlers = new Map<string, Set<Handler>>();
  let revision = 0;
  const desktop = {
    start: jest.fn((_id: string, intent: { intent_revision: number }) => {
      revision = intent.intent_revision;
      return Promise.resolve({ task_id: "start" });
    }),
    stop: jest.fn(() => Promise.resolve({ task_id: "stop" })),
    renew: jest.fn(() => Promise.resolve(heldStatus(revision))),
    status: jest.fn(() =>
      Promise.resolve(
        revision ? heldStatus(revision) : { ...heldStatus(0), active: false },
      ),
    ),
    takeControl: jest.fn(() => Promise.resolve({ aborted_session_ids: [] })),
    readClipboard: jest.fn(() => Promise.resolve({ text: "from desktop" })),
    writeClipboard: jest.fn((_id: string, text: string) =>
      Promise.resolve({ text }),
    ),
    viewerUrl: jest.fn(
      (
        _workspaceId: string,
        proxy: string,
        intent: { intent_revision: number },
      ) =>
        Promise.resolve(
          `https://curia.test${proxy}?intent_revision=${String(intent.intent_revision)}`,
        ),
    ),
  };
  const workspaces = {
    get: jest.fn<
      Promise<{ desktop_width: number; desktop_height: number }>,
      [string, AbortSignal?]
    >(() => Promise.resolve({ desktop_width: 1280, desktop_height: 720 })),
  };
  const realtime = {
    subscribeWorkspace: jest.fn(() => () => undefined),
    on: jest.fn((event: string, handler: Handler) => {
      const set = handlers.get(event) ?? new Set();
      set.add(handler);
      handlers.set(event, set);
      return () => set.delete(handler);
    }),
    onReconnect: jest.fn(() => () => undefined),
  };
  const client = {
    desktop,
    workspaces,
    realtime,
  } as unknown as OpenCuriaClient;
  const emit = (event: string, data: Record<string, unknown>) =>
    handlers.get(event)?.forEach((handler) => {
      handler(data);
    });
  return { client, desktop, workspaces, realtime, emit };
}
