import { act, renderHook } from "@testing-library/react-native";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import type { HarnessSession } from "@opencuria/chat-core/harness";
import type { HarnessEngine } from "@opencuria/chat-core/harnessModels";
import type { RecentModelEntry } from "@opencuria/chat-core/recentModels";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";
import {
  buildAgentConfig,
  buildEngine,
  buildRecentEntry,
} from "./workspaceChat.fixtures";
import { useModelSelection } from "./useModelSelection";

type Fixtures = typeof import("../ui/testing.fixtures");

// The model sheet module draws icons; this test uses only its engine list.
jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);

const models = [
  buildProviderModel({ id: "fast", reasoning_efforts: ["low", "high"] }),
  buildProviderModel({ id: "deep", reasoning_efforts: ["low", "high"] }),
];
const agentConfigs = [
  buildAgentConfig("build", { model: "fast", effort: "low" }),
  buildAgentConfig("plan", { model: "deep", effort: "high" }),
];
const connected = [buildEngine("native"), buildEngine("claude")];
const accountA = { name: "a" };

interface Props {
  client: object | null;
  workspaceId: string | null;
  session: HarnessSession | null;
  /** An open chat whose session is still loading has only its id. */
  activeSessionId?: string;
  recentModels?: RecentModelEntry[];
  engines?: HarnessEngine[];
}

function renderSelection(initial: Partial<Props> = {}) {
  return renderHook(
    ({
      client,
      workspaceId,
      session,
      activeSessionId,
      recentModels = [],
      engines = connected,
    }: Props) =>
      useModelSelection({
        client,
        workspaceId,
        activeSessionId: activeSessionId ?? session?.id ?? null,
        activeSession: session,
        engines,
        models,
        engineModels: { claude: [buildProviderModel({ id: "sonnet" })] },
        agentConfigs,
        recentModels,
      }),
    {
      initialProps: {
        client: accountA,
        workspaceId: "w1",
        session: null,
        ...initial,
      },
    },
  );
}

it("starts a new chat with the agent defaults of its mode", () => {
  const view = renderSelection();
  expect(view.result.current).toMatchObject({
    harness: "native",
    mode: "build",
    model: "fast",
    effort: "low",
  });
  act(() => {
    view.result.current.selectAgent("native", "plan");
  });
  expect(view.result.current).toMatchObject({ model: "deep", effort: "high" });
});

it("keeps a picked model when the mode changes and drops it in another workspace", () => {
  const view = renderSelection();
  act(() => {
    view.result.current.selectModel("deep");
  });
  act(() => {
    view.result.current.setMode("plan");
  });
  expect(view.result.current).toMatchObject({ model: "deep", effort: "low" });

  view.rerender({ client: accountA, workspaceId: "w2", session: null });
  expect(view.result.current).toMatchObject({ model: "deep", effort: "high" });
});

it("carries a new chat's picks into the next workspace", () => {
  const view = renderSelection();
  act(() => {
    view.result.current.selectEffort("high");
    view.result.current.setSkillIds(["skill-1"]);
    view.result.current.carrySelection();
  });
  view.rerender({ client: accountA, workspaceId: "w2", session: null });
  expect(view.result.current).toMatchObject({
    model: "fast",
    effort: "high",
    skillIds: ["skill-1"],
  });

  view.rerender({ client: accountA, workspaceId: "w3", session: null });
  expect(view.result.current).toMatchObject({ model: "fast", effort: "low" });
});

it("shows an open chat's own choice and follows its changes", () => {
  const session = buildHarnessSession({
    id: "s1",
    harness_id: "claude",
    mode: "plan",
    model: "sonnet",
    reasoning_effort: "",
    skill_ids: ["skill-1"],
  });
  const view = renderSelection({ session });
  expect(view.result.current).toMatchObject({
    harness: "claude",
    mode: "plan",
    model: "sonnet",
    // The chat's messages show what they were sent with, not the composer.
    skillIds: [],
  });
  // An open chat keeps its engine.
  act(() => {
    view.result.current.selectAgent("native", "build");
  });
  expect(view.result.current.harness).toBe("claude");

  view.rerender({
    client: accountA,
    workspaceId: "w1",
    session: { ...session, model: "opus" },
  });
  expect(view.result.current.model).toBe("opus");

  // A new chat keeps the engine and mode, with that engine's defaults.
  view.rerender({ client: accountA, workspaceId: "w1", session: null });
  expect(view.result.current).toMatchObject({
    harness: "claude",
    mode: "plan",
    model: "sonnet",
  });
});

it("offers no agent default while an open chat is still loading", () => {
  const view = renderSelection({
    activeSessionId: "s1",
    recentModels: [buildRecentEntry("deep")],
  });
  expect(view.result.current.followsAgentDefault).toBe(false);

  const session = buildHarnessSession({ id: "s1", model: "fast" });
  view.rerender({ client: accountA, workspaceId: "w1", session });
  expect(view.result.current.model).toBe("fast");
});

it("keeps picked skills while their chat changes and drops them with the chat", () => {
  const session = buildHarnessSession({ id: "s1", model: "fast" });
  const view = renderSelection({ session });
  act(() => {
    view.result.current.setSkillIds(["skill-1"]);
  });
  view.rerender({
    client: accountA,
    workspaceId: "w1",
    session: { ...session, model: "deep", skill_ids: ["skill-2"] },
  });
  expect(view.result.current).toMatchObject({
    model: "deep",
    skillIds: ["skill-1"],
  });

  view.rerender({
    client: accountA,
    workspaceId: "w1",
    session: buildHarnessSession({ id: "s2", model: "deep" }),
  });
  expect(view.result.current.skillIds).toEqual([]);
});

it("keeps a chat stored without a model on the agent default until a pick", () => {
  // A scheduled run's chat: the session has no model, its runs use the agent default.
  const session = buildHarnessSession({ id: "s1", model: "" });
  const view = renderSelection({ session });
  expect(view.result.current).toMatchObject({
    model: "",
    effort: "",
    followsAgentDefault: true,
  });
  act(() => {
    view.result.current.selectModel("deep");
  });
  expect(view.result.current.model).toBe("deep");
  act(() => {
    view.result.current.selectEffort("high");
  });
  expect(view.result.current.effort).toBe("high");
  act(() => {
    view.result.current.selectModel("");
  });
  expect(view.result.current).toMatchObject({
    model: "",
    effort: "",
    followsAgentDefault: true,
  });
});

it.each([
  { chat: "a chat with its own model", session: { id: "s1", model: "deep" } },
  { chat: "a new chat", session: null },
])("offers no agent default to $chat", ({ session }) => {
  const view = renderSelection({
    session: session && buildHarnessSession(session),
  });
  const { model } = view.result.current;
  expect(view.result.current.followsAgentDefault).toBe(false);
  act(() => {
    view.result.current.selectModel("");
  });
  expect(view.result.current.model).toBe(model);
});

it("switches a new chat's engine and starts skills over for another account", () => {
  const view = renderSelection();
  act(() => {
    view.result.current.setSkillIds(["skill-1"]);
    view.result.current.selectAgent("claude", "build");
  });
  expect(view.result.current).toMatchObject({
    harness: "claude",
    model: "sonnet",
    skillIds: ["skill-1"],
  });
  act(() => {
    view.result.current.setSkillIds((current) => [...current, "skill-2"]);
  });
  expect(view.result.current.skillIds).toEqual(["skill-1", "skill-2"]);

  view.rerender({ client: { name: "b" }, workspaceId: "w1", session: null });
  expect(view.result.current.skillIds).toEqual([]);
});

describe("the last used selection", () => {
  const claudeChat = buildRecentEntry("sonnet", {
    harnessId: "claude",
    mode: "plan",
  });
  const deepChat = buildRecentEntry("deep", { effort: "high" });
  const newChat = { client: accountA, workspaceId: "w1", session: null };

  it("starts a new chat once it is loaded, with its engine and mode", () => {
    const view = renderSelection();
    expect(view.result.current).toMatchObject({ harness: "native" });
    view.rerender({ ...newChat, recentModels: [claudeChat, deepChat] });
    expect(view.result.current).toMatchObject({
      harness: "claude",
      mode: "plan",
      model: "sonnet",
    });
  });

  it("starts the next new chat, whatever chat was open before", () => {
    const session = buildHarnessSession({ id: "s1", harness_id: "claude" });
    const view = renderSelection({ session, recentModels: [deepChat] });
    expect(view.result.current.harness).toBe("claude");
    view.rerender({ ...newChat, recentModels: [deepChat] });
    expect(view.result.current).toMatchObject({
      harness: "native",
      mode: "build",
      model: "deep",
      effort: "high",
    });
  });

  it("keeps its model when only the mode changes, and leaves it with its engine", () => {
    const view = renderSelection({ recentModels: [deepChat] });
    act(() => {
      view.result.current.selectAgent("native", "plan");
    });
    expect(view.result.current).toMatchObject({
      mode: "plan",
      model: "deep",
      effort: "high",
    });
    act(() => {
      view.result.current.selectAgent("claude", "plan");
    });
    expect(view.result.current).toMatchObject({
      harness: "claude",
      model: "sonnet",
    });
  });

  it("does not replace what the user picked", () => {
    const view = renderSelection({ recentModels: [claudeChat] });
    act(() => {
      view.result.current.selectAgent("native", "build");
    });
    view.rerender({ ...newChat, recentModels: [deepChat, claudeChat] });
    expect(view.result.current).toMatchObject({
      harness: "native",
      model: "fast",
    });
    act(() => {
      view.result.current.selectModel("fast");
    });
    view.rerender({ ...newChat, recentModels: [claudeChat] });
    expect(view.result.current).toMatchObject({
      harness: "native",
      model: "fast",
    });
  });

  it("falls back to the defaults without its engine or its model", () => {
    const view = renderSelection({
      recentModels: [claudeChat],
      engines: [
        buildEngine("native"),
        buildEngine("claude", { connected: false }),
      ],
    });
    expect(view.result.current).toMatchObject({
      harness: "native",
      model: "fast",
    });
    view.rerender({
      ...newChat,
      recentModels: [buildRecentEntry("gone", { mode: "plan" })],
    });
    expect(view.result.current).toMatchObject({ mode: "plan", model: "deep" });
  });
});
