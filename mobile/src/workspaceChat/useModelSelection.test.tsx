import { act, renderHook } from "@testing-library/react-native";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";
import type { HarnessSession } from "@opencuria/chat-core/harness";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";
import { buildAgentConfig, buildEngine } from "./workspaceChat.fixtures";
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
const engines = [buildEngine("native"), buildEngine("claude")];
const accountA = { name: "a" };

interface Props {
  client: object | null;
  workspaceId: string | null;
  session: HarnessSession | null;
}

function renderSelection(initial: Partial<Props> = {}) {
  const onNewChatEngine = jest.fn();
  const view = renderHook(
    ({ client, workspaceId, session }: Props) =>
      useModelSelection({
        client,
        workspaceId,
        activeSessionId: session?.id ?? null,
        activeSession: session,
        engines,
        models,
        engineModels: { claude: [buildProviderModel({ id: "sonnet" })] },
        agentConfigs,
        onNewChatEngine,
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
  return { view, onNewChatEngine };
}

it("starts a new chat with the agent defaults of its mode", () => {
  const { view } = renderSelection();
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
  const { view } = renderSelection();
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
  const { view } = renderSelection();
  act(() => {
    view.result.current.selectEffort("high");
    view.result.current.carrySelection();
  });
  view.rerender({ client: accountA, workspaceId: "w2", session: null });
  expect(view.result.current).toMatchObject({ model: "fast", effort: "high" });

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
  const { view, onNewChatEngine } = renderSelection({ session });
  expect(view.result.current).toMatchObject({
    harness: "claude",
    mode: "plan",
    model: "sonnet",
    skillIds: ["skill-1"],
  });
  // An open chat keeps its engine.
  act(() => {
    view.result.current.selectAgent("native", "build");
  });
  expect(view.result.current.harness).toBe("claude");
  expect(onNewChatEngine).not.toHaveBeenCalled();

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

it("keeps a chat stored without a model on the agent default until a pick", () => {
  // A scheduled run's chat: the session has no model, its runs use the agent default.
  const session = buildHarnessSession({ id: "s1", model: "" });
  const { view } = renderSelection({ session });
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
  const { view } = renderSelection({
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
  const { view, onNewChatEngine } = renderSelection();
  act(() => {
    view.result.current.setSkillIds(["skill-1"]);
    view.result.current.selectAgent("claude", "build");
  });
  expect(onNewChatEngine).toHaveBeenCalledWith("claude");
  expect(view.result.current).toMatchObject({
    harness: "claude",
    model: "sonnet",
    skillIds: ["skill-1"],
  });

  view.rerender({ client: { name: "b" }, workspaceId: "w1", session: null });
  expect(view.result.current.skillIds).toEqual([]);
});
