/**
 * Complete harness REST values for tests;
 * each test overrides what it checks.
 */
import type {
  HarnessConversation,
  HarnessScheduledMessage,
  HarnessSession,
} from "./harness";

const AT = "2026-01-01T00:00:00Z";

/** @internal Test fixture. */
export function buildHarnessSession(
  overrides: Partial<HarnessSession> = {},
): HarnessSession {
  return {
    id: "session-1",
    workspace_id: "workspace-1",
    parent_id: null,
    harness_id: "native",
    title: "",
    summary: "",
    mode: "build",
    agent_name: "build",
    model: "",
    reasoning_effort: "",
    skill_ids: [],
    status: "idle",
    attention_kind: "",
    needs_attention: false,
    unread: false,
    manual_unread: false,
    cost: 0,
    tokens: {},
    created_at: AT,
    updated_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture: a scheduled message as REST and realtime carry it. */
export function buildScheduledMessage(
  overrides: Partial<HarnessScheduledMessage> = {},
): Required<HarnessScheduledMessage> {
  return {
    id: "scheduled-1",
    client_message_ids: [],
    session_id: "session-1",
    content: "",
    send_at: AT,
    status: "pending",
    error: "",
    skill_ids: [],
    created_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture: a sidebar conversation row. */
export function buildHarnessConversation(
  overrides: Partial<HarnessConversation> = {},
): HarnessConversation {
  return {
    session_id: "session-1",
    workspace_id: "workspace-1",
    workspace_name: "Workspace",
    harness_id: "native",
    title: "Chat",
    status: "idle",
    mode: "build",
    agent_name: "build",
    model: "",
    reasoning_effort: "",
    unread: false,
    manual_unread: false,
    needs_attention: false,
    attention_kind: "",
    updated_at: AT,
    last_message_at: AT,
    ...overrides,
  };
}
