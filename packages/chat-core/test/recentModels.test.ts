import { describe, expect, it } from "vitest";
import { buildHarnessSession } from "../src/harness.fixtures";
import type { HarnessEngine } from "../src/harnessModels";
import { buildProviderModel } from "../src/harnessModels.fixtures";
import {
  MAX_RECENT_MODELS,
  lastUsedSelection,
  recentModelChoice,
  recentModelEntries,
  recentModelInput,
  recentModelsIn,
  sessionRecentModel,
  withRecentModel,
  type RecentModelEntry,
} from "../src/recentModels";

function entry(
  id: string,
  overrides: Partial<RecentModelEntry> = {},
): RecentModelEntry {
  return { id, effort: "", harnessId: "native", mode: "build", ...overrides };
}

function engine(id: HarnessEngine["id"], connected: boolean): HarnessEngine {
  return {
    id,
    name: id,
    connected,
    default_model: null,
    default_effort: null,
    modes: ["build", "plan"],
  };
}

describe("recentModelEntries", () => {
  it("cleans the server's rows and keeps the newest of a model", () => {
    expect(
      recentModelEntries([
        { model: " b ", effort: "High", harness_id: "codex", mode: "plan" },
        { model: "a", effort: "" },
        { model: "b", effort: "low" },
        { model: "" },
        {},
      ]),
    ).toEqual([
      entry("b", { effort: "high", harnessId: "codex", mode: "plan" }),
      entry("a"),
    ]);
  });

  it("round-trips an entry with its engine and mode", () => {
    const used = entry("sonnet", {
      effort: "high",
      harnessId: "claude",
      mode: "plan",
    });
    expect(recentModelInput(used)).toEqual({
      model: "sonnet",
      effort: "high",
      harness_id: "claude",
      mode: "plan",
    });
    expect(recentModelEntries([recentModelInput(used)])).toEqual([used]);
  });
});

describe("sessionRecentModel", () => {
  const session = buildHarnessSession({
    model: "",
    reasoning_effort: "High",
    harness_id: "codex",
    mode: "plan",
  });

  it("takes what the server admitted, else the requested model", () => {
    const run = { effort: "high", harnessId: "codex", mode: "plan" } as const;
    expect(sessionRecentModel({ ...session, model: "gpt" }, "other")).toEqual(
      entry("gpt", run),
    );
    expect(sessionRecentModel(session, "asked")).toEqual(entry("asked", run));
  });

  it("is none for a chat on its agent's default", () => {
    expect(sessionRecentModel(session, " ")).toBeNull();
  });
});

it("moves a used model to the front with its new selection", () => {
  const used = entry("b", { effort: "low", harnessId: "claude" });
  expect(withRecentModel([entry("a"), entry("b"), entry("c")], used)).toEqual([
    used,
    entry("a"),
    entry("c"),
  ]);
});

it("shows only models the catalog still has, up to the limit", () => {
  const ids = Array.from({ length: 8 }, (_, index) => `m${String(index)}`);
  const catalog = ids.map((id) => buildProviderModel({ id }));
  const recent = ["gone", ...ids].map((id) => entry(id));
  expect(recentModelsIn(catalog, recent).map((model) => model.id)).toEqual(
    ids.slice(0, MAX_RECENT_MODELS),
  );
});

describe("lastUsedSelection", () => {
  const claude = entry("sonnet", { harnessId: "claude" });

  it.each([
    { case: "nothing was used", recent: [], engines: [], id: undefined },
    {
      case: "the built-in engine was used",
      recent: [entry("a"), claude],
      engines: [],
      id: "a",
    },
    {
      case: "a connected engine was used",
      recent: [claude, entry("a")],
      engines: [engine("claude", true)],
      id: "sonnet",
    },
    {
      case: "the engine is not connected any more",
      recent: [claude, entry("a")],
      engines: [engine("claude", false)],
      id: undefined,
    },
  ])("gives $id when $case", ({ recent, engines, id }) => {
    expect(lastUsedSelection(recent, engines)?.id).toBe(id);
  });
});

it("chooses a recent model with an effort it still supports", () => {
  const models = [
    buildProviderModel({
      id: "a",
      reasoning_efforts: ["low", "high"],
      default_effort: "low",
    }),
  ];
  expect(recentModelChoice(entry("a", { effort: "high" }), models)).toEqual({
    model: "a",
    effort: "high",
  });
  expect(recentModelChoice(entry("a", { effort: "max" }), models)).toEqual({
    model: "a",
    effort: "low",
  });
  expect(recentModelChoice(entry("gone"), models)).toBeUndefined();
});
