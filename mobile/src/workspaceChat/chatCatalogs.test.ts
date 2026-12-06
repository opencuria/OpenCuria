import { describe, expect, it, vi } from "vitest";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";
import type { HarnessEngine } from "@opencuria/chat-core/harnessModels";
import { buildEngine, buildRecentModel } from "./workspaceChat.fixtures";
import { ChatCatalogStore } from "./chatCatalogs";

type CatalogClient = NonNullable<
  ConstructorParameters<typeof ChatCatalogStore>[0]
>;

const native = buildEngine("native");
const claude = buildEngine("claude");

function client(overrides: Partial<CatalogClient> = {}): CatalogClient {
  return {
    listEngines: vi.fn(() => Promise.resolve([native, claude])),
    listEngineModels: vi.fn((engine: string) =>
      Promise.resolve([buildProviderModel({ id: `${engine}-model` })]),
    ),
    listAgentConfigs: vi.fn(() => Promise.resolve([])),
    listRecentModels: vi.fn(() =>
      Promise.resolve([buildRecentModel("native-model")]),
    ),
    ...overrides,
  };
}

function started(source: CatalogClient | null): ChatCatalogStore {
  const store = new ChatCatalogStore(source);
  store.start();
  return store;
}

describe("ChatCatalogStore", () => {
  it("loads every engine's models, agent defaults and recent models", async () => {
    const store = started(client());
    await store.load();
    const state = store.getSnapshot();
    expect(state.engines.map((engine) => engine.id)).toEqual([
      "native",
      "claude",
    ]);
    expect(state.models.map((model) => model.id)).toEqual(["native-model"]);
    expect(Object.keys(state.engineModels)).toEqual(["claude"]);
    expect(state.recentModels).toHaveLength(1);
    expect(state.catalogError).toBeNull();
  });

  it("keeps what loaded and says when an engine's models are missing", async () => {
    const store = started(
      client({
        listEngineModels: vi.fn((engine: string) =>
          engine === "claude"
            ? Promise.reject(new Error("offline provider"))
            : Promise.resolve([buildProviderModel({ id: "native-model" })]),
        ),
      }),
    );
    await store.load();
    const state = store.getSnapshot();
    expect(state.models).toHaveLength(1);
    expect(state.engineModels).toEqual({});
    expect(state.catalogError).toMatch(/Some model settings are unavailable/);
  });

  it("drops answers after stop and answers of an older request", async () => {
    let answer: (engines: HarnessEngine[]) => void = () => undefined;
    const slow = client({
      listEngines: vi
        .fn<CatalogClient["listEngines"]>()
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              answer = resolve;
            }),
        )
        .mockResolvedValue([native]),
    });
    const store = started(slow);
    const first = store.load();
    await store.load();
    answer([native, claude]);
    await first;
    expect(store.getSnapshot().engines).toEqual([native]);

    store.stop();
    await store.load();
    expect(slow.listEngines).toHaveBeenCalledTimes(2);
  });

  it("stays empty without a client", async () => {
    const store = started(null);
    await store.load();
    expect(store.getSnapshot().engines).toEqual([]);
  });
});
