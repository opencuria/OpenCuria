import { vi } from "vitest";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  HarnessMessage,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import type { HarnessTimeline } from "@opencuria/client/types/harness";
import type { ChatController } from "./chatController";

/** Sessions, timelines and a fake client shared by the ChatController tests. */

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
  return {
    summary: "",
    skill_ids: [],
    needs_attention: false,
    attention_kind: "",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    id,
    workspace_id: options.workspace_id ?? "workspace-a",
    parent_id: options.parent_id ?? null,
    harness_id: "native",
    title: id,
    mode: "build",
    agent_name: options.agent_name ?? "build",
    model: options.model ?? "model-v1",
    reasoning_effort: "medium",
    status: options.status ?? "idle",
    unread: options.unread ?? false,
    manual_unread: options.manual_unread ?? false,
    cost: 0,
    tokens: {},
    ...options,
  };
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

class FakeRealtime {
  isConnected = false;
  readonly handlers = new Map<string, Set<(payload: any) => void>>();
  readonly releases = vi.fn();
  readonly subscribeWorkspace = vi.fn(() => this.releases);
  readonly onReconnect = vi.fn((callback: () => void) => {
    this.reconnect = callback;
    return () => {
      this.reconnect = null;
    };
  });
  reconnect: (() => void) | null = null;

  on(event: string, callback: (payload: any) => void): () => void {
    const callbacks = this.handlers.get(event) ?? new Set();
    callbacks.add(callback);
    this.handlers.set(event, callbacks);
    return () => callbacks.delete(callback);
  }

  emit(event: string, payload: unknown): void {
    for (const callback of this.handlers.get(event) ?? []) callback(payload);
  }
}

export function makeClient(initialSessions: HarnessSession[] = []) {
  const realtime = new FakeRealtime();
  const rows = new Map(initialSessions.map((item) => [item.id, item]));
  const harnessApi = {
    listSessions: vi.fn(async (workspaceId: string) =>
      [...rows.values()].filter((row) => row.workspace_id === workspaceId),
    ),
    createSession: vi.fn(async (workspaceId: string, input: any) => {
      const result = session(`created-${rows.size + 1}`, {
        workspace_id: workspaceId,
        status: "busy",
        model: input.model,
      });
      rows.set(result.id, result);
      return result;
    }),
    send: vi.fn(async (id: string) => rows.get(id)!),
    timeline: vi.fn(async (id: string) =>
      timeline(rows.get(id) ?? session(id)),
    ),
    getPart: vi.fn(async () => ({
      id: "detail-part",
      session_id: "root",
      type: "tool",
      state: "completed",
      title: "Detail",
      output: "body",
      input: {},
      detail_loaded: true,
    })),
    abort: vi.fn(async (id: string) => rows.get(id)!),
    edit: vi.fn(async (id: string) => rows.get(id)!),
    fork: vi.fn(async (id: string) => {
      const source = rows.get(id)!;
      const result = session(`${id}-fork`, {
        workspace_id: source.workspace_id,
        status: "idle",
      });
      rows.set(result.id, result);
      return result;
    }),
    rename: vi.fn(async (id: string, title: string) => ({
      ...rows.get(id)!,
      title,
    })),
    deleteSession: vi.fn(async (id: string) => {
      rows.delete(id);
    }),
    markRead: vi.fn(async () => undefined),
    markUnread: vi.fn(async () => undefined),
    dismissNotice: vi.fn(async () => undefined),
    resolvePermission: vi.fn(async () => ({ decision: "once" })),
    resolveQuestion: vi.fn(async () => ({ status: "answered" })),
    steer: vi.fn(async (_id: string, prompt: string) => ({
      id: `steer-${prompt}`,
      content: prompt,
      created_at: "2026-01-01T00:00:00.000Z",
    })),
    withdraw: vi.fn(async (_id: string, steerId: string) => ({
      id: steerId,
      content: "withdrawn text",
      created_at: "2026-01-01T00:00:00.000Z",
    })),
    scheduleMessage: vi.fn(async (id: string, input: any) => ({
      id: "scheduled-1",
      session_id: id,
      content: input.prompt,
      send_at: input.send_at,
      status: "pending",
      created_at: "2026-01-01T00:00:00.000Z",
    })),
    rescheduleMessage: vi.fn(),
    withdrawScheduledMessage: vi.fn(),
    sendScheduledMessage: vi.fn(async (id: string) => rows.get(id)!),
  };
  return {
    client: {
      harness: harnessApi,
      realtime,
    } as unknown as OpenCuriaClient,
    realtime,
    rows,
  };
}

export async function openRoot(controller: ChatController): Promise<void> {
  await controller.openWorkspace("workspace-a");
  await controller.openSession("root");
}
