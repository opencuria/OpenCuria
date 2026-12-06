import {
  mockClient,
  mockUseSession,
  resetMainScreenMocks,
  sessionValue,
} from "../screens/MainScreen.fixtures";
import { act, renderHook, waitFor } from "@testing-library/react-native";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import { useWorkspaceChat } from "./useWorkspaceChat";
import { buildSkill } from "./workspaceChat.fixtures";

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
