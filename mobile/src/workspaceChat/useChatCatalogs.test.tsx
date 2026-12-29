import { act, renderHook } from "@testing-library/react-native";
import {
  buildAgentConfig,
  buildRecentEntry,
  buildRecentModel,
} from "./workspaceChat.fixtures";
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
    saveRecentModel: jest.fn(() => Promise.resolve(buildRecentModel(model))),
  };
  return { harness } satisfies CatalogSource;
}

interface Props {
  current: CatalogSource | null;
  offline: boolean;
}

function renderCatalogs(client: CatalogSource) {
  return renderHook(
    ({ current, offline }: Props) => useChatCatalogs(current, offline),
    { initialProps: { current: client, offline: false } },
  );
}

it("shows a new account's catalogs only, never the previous account's", async () => {
  const first = account("first-model");
  const view = renderCatalogs(first);
  await act(() => view.result.current.loadCatalogs());
  expect(view.result.current.recentModels.map((entry) => entry.id)).toEqual([
    "first-model",
  ]);

  const second = account("second-model");
  view.rerender({ current: second, offline: false });
  expect(view.result.current.recentModels).toEqual([]);
  expect(view.result.current.agentConfigs).toEqual([]);
  await act(() => view.result.current.loadCatalogs());
  expect(view.result.current.recentModels.map((entry) => entry.id)).toEqual([
    "second-model",
  ]);
});

it("is empty after signing out", async () => {
  const view = renderCatalogs(account("model"));
  await act(() => view.result.current.loadCatalogs());
  view.rerender({ current: null, offline: false });
  await act(() => view.result.current.loadCatalogs());
  expect(view.result.current).toMatchObject({
    agentConfigs: [],
    recentModels: [],
  });
});

it("shows a used model at once, in every root of the account", async () => {
  const client = account("old");
  const main = renderCatalogs(client);
  const companion = renderCatalogs(client);
  await act(() => main.result.current.loadCatalogs());
  act(() => {
    companion.result.current.rememberModel(
      buildRecentEntry("new", { harnessId: "claude" }),
    );
  });
  for (const root of [main, companion])
    expect(root.result.current.recentModels.map((entry) => entry.id)).toEqual([
      "new",
      "old",
    ]);
  // The other root still loads after one is gone.
  companion.unmount();
  await act(() => main.result.current.loadCatalogs());
  expect(client.harness.listRecentModels).toHaveBeenCalledTimes(2);
});

it("does not load offline", async () => {
  const client = account("model");
  const view = renderCatalogs(client);
  view.rerender({ current: client, offline: true });
  await act(() => view.result.current.loadCatalogs());
  expect(client.harness.listEngines).not.toHaveBeenCalled();
});
