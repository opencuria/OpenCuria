import type { ScheduledTaskRun } from "@opencuria/chat-core/scheduledTasks";
import type { NativeFormSection } from "../ui/NativeForm.types";
import {
  enterRow,
  hasRow,
  pressRow,
  rowById,
  rowIds,
  rowOfKind,
  toggleRow,
} from "../ui/formRows.fixtures";
import {
  blankTaskForm,
  taskFormFromTask,
  type TaskForm,
} from "./scheduledTaskForm";
import {
  confirmDeleteTask,
  runTaskNow,
  setTaskEnabled,
} from "./scheduledTaskOperations";
import {
  taskSheetSections,
  type TaskSheetContext,
} from "./scheduledTaskSections";
import {
  NOW,
  api,
  asClient,
  billing,
  catalog,
  deps,
  flaky,
  mockClient,
  run,
  skills,
  task,
} from "./scheduledTasks.fixtures";

jest.mock("./scheduledTaskOperations", () => ({
  runTaskNow: jest.fn(() => Promise.resolve(null)),
  setTaskEnabled: jest.fn(() => Promise.resolve(null)),
  confirmDeleteTask: jest.fn(() => Promise.resolve(false)),
}));

const runNow = jest.mocked(runTaskNow);
const setEnabled = jest.mocked(setTaskEnabled);
const confirmDelete = jest.mocked(confirmDeleteTask);

function context(overrides: Partial<TaskSheetContext> = {}): TaskSheetContext {
  const current = overrides.task === undefined ? deps : overrides.task;
  return {
    task: current,
    form: current ? taskFormFromTask(current) : blankTaskForm(catalog),
    edit: jest.fn(),
    errors: {},
    busy: false,
    dirty: false,
    now: NOW,
    client: asClient(mockClient()),
    workspaces: [billing, api],
    available: [billing, api],
    skills,
    catalog,
    runs: { runs: [], loading: false, error: null, reload: jest.fn() },
    allRuns: false,
    showAllRuns: jest.fn(),
    openModelSheet: jest.fn(),
    act: jest.fn((action: () => Promise<unknown>) =>
      action().then(() => undefined),
    ),
    onSaved: jest.fn(),
    onDeleted: jest.fn(),
    onOpenChat: jest.fn(),
    onClose: jest.fn(),
    ...overrides,
  };
}

function sectionIds(sections: NativeFormSection[]): string[] {
  return sections.map((section) => section.id);
}

/** The form the sections handed to `edit` last. */
function edited(sheet: TaskSheetContext): TaskForm {
  const call = jest.mocked(sheet.edit).mock.calls.at(-1);
  if (!call) throw new Error("The sections edited nothing.");
  return call[0];
}

function header(sheet: TaskSheetContext) {
  return rowOfKind(taskSheetSections(sheet), "task-header", "header");
}

const runs = (list: ScheduledTaskRun[], extra = {}) => ({
  runs: list,
  loading: false,
  error: null,
  reload: jest.fn(() => Promise.resolve()),
  ...extra,
});

beforeEach(() => {
  jest.clearAllMocks();
});

describe("taskSheetSections", () => {
  it("leaves status, runs and deletion out of a new task", () => {
    expect(sectionIds(taskSheetSections(context({ task: null })))).toEqual([
      "task",
      "prompt",
      "schedule",
      "skills",
    ]);
    expect(sectionIds(taskSheetSections(context()))).toEqual([
      "header",
      "task",
      "prompt",
      "schedule",
      "skills",
      "runs",
      "danger",
    ]);
    expect(
      sectionIds(taskSheetSections(context({ task: null, skills: [] }))),
    ).not.toContain("skills");
  });

  it("edits name, prompt and workspace and opens the model sheet", () => {
    const sheet = context();
    const sections = taskSheetSections(sheet);
    enterRow(sections, "task-name", "Deps");
    expect(edited(sheet)).toMatchObject({ name: "Deps", prompt: "Do it" });
    enterRow(sections, "task-prompt", "Review again");
    expect(edited(sheet)).toMatchObject({ prompt: "Review again" });
    enterRow(sections, "task-workspace", api.id);
    expect(edited(sheet).workspaceId).toBe(api.id);
    pressRow(sections, "task-model");
    expect(sheet.openModelSheet).toHaveBeenCalledTimes(1);
    expect(rowById(sections, "task-model")).toMatchObject({
      value: "Sonnet High",
    });
  });

  it("offers the available workspaces and keeps an unavailable choice visible", () => {
    const options = (sheet: TaskSheetContext) =>
      rowOfKind(taskSheetSections(sheet), "task-workspace", "picker").groups[0]
        ?.options;
    expect(options(context({ task: null }))).toEqual([
      { value: "", label: "Choose" },
      { value: billing.id, label: "billing-service" },
      { value: api.id, label: "api-gateway" },
    ]);
    expect(options(context({ available: [api] }))).toEqual([
      { value: billing.id, label: "Unavailable workspace", disabled: true },
      { value: api.id, label: "api-gateway" },
    ]);
    const none = taskSheetSections(context({ available: [] }));
    expect(hasRow(none, "task-workspace")).toBe(false);
    expect(rowById(none, "task-no-workspace")).toMatchObject({
      text: "Create a workspace before scheduling a task.",
      tone: "danger",
    });
  });

  it("notes that a stopped workspace starts on its own", () => {
    const footer = (sheet: TaskSheetContext) =>
      taskSheetSections(sheet).find((section) => section.id === "task")?.footer;
    expect(footer(context({ task: flaky }))).toBe(
      "The stopped workspace starts automatically when a run begins.",
    );
    expect(footer(context())).toBeUndefined();
  });

  it("toggles skills and offers to drop one that is gone", () => {
    const form = { ...taskFormFromTask(deps), skillIds: ["skill-gone"] };
    const sheet = context({ form });
    const sections = taskSheetSections(sheet);
    expect(rowById(sections, "task-skill-skill-review")).toMatchObject({
      label: "Code review checklist",
      subtitle: "Reviews",
      value: false,
    });
    expect(rowById(sections, "task-skill-skill-gone")).toMatchObject({
      label: "Unavailable skill",
      subtitle: "Turn off to save",
      value: true,
    });
    toggleRow(sections, "task-skill-skill-review", true);
    expect(edited(sheet).skillIds).toEqual(["skill-gone", "skill-review"]);
    toggleRow(sections, "task-skill-skill-gone", false);
    expect(edited(sheet).skillIds).toEqual([]);
  });

  it("previews the saved next run only while the schedule is unchanged", () => {
    const next = (sheet: TaskSheetContext) =>
      rowById(taskSheetSections(sheet), "schedule-next-run");
    expect(next(context())).toMatchObject({ tone: "accent" });
    expect(next(context({ task: flaky }))).toMatchObject({ value: "Paused" });
    expect(
      next(context({ errors: { schedule: "Choose at least one day." } })),
    ).toMatchObject({ value: "—" });
    const sheet = context();
    enterRow(taskSheetSections(sheet), "schedule-timezone", "UTC");
    expect(edited(sheet).timezone).toBe("UTC");
  });

  it("disables the form while busy", () => {
    const sections = taskSheetSections(context({ busy: true }));
    for (const id of [
      "task-name",
      "task-workspace",
      "task-prompt",
      "task-model",
    ])
      expect(rowById(sections, id)).toMatchObject({ disabled: true });
    expect(rowById(sections, "task-delete")).toMatchObject({ disabled: true });
  });
});

describe("the header", () => {
  it("names the state, a failed last run and the quick actions", () => {
    const failed = header(
      context({ runs: runs([run({ id: "bad", status: "error" })]) }),
    );
    expect(failed.subtitle).toMatch(/^Last run failed · Next run /);
    expect(failed.subtitleTone).toBe("danger");
    expect(failed.actions.map((action) => action.id)).toEqual([
      "run",
      "pause",
      "chat",
    ]);
    expect(header(context({ task: flaky })).actions[1]).toMatchObject({
      id: "resume",
      title: "Resume",
    });
    const ended = task({
      recurrence: "once",
      run_date: "2026-11-01",
      enabled: false,
    });
    expect(
      header(context({ task: ended })).actions.map((action) => action.id),
    ).toEqual(["run", "chat"]);
    const quiet = header(context());
    expect(quiet.subtitleTone).toBe("muted");
    expect(quiet.actions[2]).toMatchObject({ id: "chat", disabled: true });
  });

  it("waits for unsaved edits before running or pausing", () => {
    const actions = header(context({ dirty: true })).actions;
    expect(actions.map((action) => action.disabled)).toEqual([
      true,
      true,
      true,
    ]);
  });

  it("runs now and reloads the runs only when a run started", async () => {
    runNow.mockResolvedValueOnce(null);
    const failed = context({ runs: runs([]) });
    header(failed).onAction("run");
    await Promise.resolve();
    expect(runNow).toHaveBeenCalledWith(failed.client, deps, billing);
    expect(failed.runs.reload).not.toHaveBeenCalled();

    runNow.mockResolvedValueOnce(run({ status: "running" }));
    const started = context({ runs: runs([]) });
    header(started).onAction("run");
    await new Promise(setImmediate);
    expect(started.act).toHaveBeenCalledTimes(1);
    expect(started.runs.reload).toHaveBeenCalledTimes(1);
  });

  it("pauses and resumes and applies the saved task", async () => {
    const saved = { ...deps, enabled: false };
    setEnabled.mockResolvedValueOnce(saved).mockResolvedValueOnce(null);
    const sheet = context();
    header(sheet).onAction("pause");
    await new Promise(setImmediate);
    expect(setEnabled).toHaveBeenLastCalledWith(sheet.client, deps, false);
    expect(sheet.onSaved).toHaveBeenCalledWith(saved);
    header(sheet).onAction("resume");
    await new Promise(setImmediate);
    expect(setEnabled).toHaveBeenLastCalledWith(sheet.client, deps, true);
    expect(sheet.onSaved).toHaveBeenCalledTimes(1);
  });

  it("opens the last run's chat in the workspace the run used", () => {
    const sheet = context({
      runs: runs([
        run({ id: "queued", status: "claimed", session_id: null }),
        run({
          id: "moved",
          session_id: "session-moved",
          configuration_snapshot: { workspace_id: "ws-before" },
        }),
      ]),
    });
    header(sheet).onAction("chat");
    expect(sheet.onOpenChat).toHaveBeenCalledWith("ws-before", "session-moved");
    header(context()).onAction("chat");
    expect(sheet.onOpenChat).toHaveBeenCalledTimes(1);
  });
});

describe("the runs", () => {
  const many = Array.from({ length: 7 }, (_, index) =>
    run({ id: `run-${String(index)}`, session_id: null }),
  );
  const runRows = (sheet: TaskSheetContext) =>
    taskSheetSections(sheet).find((section) => section.id === "runs")?.rows;

  it("shows loading, an error with retry, or an empty note", () => {
    expect(
      rowIds(runRows(context({ runs: runs([], { loading: true }) }))),
    ).toEqual(["runs-loading"]);
    const failing = context({ runs: runs([], { error: "Offline" }) });
    expect(rowIds(runRows(failing))).toEqual(["runs-error", "runs-retry"]);
    pressRow(runRows(failing), "runs-retry");
    expect(failing.runs.reload).toHaveBeenCalledTimes(1);
    expect(rowIds(runRows(context()))).toEqual(["runs-empty"]);
  });

  it("shows five runs, then all on request, each opening its chat", () => {
    const sheet = context({ runs: runs(many) });
    const rows = runRows(sheet);
    expect(rowIds(rows)).toEqual([
      "run-run-0",
      "run-run-1",
      "run-run-2",
      "run-run-3",
      "run-run-4",
      "runs-all",
    ]);
    expect(rowById(rows, "runs-all")).toMatchObject({
      title: "Show all 7 runs",
    });
    pressRow(rows, "runs-all");
    expect(sheet.showAllRuns).toHaveBeenCalledTimes(1);
    expect(rowById(rows, "run-run-0")).toMatchObject({ onPress: undefined });
    const all = runRows(context({ runs: runs(many), allRuns: true }));
    expect(rowIds(all)).toHaveLength(7);
    expect(hasRow(all, "runs-all")).toBe(false);

    const withChat = context({
      runs: runs([run({ id: "chat", session_id: "session-1" })]),
    });
    pressRow(runRows(withChat), "run-chat");
    expect(withChat.onOpenChat).toHaveBeenCalledWith(billing.id, "session-1");
  });
});

describe("deletion", () => {
  it("asks to delete, then forgets the task and closes the sheet", () => {
    const sheet = context();
    pressRow(taskSheetSections(sheet), "task-delete");
    expect(confirmDelete).toHaveBeenCalledWith(
      sheet.client,
      deps,
      expect.any(Function),
    );
    expect(sheet.onDeleted).not.toHaveBeenCalled();
    const accepted = confirmDelete.mock.calls[0]?.[2];
    accepted?.();
    expect(sheet.onDeleted).toHaveBeenCalledWith(deps.id);
    expect(sheet.onClose).toHaveBeenCalledTimes(1);
  });
});
