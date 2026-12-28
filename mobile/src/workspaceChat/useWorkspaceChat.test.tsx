import {
  mockClient,
  mockController,
  mockRunSent,
  mockUseSession,
  resetMainScreenMocks,
  sessionValue,
} from "../screens/MainScreen.fixtures";
import { act, renderHook, waitFor } from "@testing-library/react-native";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import { ChatController } from "../state/chat/chatController";
import { useWorkspaceChat } from "./useWorkspaceChat";
import {
  buildEngine,
  buildRecentModel,
  buildSkill,
} from "./workspaceChat.fixtures";

beforeEach(resetMainScreenMocks);

function account(name: string) {
  const client = mockClient();
  client.skills.list.mockResolvedValue([buildSkill(name)]);
  return client;
}

it("shows another account's lists only once they load", async () => {
  mockUseSession.mockReturnValue(sessionValue(account("first")));
  const view = renderHook(() => useWorkspaceChat());
  await waitFor(() => {
    expect(view.result.current.skills.map((item) => item.id)).toEqual([
      "first",
    ]);
  });
  expect(view.result.current.workspaceId).toBe("workspace-a");

  const second = account("second");
  let answer: (skills: SelectableSkill[]) => void = () => undefined;
  second.skills.list.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        answer = resolve;
      }),
  );
  mockUseSession.mockReturnValue(sessionValue(second));
  view.rerender({});
  expect(view.result.current.skills).toEqual([]);
  expect(view.result.current.workspaces).toEqual([]);
  expect(view.result.current.workspaceId).toBeNull();
  await act(async () => {
    answer([buildSkill("second")]);
    await Promise.resolve();
  });
  await waitFor(() => {
    expect(view.result.current.skills.map((item) => item.id)).toEqual([
      "second",
    ]);
  });
  view.unmount();
});

it("shows a sent run on the Live Activity with its workspace's name", async () => {
  mockUseSession.mockReturnValue(sessionValue(account("first")));
  const view = renderHook(() => useWorkspaceChat());
  await waitFor(() => {
    expect(view.result.current.workspaces).toHaveLength(1);
  });
  const [workspace] = view.result.current.workspaces;
  const run = {
    sessionId: "s1",
    workspaceId: workspace?.id ?? "",
    title: "Chat",
  };
  const request = Promise.resolve();
  const options = jest.mocked(ChatController).mock.lastCall?.[1];
  options?.onRunSent?.(run, request);
  options?.onRunSent?.({ ...run, workspaceId: "gone" }, request);
  expect(mockRunSent.mock.calls).toEqual([
    [{ ...run, workspaceName: workspace?.name }, request],
    [{ ...run, workspaceId: "gone", workspaceName: "" }, request],
  ]);
  view.unmount();
});

it("opens the chat just created again after the server was away", async () => {
  const online = sessionValue(account("first"));
  mockUseSession.mockReturnValue(online);
  const view = renderHook(() => useWorkspaceChat());
  await waitFor(() => {
    expect(view.result.current.workspaceId).toBe("workspace-a");
  });
  expect(mockController.newChat).toHaveBeenCalledTimes(1);

  const away = { ...online, offline: true };
  mockUseSession.mockReturnValue(away);
  view.rerender({});
  // The server is back and answers before the app knows it.
  jest.mocked(ChatController).mock.lastCall?.[1]?.onMoved?.(null, "created");
  mockUseSession.mockReturnValue({ ...away, offline: false });
  view.rerender({});
  await waitFor(() => {
    expect(mockController.openWorkspace.mock.calls).toEqual([
      ["workspace-a", "created"],
    ]);
  });
  expect(mockController.newChat).toHaveBeenCalledTimes(1);
  view.unmount();
});

it("starts a new chat with the model of a message delivered late", async () => {
  const client = account("first");
  client.harness.listRecentModels.mockResolvedValue([
    buildRecentModel("earlier"),
  ]);
  mockUseSession.mockReturnValue(sessionValue(client));
  const view = renderHook(() => useWorkspaceChat());
  await waitFor(() => {
    expect(view.result.current.recentModels).toHaveLength(1);
  });
  // An earlier start of the app left it on its way.
  const onAccepted = mockController.resumeMessages.mock.lastCall?.[1];
  const chat = buildHarnessSession({ model: "", reasoning_effort: "high" });
  act(() => {
    onAccepted?.(chat, "asked-for");
  });
  expect(view.result.current.recentModels.map((entry) => entry.id)).toEqual([
    "asked-for",
    "earlier",
  ]);
  expect(client.harness.saveRecentModel).toHaveBeenCalledWith(
    expect.objectContaining({ model: "asked-for", effort: "high" }),
  );
  // A chat that follows its agent's default used no model of its own.
  act(() => {
    onAccepted?.(chat, "");
  });
  expect(client.harness.saveRecentModel).toHaveBeenCalledTimes(1);
  view.unmount();
});

it("starts a new chat with the last used engine and keeps what is typed", async () => {
  const client = account("first");
  client.harness.listEngines.mockResolvedValue([
    buildEngine("native"),
    buildEngine("claude"),
  ]);
  let answer: () => void = () => undefined;
  client.harness.listRecentModels.mockReturnValue(
    new Promise((resolve) => {
      answer = () => {
        resolve([
          { ...buildRecentModel("sonnet"), harness_id: "claude", mode: "plan" },
        ]);
      };
    }),
  );
  mockUseSession.mockReturnValue(sessionValue(client));
  const view = renderHook(() => useWorkspaceChat());
  await waitFor(() => {
    expect(view.result.current.draftScope).not.toBeNull();
  });
  act(() => {
    view.result.current.setComposerText("typed early");
  });
  await act(async () => {
    answer();
    await Promise.resolve();
  });
  await waitFor(() => {
    expect(view.result.current.harness).toBe("claude");
  });
  expect(view.result.current.mode).toBe("plan");
  expect(view.result.current.draft).toBe("typed early");
  act(() => {
    view.result.current.selectAgent("native", "build");
  });
  expect(view.result.current.harness).toBe("native");
  expect(view.result.current.draft).toBe("typed early");
  view.unmount();
});

it("adds the skills of a text that comes back to the picked ones", async () => {
  mockUseSession.mockReturnValue(sessionValue(account("first")));
  const view = renderHook(() => useWorkspaceChat());
  await waitFor(() => {
    expect(view.result.current.workspaceId).toBe("workspace-a");
  });
  act(() => {
    view.result.current.setSkillIds(["picked"]);
  });
  const outbox = jest.mocked(ChatController).mock.lastCall?.[1]?.outbox?.();
  act(() => {
    outbox?.hold("new:workspace-a", "Use pnpm", ["picked", "own"]).giveBack();
  });
  expect(view.result.current.draft).toBe("Use pnpm");
  expect(view.result.current.skillIds).toEqual(["picked", "own"]);
  view.unmount();
});
