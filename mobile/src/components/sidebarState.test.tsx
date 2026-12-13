import { act, renderHook } from "@testing-library/react-native";
import { buildHarnessConversation } from "@opencuria/chat-core/harness.fixtures";
import type { WorkspaceConversationGroup } from "@opencuria/chat-core/conversationGroups";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { Workspace } from "@opencuria/client/types/workspaces";
import {
  conversationMatcher,
  matchingGroups,
  useSidebarState,
  visibleCount,
} from "./sidebarState";

type Group = WorkspaceConversationGroup<Workspace>;

/** A workspace group with `count` chats `<id>-1` ... newest first. */
function group(id: string, count: number, name = id): Group {
  return {
    workspaceId: id,
    name,
    workspace: null,
    online: true,
    conversations: Array.from({ length: count }, (_, index) =>
      buildHarnessConversation({
        session_id: `${id}-${String(index + 1)}`,
        workspace_id: id,
        workspace_name: name,
        title: `Chat ${String(index + 1)} about ${id}`,
      }),
    ),
  };
}

interface Props {
  scopeKey: string;
  groups: Group[];
  activeSessionId: string | null;
}

function sidebar(initialProps: Props) {
  return renderHook(
    (props: Props) =>
      useSidebarState(props.scopeKey, props.groups, props.activeSessionId),
    { initialProps },
  );
}

describe("visibleCount", () => {
  it("shows a page of chats unless a group shows more", () => {
    expect(visibleCount({}, "alpha")).toBe(4);
    expect(visibleCount({ alpha: 12 }, "alpha")).toBe(12);
    expect(visibleCount({ alpha: 12 }, "beta")).toBe(4);
  });
});

describe("useSidebarState", () => {
  const groups = [group("alpha", 10), group("beta", 3)];

  it("shows the page holding the open chat from the start", () => {
    const { result } = sidebar({
      scopeKey: "org-a",
      groups,
      activeSessionId: "alpha-6",
    });
    expect(result.current.visibleCounts).toEqual({ alpha: 8 });
  });

  it("reveals the page of a chat opened later without shrinking a longer list", () => {
    const hook = sidebar({ scopeKey: "org-a", groups, activeSessionId: null });
    expect(hook.result.current.visibleCounts).toEqual({});
    hook.rerender({ scopeKey: "org-a", groups, activeSessionId: "alpha-9" });
    expect(hook.result.current.visibleCounts).toEqual({ alpha: 12 });
    hook.rerender({ scopeKey: "org-a", groups, activeSessionId: "alpha-2" });
    expect(hook.result.current.visibleCounts).toEqual({ alpha: 12 });
  });

  it("reveals the open chat when it moves down in refreshed groups", () => {
    const hook = sidebar({
      scopeKey: "org-a",
      groups,
      activeSessionId: "alpha-4",
    });
    expect(hook.result.current.visibleCounts).toEqual({});
    const chats = group("alpha", 10).conversations;
    const refreshed: Group[] = [
      {
        ...group("alpha", 0),
        conversations: [...chats.slice(4), ...chats.slice(0, 4)],
      },
    ];
    hook.rerender({
      scopeKey: "org-a",
      groups: refreshed,
      activeSessionId: "alpha-4",
    });
    expect(hook.result.current.visibleCounts).toEqual({ alpha: 12 });
  });

  it("pages each group on its own", () => {
    const { result } = sidebar({
      scopeKey: "org-a",
      groups,
      activeSessionId: null,
    });
    act(() => {
      result.current.showMore("alpha");
    });
    act(() => {
      result.current.showMore("alpha");
    });
    act(() => {
      result.current.showMore("beta");
    });
    expect(result.current.visibleCounts).toEqual({ alpha: 12, beta: 8 });
  });

  it("collapses and expands groups", () => {
    const { result } = sidebar({
      scopeKey: "org-a",
      groups,
      activeSessionId: null,
    });
    act(() => {
      result.current.toggle("alpha", true);
    });
    act(() => {
      result.current.toggle("beta", true);
    });
    act(() => {
      result.current.toggle("alpha", false);
    });
    expect(result.current.collapsed).toEqual({ alpha: false, beta: true });
  });

  it("searches and closes the search with its text", () => {
    const { result } = sidebar({
      scopeKey: "org-a",
      groups,
      activeSessionId: null,
    });
    act(() => {
      result.current.setSearching(true);
    });
    act(() => {
      result.current.setSearch("beta");
    });
    expect(result.current).toMatchObject({ searching: true, search: "beta" });
    act(() => {
      result.current.closeSearch();
    });
    expect(result.current).toMatchObject({ searching: false, search: "" });
  });

  it("keeps search, paging and collapse through refreshed groups", () => {
    const hook = sidebar({ scopeKey: "org-a", groups, activeSessionId: null });
    act(() => {
      hook.result.current.setSearching(true);
      hook.result.current.showMore("beta");
      hook.result.current.toggle("alpha", true);
    });
    hook.rerender({
      scopeKey: "org-a",
      groups: [group("alpha", 10), group("beta", 5)],
      activeSessionId: null,
    });
    expect(hook.result.current).toMatchObject({
      searching: true,
      visibleCounts: { beta: 8 },
      collapsed: { alpha: true },
    });
  });

  it("starts over for another server or organization", () => {
    const hook = sidebar({ scopeKey: "org-a", groups, activeSessionId: null });
    act(() => {
      hook.result.current.setSearching(true);
      hook.result.current.setSearch("alpha");
      hook.result.current.showMore("alpha");
      hook.result.current.toggle("beta", true);
    });
    hook.rerender({ scopeKey: "org-b", groups, activeSessionId: "alpha-5" });
    expect(hook.result.current).toMatchObject({
      searching: false,
      search: "",
      visibleCounts: { alpha: 8 },
      collapsed: {},
    });
  });
});

describe("matchingGroups", () => {
  const groups = [group("alpha", 2, "Alpha API"), group("beta", 2, "Beta App")];

  it("keeps every group and chat without a query", () => {
    const matches = matchingGroups([...groups, group("empty", 0)], "");
    expect(
      matches.map(({ group: { workspaceId }, rows }) => [
        workspaceId,
        rows.length,
      ]),
    ).toEqual([
      ["alpha", 2],
      ["beta", 2],
      ["empty", 0],
    ]);
  });

  it("keeps the matching chats of each group and drops groups without a match", () => {
    const matches = matchingGroups(groups, "chat 2");
    const ids = (rows: HarnessConversation[]) =>
      rows.map((row) => row.session_id);
    expect(
      matches.map(({ group: { workspaceId }, rows }) => [
        workspaceId,
        ids(rows),
      ]),
    ).toEqual([
      ["alpha", ["alpha-2"]],
      ["beta", ["beta-2"]],
    ]);
    expect(
      matchingGroups(groups, "about alpha").map(
        (match) => match.group.workspaceId,
      ),
    ).toEqual(["alpha"]);
  });

  it("keeps a workspace named by the query even without chats", () => {
    const matches = matchingGroups(
      [group("gamma", 0, "Gamma Docs")],
      "gamma docs",
    );
    expect(matches).toHaveLength(1);
    expect(matches[0]?.rows).toEqual([]);
    expect(matchingGroups([group("gamma", 0, "Gamma Docs")], "delta")).toEqual(
      [],
    );
  });
});

describe("conversationMatcher", () => {
  it("matches the lowercased query in the title or the workspace name", () => {
    const row = buildHarnessConversation({
      title: "Fix Login",
      workspace_name: "Billing",
    });
    expect(conversationMatcher("login")(row)).toBe(true);
    expect(conversationMatcher("billing")(row)).toBe(true);
    expect(conversationMatcher("Login")(row)).toBe(false);
    expect(conversationMatcher("checkout")(row)).toBe(false);
  });
});
