import { vi } from "vitest";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { buildClient } from "@opencuria/client/client.fixtures";
import type {
  HarnessMessage,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import type { HarnessTimeline } from "@opencuria/client/types/harness";
import type { ChatSync } from "./chatSync";
import {
  buildHarnessSession,
  buildScheduledMessage,
} from "@opencuria/chat-core/harness.fixtures";

/** Sessions, timelines and a fake client shared by the chat controller layer tests. */

export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

export function session(
  id: string,
  options: Partial<HarnessSession> = {},
): HarnessSession {
  return buildHarnessSession({
    id,
    workspace_id: options.workspace_id ?? "workspace-a",
    parent_id: options.parent_id ?? null,
    title: id,
    agent_name: options.agent_name ?? "build",
    model: options.model ?? "model-v1",
    reasoning_effort: "medium",
    status: options.status ?? "idle",
    unread: options.unread ?? false,
    manual_unread: options.manual_unread ?? false,
    ...options,
  });
}

export function message(
  id: string,
  role: "user" | "assistant",
  content: string,
): HarnessMessage {
  return {
    id,
    session_id: "root",
    role,
    content,
    parts: [],
    created_at: `2026-01-01T00:00:0${id === "u1" ? "1" : "2"}.000Z`,
  };
}

export function timeline(
  owner: HarnessSession,
  messages: HarnessMessage[] = [],
  permissions: HarnessPermissionRequest[] = [],
  questions: HarnessQuestionRequest[] = [],
): HarnessTimeline {
  return {
    session: owner,
    messages,
    permissions,
    questions,
    steers: [],
    scheduled_messages: [],
    older_count: 0,
    todos: [],
  };
}

/** A timeline of the session was requested and not given up again. */
export function timelineKept(
  client: OpenCuriaClient,
  sessionId: string,
): boolean {
  return vi
    .mocked(client.harness.timeline)
    .mock.calls.some(([id, signal]) => id === sessionId && !signal?.aborted);
}

/** A realtime listener; any payload the test emits reaches it as it is. */
interface Listener {
  deliver(payload: unknown): void;
}

class FakeRealtime {
  isConnected = false;
  readonly handlers = new Map<string, Set<Listener>>();
  readonly releases = vi.fn();
  readonly subscribeWorkspace = vi.fn(() => this.releases);
  readonly onReconnect = vi.fn((callback: () => void) => {
    this.reconnect = callback;
    return () => {
      this.reconnect = null;
    };
  });
  reconnect: (() => void) | null = null;

  on(event: string, callback: (payload: never) => void): () => void {
    const callbacks = this.handlers.get(event) ?? new Set<Listener>();
    const listener: Listener = { deliver: callback };
    callbacks.add(listener);
    this.handlers.set(event, callbacks);
    return () => callbacks.delete(listener);
  }

  emit(event: string, payload: unknown): void {
    for (const listener of this.handlers.get(event) ?? [])
      listener.deliver(payload);
  }
}

type HarnessApi = OpenCuriaClient["harness"];

/** The client's harness methods the controller calls, backed by `rows`. */
function harnessDoubles(rows: Map<string, HarnessSession>) {
  /** The stored session; a test asking for an unknown one fails. */
  const stored = (id: string): Promise<HarnessSession> => {
    const row = rows.get(id);
    return row
      ? Promise.resolve(row)
      : Promise.reject(new Error(`Unknown session ${id}`));
  };
  return {
    listSessions: vi.fn((workspaceId: string) =>
      Promise.resolve(
        [...rows.values()].filter((row) => row.workspace_id === workspaceId),
      ),
    ),
    createSession: vi.fn<HarnessApi["createSession"]>((workspaceId, input) => {
      const result = session(`created-${String(rows.size + 1)}`, {
        workspace_id: workspaceId,
        status: "busy",
        ...(input.model === undefined ? {} : { model: input.model }),
      });
      rows.set(result.id, result);
      return Promise.resolve(result);
    }),
    send: vi.fn(stored),
    timeline: vi.fn((id: string) =>
      Promise.resolve(timeline(rows.get(id) ?? session(id))),
    ),
    getPart: vi.fn<HarnessApi["getPart"]>(() =>
      Promise.resolve({
        id: "detail-part",
        session_id: "root",
        type: "tool",
        state: "completed",
        title: "Detail",
        output: "body",
        input: {},
        detail_loaded: true,
      }),
    ),
    abort: vi.fn(stored),
    edit: vi.fn(stored),
    fork: vi.fn(async (id: string) => {
      const source = await stored(id);
      const result = session(`${id}-fork`, {
        workspace_id: source.workspace_id,
        status: "idle",
      });
      rows.set(result.id, result);
      return result;
    }),
    rename: vi.fn(async (id: string, title: string) => ({
      ...(await stored(id)),
      title,
    })),
    deleteSession: vi.fn((id: string) => {
      rows.delete(id);
      return Promise.resolve();
    }),
    markRead: vi.fn(() => Promise.resolve()),
    markUnread: vi.fn(() => Promise.resolve()),
    dismissNotice: vi.fn(() => Promise.resolve()),
    resolvePermission: vi.fn<HarnessApi["resolvePermission"]>((_id, request) =>
      Promise.resolve({
        request_id: request.request_id,
        decision: "once",
        remember: "",
      }),
    ),
    resolveQuestion: vi.fn<HarnessApi["resolveQuestion"]>((_id, requestId) =>
      Promise.resolve({
        request_id: requestId,
        resumed: true,
        status: "answered",
      }),
    ),
    steer: vi.fn<HarnessApi["steer"]>((_id, { prompt, skill_ids = [] }) =>
      Promise.resolve({
        id: `steer-${prompt}`,
        client_message_ids: [],
        content: prompt,
        skill_ids,
        created_at: "2026-01-01T00:00:00.000Z",
      }),
    ),
    withdraw: vi.fn((_id: string, steerId: string) =>
      Promise.resolve({
        id: steerId,
        client_message_ids: [],
        content: "withdrawn text",
        skill_ids: ["skill-1"],
        created_at: "2026-01-01T00:00:00.000Z",
      }),
    ),
    scheduleMessage: vi.fn<HarnessApi["scheduleMessage"]>((id, input) =>
      Promise.resolve(
        buildScheduledMessage({
          id: "scheduled-1",
          session_id: id,
          content: input.prompt,
          send_at: input.send_at,
          created_at: "2026-01-01T00:00:00.000Z",
        }),
      ),
    ),
    rescheduleMessage: vi.fn(),
    withdrawScheduledMessage: vi.fn<HarnessApi["withdrawScheduledMessage"]>(
      (id, messageId) =>
        Promise.resolve(
          buildScheduledMessage({ id: messageId, session_id: id }),
        ),
    ),
    sendScheduledMessage: vi.fn(stored),
  };
}

export function makeClient(initialSessions: HarnessSession[] = []) {
  const realtime = new FakeRealtime();
  const rows = new Map(initialSessions.map((item) => [item.id, item]));
  const client: OpenCuriaClient = buildClient({
    harness: harnessDoubles(rows),
    // What the controller reads of the realtime client; tests drive `realtime`.
    realtime: {
      get isConnected() {
        return realtime.isConnected;
      },
      on: (event: string, callback: (payload: never) => void) =>
        realtime.on(event, callback),
      subscribeWorkspace: realtime.subscribeWorkspace,
      onReconnect: realtime.onReconnect,
    },
  });
  return { client, realtime, rows };
}

/** Opens workspace-a and its chat "root" (the opening steps of ChatSync). */
export async function openRoot(controller: ChatSync): Promise<void> {
  await controller.openWorkspace("workspace-a");
  await controller.openSession("root");
}
