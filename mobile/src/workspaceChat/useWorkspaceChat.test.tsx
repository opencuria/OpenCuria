import {
  mockClient,
  mockRunSent,
  mockUseSession,
  resetMainScreenMocks,
  sessionValue,
} from "../screens/MainScreen.fixtures";
import { act, renderHook, waitFor } from "@testing-library/react-native";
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
