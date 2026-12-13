import { act, renderHook } from "@testing-library/react-native";
import { buildAgentConfig, buildRecentModel } from "./workspaceChat.fixtures";
import { useChatCatalogs } from "./useChatCatalogs";

type CatalogSource = NonNullable<Parameters<typeof useChatCatalogs>[0]>;

function account(model: string) {
  const harness = {
    listEngines: jest.fn(() => Promise.resolve([])),
    listEngineModels: jest.fn(() => Promise.resolve([])),
    listAgentConfigs: jest.fn(() =>
      Promise.resolve([buildAgentConfig("build", { model })]),
    ),
    listRecentModels: jest.fn(() => Promise.resolve([buildRecentModel(model)])),
  };
  return { harness } satisfies CatalogSource;
}

function renderCatalogs(client: CatalogSource) {
  return renderHook(
    ({ current, offline }: { current: CatalogSource; offline: boolean }) =>
      useChatCatalogs(current, offline),
    { initialProps: { current: client, offline: false } },
  );
}

it("shows a new account's catalogs only, never the previous account's", async () => {
  const first = account("first-model");
  const view = renderCatalogs(first);
  await act(() => view.result.current.loadCatalogs());
  expect(view.result.current.recentModels.map((row) => row.model)).toEqual([
    "first-model",
  ]);

  const second = account("second-model");
  view.rerender({ current: second, offline: false });
  expect(view.result.current.recentModels).toEqual([]);
  expect(view.result.current.agentConfigs).toEqual([]);
  await act(() => view.result.current.loadCatalogs());
  expect(view.result.current.recentModels.map((row) => row.model)).toEqual([
    "second-model",
  ]);
});

it("does not load offline", async () => {
  const client = account("model");
  const view = renderCatalogs(client);
  view.rerender({ current: client, offline: true });
  await act(() => view.result.current.loadCatalogs());
  expect(client.harness.listEngines).not.toHaveBeenCalled();
});
