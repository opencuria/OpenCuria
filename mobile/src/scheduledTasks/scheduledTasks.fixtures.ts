/**
 * Tasks, runs, workspaces, a catalog and a client double shared by the
 * scheduled task tests; times are on the test machine's clock.
 */
import type { OpenCuriaClient } from "@opencuria/client/client";
import { buildClient } from "@opencuria/client/client.fixtures";
import type {
  ScheduledTask,
  ScheduledTaskRun,
} from "@opencuria/chat-core/scheduledTasks";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { buildProviderModel } from "@opencuria/chat-core/harnessModels.fixtures";
import {
  buildScheduledTask,
  buildScheduledTaskRun,
} from "@opencuria/chat-core/scheduledTasks.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import { present } from "../platform/expectations.fixtures";
import type { AgentCatalog } from "./scheduledTaskForm";

/** Tuesday, 3 November 2026, 11:00 on the test machine's clock. */
export const NOW = new Date(2026, 10, 3, 11, 0);
export const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, 10, day, hour, minute).toISOString();

export function workspace(
  id: string,
  name: string,
  status: Workspace["status"] = "running",
): Workspace {
  return buildWorkspace({
    id,
    name,
    status,
    runner_id: "runner",
    created_at: at(1, 9),
    updated_at: at(1, 9),
  });
}

export const billing = workspace("ws-billing", "billing-service");
export const api = workspace("ws-api", "api-gateway", "stopped");

export function task(overrides: Partial<ScheduledTask>): ScheduledTask {
  return buildScheduledTask({
    id: "task",
    workspace_id: billing.id,
    prompt: "Do it",
    model: "sonnet",
    reasoning_effort: "high",
    recurrence: "weekly",
    weekdays: [0, 1, 2, 3, 4],
    local_time: "14:30",
    next_run_at: at(3, 14, 30),
    created_at: at(1, 9),
    updated_at: at(1, 9),
    ...overrides,
  });
}

export const deps = task({ id: "task-deps", name: "Dependency review" });
const nightly = task({
  id: "task-nightly",
  name: "Nightly test sweep",
  recurrence: "daily",
  weekdays: [],
  local_time: "02:00",
  is_running: true,
  next_run_at: at(4, 2),
});
export const flaky = task({
  id: "task-flaky",
  name: "Flaky test triage",
  workspace_id: api.id,
  enabled: false,
});

export function run(overrides: Partial<ScheduledTaskRun>): ScheduledTaskRun {
  return buildScheduledTaskRun({
    id: "run",
    scheduled_for: at(2, 14, 30),
    session_id: "session",
    started_at: at(2, 14, 30),
    finished_at: at(2, 14, 36),
    ...overrides,
  });
}

export const skills: SelectableSkill[] = [
  {
    id: "skill-review",
    name: "Code review checklist",
    description: "Reviews a pull request.",
    plugin_id: "plugin-review",
    plugin_name: "Reviews",
    scope: "personal",
  },
];

export const catalog: AgentCatalog = {
  engines: [
    {
      id: "native",
      name: "OpenCuria",
      modes: ["build", "plan"],
      connected: true,
      default_model: null,
      default_effort: null,
    },
  ],
  models: [
    buildProviderModel({
      id: "sonnet",
      name: "Sonnet",
      reasoning_efforts: ["low", "high"],
      default_effort: "low",
      supports_tools: true,
    }),
  ],
  engineModels: {},
  agentConfigs: [{ agent: "build", model: "sonnet", effort: "high" }],
  recentModelIds: [],
  error: null,
};

export function mockClient(tasks = [deps, nightly, flaky]) {
  return {
    instance: {
      version: jest.fn(() => Promise.resolve({ version: "1.0", major: 1 })),
    },
    scheduledTasks: {
      list: jest.fn().mockResolvedValue(tasks),
      create: jest.fn((input: Record<string, unknown>) =>
        Promise.resolve(
          task({ ...input, id: "task-new", next_run_at: at(4, 8, 15) }),
        ),
      ),
      update: jest.fn((id: string, patch: Record<string, unknown>) =>
        Promise.resolve({
          ...present(tasks.find((item) => item.id === id)),
          ...patch,
        }),
      ),
      delete: jest.fn().mockResolvedValue(undefined),
      run: jest.fn().mockResolvedValue(run({ status: "running" })),
      runs: jest.fn().mockResolvedValue([
        run({
          id: "run-failed",
          status: "error",
          error: "Workspace did not start.",
          session_id: "session-failed",
          configuration_snapshot: { workspace_id: "ws-before" },
        }),
        run({ id: "run-ok", scheduled_for: at(1, 14, 30) }),
      ]),
    },
    realtime: {
      on: jest.fn<() => void, [string, () => void]>(() => () => undefined),
      onReconnect: jest.fn<() => void, [() => void]>(() => () => undefined),
    },
  };
}

const builtClients = new WeakMap<
  ReturnType<typeof mockClient>,
  OpenCuriaClient
>();

/**
 * The double where the code under test takes a client; tests keep the mocks.
 * One typed client per mock set, so a test can compare it and a rerender keeps it.
 */
export function asClient(
  client: ReturnType<typeof mockClient>,
): OpenCuriaClient {
  const built = builtClients.get(client) ?? buildClient(client);
  builtClients.set(client, built);
  return built;
}
