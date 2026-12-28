import { describe, expect, it, vi } from "vitest";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import { ConnectionError } from "@opencuria/client/connection";
import type { SavedChat } from "../offline/offlineStore";
import { ChatNavigator } from "./chatNavigator";
import { buildConversation, buildSkill } from "./workspaceChat.fixtures";
import {
  WorkspaceOverviewStore,
  type OverviewClient,
  type OverviewContext,
} from "./workspaceOverview";

const ready = buildWorkspace({ id: "ready" });
const stopped = buildWorkspace({ id: "stopped", status: "stopped" });
const skill = buildSkill("skill-1");

function client(workspaces: Workspace[] = [ready]) {
  return {
    workspaces: { list: vi.fn(() => Promise.resolve(workspaces)) },
    conversations: {
      list: vi.fn(() => Promise.resolve<HarnessConversation[]>([])),
    },
    skills: { list: vi.fn(() => Promise.resolve([skill])) },
  } satisfies OverviewClient;
}

function context(change: Partial<OverviewContext> = {}) {
  const value: OverviewContext = {
    offline: false,
    saved: null,
    lockedWorkspaceId: null,
    initialSessionId: undefined,
    ...change,
  };
  return () => value;
}

function started(source: OverviewClient | null) {
  const navigator = new ChatNavigator();
  const report = vi.fn<(error: string | null) => void>();
  const store = new WorkspaceOverviewStore({
    client: source,
    navigator,
    report,
  });
  store.start();
  return { store, navigator, report };
}

describe("WorkspaceOverviewStore", () => {
  it("loads the lists and opens a new chat in a ready workspace", async () => {
    const { store, navigator, report } = started(client([stopped, ready]));
    expect(store.getSnapshot().loading).toBe(true);
    await store.load(context());

    expect(store.getSnapshot()).toMatchObject({
      workspaces: [stopped, ready],
      skills: [skill],
      loading: false,
      workspacesError: null,
    });
    expect(navigator.getSnapshot()).toMatchObject({
      workspaceId: "ready",
      navigation: { workspaceId: "ready", newChat: true },
    });
    expect(report).toHaveBeenLastCalledWith(null);
  });

  it("keeps the workspace shown and its navigation when it is still listed", async () => {
    const { store, navigator } = started(client([stopped, ready]));
    const shown = navigator.request({ workspaceId: "stopped" });
    await store.load(context(), true);
    expect(navigator.getSnapshot().navigation).toBe(shown);
  });

  it("says when the locked workspace is gone and shows none", async () => {
    const { store, navigator, report } = started(client([ready]));
    navigator.show({ workspaceId: "app" });
    await store.load(context({ lockedWorkspaceId: "app" }));
    expect(navigator.getSnapshot().workspaceId).toBeNull();
    expect(report).toHaveBeenLastCalledWith(
      "The workspace of this app is no longer available.",
    );
  });

  it("reports a failed load and keeps the last lists", async () => {
    const source = client();
    const { store, report } = started(source);
    await store.load(context());
    source.workspaces.list.mockRejectedValueOnce(new Error("Server down"));
    await store.load(context(), true);
    expect(store.getSnapshot()).toMatchObject({
      workspaces: [ready],
      workspacesError: "Server down",
      loading: false,
    });
    expect(report).toHaveBeenLastCalledWith("Server down");
  });

  it("keeps the lists without a word while the server is away", async () => {
    const source = client();
    const { store, report } = started(source);
    const away = new ConnectionError();
    source.workspaces.list.mockRejectedValueOnce(away);
    await store.load(context());
    const silent =
      "The server did not answer. Check your connection and try again.";
    expect(store.getSnapshot()).toMatchObject({
      workspacesError: silent,
      loading: false,
    });
    expect(report).toHaveBeenLastCalledWith(silent);

    await store.load(context());
    source.workspaces.list.mockRejectedValueOnce(away);
    await store.load(context(), true);
    expect(store.getSnapshot()).toMatchObject({
      workspaces: [ready],
      workspacesError: null,
      loading: false,
    });
    expect(report).toHaveBeenLastCalledWith(null);
  });

  it("answers only the latest load and nothing after stop", async () => {
    const source = client();
    let answer: (workspaces: Workspace[]) => void = () => undefined;
    source.workspaces.list.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    const { store } = started(source);
    const first = store.load(context());
    await store.load(context());
    answer([stopped]);
    await first;
    expect(store.getSnapshot().workspaces).toEqual([ready]);

    store.stop();
    source.workspaces.list.mockResolvedValueOnce([stopped]);
    await store.load(context());
    expect(store.getSnapshot().workspaces).toEqual([ready]);
  });

  it("offline shows the saved lists and opens the chat used last", async () => {
    const chat: SavedChat = {
      sessionId: "s1",
      workspaceId: "ready",
      conversation: null,
      openedAt: "2026-01-01T00:00:00Z",
      savedAt: "2026-01-01T00:00:00Z",
    };
    const saved = {
      loadOverview: vi.fn(() =>
        Promise.resolve({
          workspaces: [ready],
          conversations: [],
          savedAt: "2026-01-01T00:00:00Z",
        }),
      ),
      chats: vi.fn(() =>
        Promise.resolve([
          chat,
          {
            ...chat,
            sessionId: "s2",
            conversation: buildConversation("s2", { workspace_id: "ready" }),
          },
        ]),
      ),
      saveOverview: vi.fn(() => Promise.resolve()),
    };
    const source = client();
    const { store, navigator } = started(source);
    await store.load(context({ offline: true, saved }));
    expect(source.workspaces.list).not.toHaveBeenCalled();
    expect(store.getSnapshot().workspaces).toEqual([ready]);
    expect(
      store.getSnapshot().conversations.map((row) => row.session_id),
    ).toEqual(["s2"]);
    expect(navigator.getSnapshot().navigation).toMatchObject({
      workspaceId: "ready",
      sessionId: "s2",
    });
  });

  it("does nothing without a client and changes the list in place", async () => {
    const { store } = started(null);
    expect(store.getSnapshot().loading).toBe(false);
    await store.load(context());
    store.update((rows) => [...rows, ready]);
    expect(store.getSnapshot().workspaces).toEqual([ready]);
  });
});
