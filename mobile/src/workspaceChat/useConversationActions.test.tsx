import { Alert } from "react-native";
import { act, renderHook } from "@testing-library/react-native";
import { createClient } from "@opencuria/client/client";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import { buildConversation } from "./workspaceChat.fixtures";
import { useConversationActions } from "./useConversationActions";

/** A client that records its requests; `failing` answers with a server error. */
function recordingClient() {
  const requests: string[] = [];
  const state = {
    failing: false,
    /** While set, answers wait for it. */
    held: null as Promise<void> | null,
  };
  const client = createClient({
    apiBaseUrl: "https://oc.test/api/v1",
    wsBaseUrl: "https://oc.test",
    getAccessToken: () => "access",
    getRefreshToken: () => "refresh",
    setTokens: jest.fn(),
    getOrganizationId: () => "org",
    onAuthenticationExpired: jest.fn(),
    fetch: (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : input.toString();
      requests.push(
        `${init?.method ?? "GET"} ${url.replace(/^.*\/api\/v1/, "")}`,
      );
      const response = new Response(state.failing ? "{}" : null, {
        status: state.failing ? 500 : 204,
      });
      return (state.held ?? Promise.resolve()).then(() => response);
    },
  });
  return { client, requests, state };
}

function actions(overrides: { workspaceId?: string | null } = {}) {
  const { client, requests, state } = recordingClient();
  const controller = {
    rename: jest.fn((id: string, title: string) =>
      Promise.resolve(buildHarnessSession({ id, title })),
    ),
    refresh: jest.fn(() => Promise.resolve()),
  };
  const input = {
    client,
    controller,
    workspaceId: "workspace-1",
    loadOverview: jest.fn(() => Promise.resolve()),
    setError: jest.fn(),
    setSheet: jest.fn(),
    ...overrides,
  };
  const hook = renderHook(() => useConversationActions(input));
  return { hook, input, controller, requests, state };
}

const conversation = buildConversation("s1", {
  workspace_id: "workspace-1",
  title: "Release notes",
  unread: true,
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("gate answers", () => {
  it("answers a gate once while its answer is on its way", async () => {
    const { hook, input } = actions();
    let finish: () => void = () => undefined;
    const answer = jest.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    let first: Promise<void> | undefined;
    act(() => {
      first = hook.result.current.gateAction("g1", answer);
      void hook.result.current.gateAction("g1", answer);
    });
    expect(answer).toHaveBeenCalledTimes(1);
    expect(hook.result.current.resolving.has("g1")).toBe(true);
    await act(async () => {
      finish();
      await first;
    });
    expect(hook.result.current.resolving.has("g1")).toBe(false);
    expect(input.setError).toHaveBeenCalledWith(null);
  });

  it("shows why an answer failed and lets it be tried again", async () => {
    const { hook, input } = actions();
    const failing = () => Promise.reject(new Error(""));
    await act(async () => {
      await expect(
        hook.result.current.gateAction("g1", failing),
      ).rejects.toThrow();
    });
    expect(input.setError).toHaveBeenCalledWith(
      "Could not resolve this request.",
    );
    const answer = jest.fn(() => Promise.resolve());
    await act(() => hook.result.current.gateAction("g1", answer));
    expect(answer).toHaveBeenCalledTimes(1);
  });
});

describe("renaming", () => {
  it("opens the sheet with the current title and saves the trimmed name", async () => {
    const { hook, input, controller } = actions();
    act(() => {
      hook.result.current.rename(conversation);
    });
    expect(input.setSheet).toHaveBeenCalledWith("rename");
    expect(hook.result.current.renameText).toBe("Release notes");
    act(() => {
      hook.result.current.setRenameText("  Notes  ");
    });
    await act(() => hook.result.current.saveRename());
    expect(controller.rename).toHaveBeenCalledWith("s1", "Notes");
    expect(input.loadOverview).toHaveBeenCalledWith(true);
    expect(input.setSheet).toHaveBeenLastCalledWith(null);
    expect(hook.result.current.renaming).toBe(false);
  });

  it("renames an open session by its id", async () => {
    const { hook, controller } = actions();
    act(() => {
      hook.result.current.rename(
        buildHarnessSession({ id: "s9", title: "Old" }),
      );
    });
    act(() => {
      hook.result.current.setRenameText("New");
    });
    await act(() => hook.result.current.saveRename());
    expect(controller.rename).toHaveBeenCalledWith("s9", "New");
  });

  it("does not save a blank name and explains a failed rename", async () => {
    const { hook, input, controller } = actions();
    act(() => {
      hook.result.current.rename(conversation);
    });
    act(() => {
      hook.result.current.setRenameText("   ");
    });
    await act(() => hook.result.current.saveRename());
    expect(controller.rename).not.toHaveBeenCalled();
    controller.rename.mockRejectedValueOnce(new Error(""));
    act(() => {
      hook.result.current.setRenameText("Notes");
    });
    await act(() => hook.result.current.saveRename());
    expect(input.setError).toHaveBeenCalledWith(
      "Could not rename conversation.",
    );
    expect(input.setSheet).not.toHaveBeenCalledWith(null);
  });
});

describe("list changes", () => {
  it("deletes a chat after confirming, reloading the open chat and the lists", async () => {
    const alert = jest
      .spyOn(Alert, "alert")
      .mockImplementation(() => undefined);
    const { hook, input, controller, requests } = actions();
    hook.result.current.confirmDelete(conversation);
    const [title, message, buttons = []] = alert.mock.calls[0] ?? [];
    expect(title).toBe("Delete conversation?");
    expect(message).toContain("“Release notes”");
    expect(requests).toEqual([]);
    await act(async () => {
      for (const button of buttons)
        if (button.text === "Delete") button.onPress?.();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(requests).toEqual([expect.stringMatching(/^DELETE .*\/s1\/?$/)]);
    expect(controller.refresh).toHaveBeenCalled();
    expect(input.loadOverview).toHaveBeenCalledWith(true);
    expect(input.setSheet).toHaveBeenCalledWith(null);
  });

  it("names an untitled chat when asking", () => {
    const alert = jest
      .spyOn(Alert, "alert")
      .mockImplementation(() => undefined);
    const { hook } = actions();
    hook.result.current.confirmDelete(buildConversation("s2", { title: "" }));
    expect(alert.mock.calls[0]?.[1]).toContain("“New chat”");
  });

  it("marks unread chats read and read ones unread, without reloading another workspace's chat", async () => {
    const { hook, controller, requests } = actions({ workspaceId: "other" });
    await act(() => hook.result.current.markConversation(conversation));
    await act(() =>
      hook.result.current.markConversation({ ...conversation, unread: false }),
    );
    expect(requests).toEqual([
      expect.stringMatching(/^POST .*\/s1\/read$/),
      expect.stringMatching(/^POST .*\/s1\/unread$/),
    ]);
    expect(controller.refresh).not.toHaveBeenCalled();
  });

  it("runs one change at a time", async () => {
    const { hook, requests, state } = actions();
    let release: () => void = () => undefined;
    state.held = new Promise((resolve) => {
      release = resolve;
    });
    let first: Promise<void> | undefined;
    act(() => {
      first = hook.result.current.markConversation(conversation);
    });
    expect(hook.result.current.actionBusy).toBe(true);
    await act(() => hook.result.current.markConversation(conversation));
    await act(async () => {
      release();
      await first;
    });
    expect(requests).toHaveLength(1);
    expect(hook.result.current.actionBusy).toBe(false);
  });

  it("explains a failed change", async () => {
    const { hook, input, state } = actions();
    state.failing = true;
    await act(() => hook.result.current.deleteConversation(conversation));
    expect(input.setError).toHaveBeenLastCalledWith(expect.any(String));
    expect(input.loadOverview).not.toHaveBeenCalled();
    expect(input.setSheet).not.toHaveBeenCalled();
  });
});
