import { describe, expect, it, vi } from "vitest";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";
import type { HarnessEngine } from "@opencuria/chat-core/harnessModels";
import {
  buildEngine,
  buildRecentEntry,
  buildRecentModel,
} from "./workspaceChat.fixtures";
import { ChatCatalogStore, chatCatalogStore } from "./chatCatalogs";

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
    saveRecentModel: vi.fn(() => Promise.resolve(buildRecentModel("used"))),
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
    expect(state.recentModels).toEqual([buildRecentEntry("native-model")]);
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

  it("keeps the loaded catalogs when loading them again fails", async () => {
    const source = client();
    const store = started(source);
    await store.load();
    const loaded = store.getSnapshot();
    const failure = () => Promise.reject(new Error("no connection"));
    vi.mocked(source.listEngines).mockImplementation(failure);
    vi.mocked(source.listEngineModels).mockImplementation(failure);
    vi.mocked(source.listAgentConfigs).mockImplementation(failure);
    vi.mocked(source.listRecentModels).mockImplementation(failure);
    await store.load();
    const { catalogError, ...kept } = store.getSnapshot();
    expect(catalogError).toMatch(/Some model settings are unavailable/);
    expect({ ...kept, catalogError: null }).toEqual(loaded);
  });

  it("puts a used model first and saves it with its engine and mode", async () => {
    const source = client();
    const store = started(source);
    await store.load();
    const used = buildRecentEntry("sonnet", {
      effort: "high",
      harnessId: "claude",
      mode: "plan",
    });
    // A failed save is not the sent message's problem.
    vi.mocked(source.saveRecentModel).mockRejectedValue(new Error("down"));
    store.rememberModel(used);
    expect(store.getSnapshot().recentModels).toEqual([
      used,
      buildRecentEntry("native-model"),
    ]);
    expect(source.saveRecentModel).toHaveBeenCalledWith({
      model: "sonnet",
      effort: "high",
      harness_id: "claude",
      mode: "plan",
    });
  });

  it("keeps a model used while the list was loading", async () => {
    const store = started(client());
    const loading = store.load();
    store.rememberModel(buildRecentEntry("used"));
    await loading;
    const state = store.getSnapshot();
    expect(state.recentModels).toEqual([
      buildRecentEntry("used"),
      buildRecentEntry("native-model"),
    ]);
    expect(state.models).toHaveLength(1);
  });

  it("stays empty without a client", async () => {
    const store = started(null);
    await store.load();
    store.rememberModel(buildRecentEntry("used"));
    expect(store.getSnapshot()).toMatchObject({
      engines: [],
      recentModels: [],
    });
  });
});

describe("chatCatalogStore", () => {
  it("is one store per client, so roots share a used model", () => {
    const source = client();
    chatCatalogStore(source).rememberModel(buildRecentEntry("used"));
    expect(chatCatalogStore(source).getSnapshot().recentModels).toEqual([
      buildRecentEntry("used"),
    ]);
    expect(chatCatalogStore(client()).getSnapshot().recentModels).toEqual([]);
  });

  it("keeps loading for one root after another one stopped", async () => {
    const source = client();
    const store = chatCatalogStore(source);
    store.start();
    store.start();
    const loading = store.load();
    store.stop();
    await loading;
    expect(store.getSnapshot().models).toHaveLength(1);

    store.stop();
    await store.load();
    expect(source.listEngines).toHaveBeenCalledTimes(1);
  });

  it("is empty while signed out", () => {
    const store = chatCatalogStore(null);
    store.rememberModel(buildRecentEntry("used"));
    expect(store.getSnapshot().recentModels).toEqual([]);
  });
});
