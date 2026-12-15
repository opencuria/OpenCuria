import { describe, expect, it } from "vitest";

import type { HarnessConversation } from "../src/harness";
import {
  extractActiveConversations,
  extractInboxConversations,
  groupConversationsByWorkspace,
  isConversationWorkspaceEligible,
  selectSidebarWorkspaces,
  type ConversationWorkspace,
} from "../src/conversationGroups";
import { present } from "./testUtils";
import {
  WORKSPACE_OPERATIONS,
  WORKSPACE_STATUSES,
} from "./workspaceStates.fixtures";

const NOW = new Date("2026-03-15T15:00:00").getTime();

function conversation(
  overrides: Partial<HarnessConversation> = {},
): HarnessConversation {
  return {
    harness_id: "native",
    reasoning_effort: "",
    manual_unread: false,
    needs_attention: false,
    attention_kind: "",
    session_id: "s-1",
    workspace_id: "ws-1",
    workspace_name: "Alpha",
    title: "First chat",
    status: "idle",
    mode: "build",
    agent_name: "build",
    model: "",
    unread: false,
    updated_at: new Date(NOW).toISOString(),
    last_message_at: new Date(NOW).toISOString(),
    ...overrides,
  };
}

function workspace(
  overrides: Partial<ConversationWorkspace> = {},
): ConversationWorkspace {
  return {
    id: "ws-1",
    name: "Alpha",
    status: "running",
    runner_online: true,
    active_operation: null,
    intervention_required: false,
    has_active_session: false,
    last_activity_at: new Date(NOW).toISOString(),
    ...overrides,
  };
}

describe("extractActiveConversations", () => {
  it("puts busy sessions ahead of unread and caps at 5", () => {
    const conversations = [
      conversation({
        session_id: "unread-old",
        unread: true,
        last_message_at: new Date(NOW - 60_000).toISOString(),
      }),
      conversation({
        session_id: "busy-new",
        status: "busy",
        last_message_at: new Date(NOW - 10_000).toISOString(),
      }),
      conversation({
        session_id: "busy-old",
        status: "busy",
        last_message_at: new Date(NOW - 20_000).toISOString(),
      }),
      conversation({
        session_id: "unread-new",
        unread: true,
        last_message_at: new Date(NOW).toISOString(),
      }),
      conversation({ session_id: "idle", unread: false, status: "idle" }),
      conversation({
        session_id: "unread-3",
        unread: true,
        last_message_at: new Date(NOW - 30_000).toISOString(),
      }),
      conversation({
        session_id: "unread-4",
        unread: true,
        last_message_at: new Date(NOW - 40_000).toISOString(),
      }),
      conversation({
        session_id: "unread-5",
        unread: true,
        last_message_at: new Date(NOW - 50_000).toISOString(),
      }),
    ];

    const active = extractActiveConversations(conversations, 5);

    expect(active.map((row) => row.session_id)).toEqual([
      "busy-new",
      "busy-old",
      "unread-new",
      "unread-3",
      "unread-4",
    ]);
  });
});

describe("extractInboxConversations", () => {
  const runningIds = new Set(["ws-1"]);

  it("prioritizes gates over newer unread results, newest first in each group", () => {
    const rows = [
      conversation({ session_id: "read" }),
      conversation({ session_id: "build", unread: true }),
      conversation({
        session_id: "old-question",
        status: "busy",
        needs_attention: true,
        attention_kind: "question",
        unread: true,
        last_message_at: new Date(NOW - 30_000).toISOString(),
      }),
      conversation({
        session_id: "permission",
        needs_attention: true,
        attention_kind: "permission",
        last_message_at: new Date(NOW - 10_000).toISOString(),
      }),
      conversation({
        session_id: "plan",
        unread: true,
        mode: "plan",
        agent_name: "plan",
        last_message_at: new Date(NOW - 20_000).toISOString(),
      }),
    ];
    const before = structuredClone(rows);
    rows.forEach(Object.freeze);
    Object.freeze(rows);
    expect(
      extractInboxConversations(rows, runningIds).map((row) => row.session_id),
    ).toEqual(["permission", "old-question", "build", "plan"]);
    expect(rows).toEqual(before);
  });

  it("includes idle unread from stopped/unknown workspaces but keeps gate visibility unchanged", () => {
    const rows = [
      conversation({
        session_id: "stopped-unread",
        workspace_id: "stopped",
        unread: true,
      }),
      conversation({
        session_id: "unknown-unread",
        workspace_id: "unknown",
        unread: true,
      }),
      conversation({
        session_id: "stopped-gate",
        workspace_id: "stopped",
        needs_attention: true,
      }),
      conversation({
        session_id: "stopped-both",
        workspace_id: "stopped",
        unread: true,
        needs_attention: true,
      }),
      conversation({ session_id: "stopped-read", workspace_id: "stopped" }),
    ];
    expect(
      extractInboxConversations(rows, runningIds).map((row) => row.session_id),
    ).toEqual(["stopped-unread", "unknown-unread"]);
  });
});

describe("groupConversationsByWorkspace", () => {
  it("sorts live first, then numeric and case-insensitive alphabetical names in both partitions", () => {
    const workspaces = [
      workspace({ id: "online-z", name: "Zebra" }),
      workspace({ id: "offline-10", name: "alpha 10", runner_online: false }),
      workspace({ id: "online-10", name: "alpha 10" }),
      workspace({ id: "offline-z", name: "Zebra", runner_online: false }),
      workspace({ id: "online-2", name: "Alpha 2" }),
      workspace({ id: "offline-2", name: "Alpha 2", runner_online: false }),
    ];
    const groups = groupConversationsByWorkspace(workspaces, []);
    expect(groups.map((group) => group.workspaceId)).toEqual([
      "online-2",
      "online-10",
      "online-z",
      "offline-2",
      "offline-10",
      "offline-z",
    ]);
    expect(
      groupConversationsByWorkspace([...workspaces].reverse(), []),
    ).toEqual(groups);
  });

  it("includes only RUNNING workspaces, even when their runner is offline", () => {
    const groups = groupConversationsByWorkspace(
      [
        workspace({ id: "running-online" }),
        workspace({ id: "stopped-online", status: "stopped" }),
        workspace({ id: "running-offline", runner_online: false }),
      ],
      [conversation({ workspace_id: "stopped-online" })],
    );
    expect(groups.map((group) => [group.workspaceId, group.online])).toEqual([
      ["running-online", true],
      ["running-offline", false],
    ]);
  });

  it("includes only the currently open stopped workspace until selection changes", () => {
    const workspaces = [
      workspace({ id: "running", name: "Zebra" }),
      workspace({ id: "stopped-a", name: "Alpha", status: "stopped" }),
      workspace({ id: "stopped-b", name: "Beta", status: "stopped" }),
    ];
    const conversations = workspaces.map(({ id }) =>
      conversation({ workspace_id: id, session_id: `${id}-chat` }),
    );
    const sessionIds = (rows: { session_id: string }[]) =>
      rows.map((row) => row.session_id);
    const groupedIds = (activeWorkspaceId: string | null = null) =>
      groupConversationsByWorkspace(
        workspaces,
        conversations,
        activeWorkspaceId,
      ).map((group) => [
        group.workspaceId,
        group.online,
        sessionIds(group.conversations),
      ]);

    expect(groupedIds()).toEqual([["running", true, ["running-chat"]]]);
    expect(groupedIds("stopped-a")).toEqual([
      ["running", true, ["running-chat"]],
      ["stopped-a", false, ["stopped-a-chat"]],
    ]);
    expect(groupedIds("stopped-b")).toEqual([
      ["running", true, ["running-chat"]],
      ["stopped-b", false, ["stopped-b-chat"]],
    ]);
    expect(groupedIds("running")).toEqual(groupedIds());
    expect(groupedIds(null)).toEqual(groupedIds());
    expect(
      isConversationWorkspaceEligible(present(workspaces[1]), "stopped-a"),
    ).toBe(true);
    expect(isConversationWorkspaceEligible(present(workspaces[1]))).toBe(false);
  });

  it.each([
    ...WORKSPACE_STATUSES.filter(
      (status) => status !== "running" && status !== "stopped",
    ),
    "unknown",
  ])("does not reveal an active ordinary %s workspace", (status) => {
    const active = workspace({ id: "active", status });
    const conversations = [conversation({ workspace_id: "active" })];

    expect(
      groupConversationsByWorkspace([active], conversations, "active"),
    ).toEqual([]);
    expect(isConversationWorkspaceEligible(active, "active")).toBe(false);
    expect(groupConversationsByWorkspace([], conversations, "active")).toEqual(
      [],
    );
  });

  const nonRunningStatuses = WORKSPACE_STATUSES.filter(
    (status) => status !== "running",
  );

  it.each(nonRunningStatuses)(
    "excludes ordinary %s workspaces with chats during non-capture operations",
    (status) => {
      const workspaces = [
        workspace({ id: "running" }),
        workspace({ id: `${status}-history`, status }),
        ...WORKSPACE_OPERATIONS.filter(
          (operation) => operation !== "capturing_image",
        ).flatMap((active_operation) => [
          workspace({
            id: `${status}-${active_operation}-history`,
            status,
            active_operation,
          }),
          workspace({
            id: `${status}-${active_operation}-empty`,
            status,
            active_operation,
          }),
        ]),
      ];
      const conversations = workspaces
        .filter(({ id }) => !id.endsWith("-empty"))
        .map(({ id }) =>
          conversation({
            workspace_id: id,
            session_id: `${id}-chat`,
            status: "busy",
            unread: true,
          }),
        );
      conversations.push(conversation({ workspace_id: "missing" }));

      const groups = groupConversationsByWorkspace(workspaces, conversations);

      expect(groups.map((group) => group.workspaceId)).toEqual(["running"]);
      expect(groups[0]?.conversations).toEqual([conversations[0]]);
    },
  );

  it.each([
    { active_operation: "capturing_image" },
    { intervention_required: true },
  ] satisfies Partial<ConversationWorkspace>[])(
    "retains stopped reserved history but never deletion states: %j",
    (reservation) => {
      const workspaces = WORKSPACE_STATUSES.map((status) =>
        workspace({ id: status, status, ...reservation }),
      );
      const groups = groupConversationsByWorkspace(
        workspaces,
        workspaces.map(({ id }) => conversation({ workspace_id: id })),
      );
      expect(groups.map((group) => group.workspaceId)).toContain("stopped");
      for (const status of ["deleted", "deleting", "pending_deletion"]) {
        expect(groups.map((group) => group.workspaceId)).not.toContain(status);
        expect(
          groupConversationsByWorkspace(
            workspaces,
            workspaces.map(({ id }) => conversation({ workspace_id: id })),
            status,
          ).map((group) => group.workspaceId),
        ).not.toContain(status);
      }
      expect(groups.every((group) => group.conversations.length === 1)).toBe(
        true,
      );
      expect(
        groupConversationsByWorkspace(
          [workspace({ status: "stopped" })],
          [conversation()],
        ),
      ).toEqual([]);
    },
  );
});

describe("selectSidebarWorkspaces", () => {
  it("hides stopped workspaces without chats and prefers live ones", () => {
    const selected = selectSidebarWorkspaces(
      [
        workspace({
          id: "stopped-empty",
          name: "Idle",
          status: "stopped",
          runner_online: false,
          last_activity_at: new Date(NOW).toISOString(),
        }),
        workspace({
          id: "live",
          name: "Live",
          last_activity_at: new Date(NOW - 60_000).toISOString(),
        }),
        workspace({
          id: "stopped-with-chat",
          name: "Archive",
          status: "stopped",
          runner_online: false,
          last_activity_at: new Date(NOW - 10_000).toISOString(),
        }),
        workspace({
          id: "creating",
          name: "Booting",
          status: "creating",
          runner_online: false,
          active_operation: "creating",
          last_activity_at: new Date(NOW - 5_000).toISOString(),
        }),
      ],
      [conversation({ workspace_id: "stopped-with-chat" })],
      4,
    );

    expect(selected.map((row) => row.id)).toEqual([
      "live",
      "creating",
      "stopped-with-chat",
    ]);
  });

  it("leaves out workspaces shared for previews only", () => {
    const previews = workspace({ id: "previews", access: "previews" });
    const shared = workspace({ id: "shared", access: "use" });
    const chats = [conversation({ workspace_id: "previews" })];

    expect(
      selectSidebarWorkspaces([previews, shared], chats).map((row) => row.id),
    ).toEqual(["shared"]);
    expect(isConversationWorkspaceEligible(previews)).toBe(false);
    expect(
      groupConversationsByWorkspace([previews, shared], chats).map(
        (group) => group.workspaceId,
      ),
    ).toEqual(["shared"]);
  });
});
