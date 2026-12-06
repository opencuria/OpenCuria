/**
 * The sections of the scheduled task sheet: status and quick actions, what
 * runs, when it runs, skills, recent runs and deletion.
 */
import {
  scheduleRunWorkspaceId,
  type ScheduledTask,
  type ScheduledTaskRun,
} from "@opencuria/chat-core/scheduledTasks";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { errorRows } from "../ui/formStates";
import type {
  NativeFormQuickAction,
  NativeFormRow,
  NativeFormSection,
} from "../ui/NativeForm.types";
import {
  agentSummary,
  taskFormEnabled,
  type AgentCatalog,
  type TaskForm,
  type TaskFormErrors,
} from "./scheduledTaskForm";
import { scheduleFormSection } from "./scheduleFormSection";
import {
  confirmDeleteTask,
  runTaskNow,
  setTaskEnabled,
} from "./scheduledTaskOperations";
import {
  latestSettledRun,
  runPresentation,
  taskState,
  taskStatus,
  taskStatusLine,
  taskSymbol,
} from "./scheduledTaskPresentation";

/** Recent runs shown before "Show all runs". */
const VISIBLE_RUNS = 5;

/** Run history of a saved task. */
export interface TaskRuns {
  runs: ScheduledTaskRun[];
  loading: boolean;
  error: string | null;
  reload: () => Promise<void>;
}

/** What the sections are built from: the form, the task and its actions. */
export interface TaskSheetContext {
  task: ScheduledTask | null;
  form: TaskForm;
  edit: (next: TaskForm) => void;
  errors: TaskFormErrors;
  /** Saving or another action runs; the form waits. */
  busy: boolean;
  /** The form differs from the saved task. */
  dirty: boolean;
  now: Date;
  client: OpenCuriaClient;
  workspaces: Workspace[];
  /** Workspaces a task can run in. */
  available: Workspace[];
  skills: SelectableSkill[];
  catalog: AgentCatalog;
  runs: TaskRuns;
  allRuns: boolean;
  showAllRuns: () => void;
  openModelSheet: () => void;
  /** Runs an action with the form waiting meanwhile. */
  act: (action: () => Promise<unknown>) => Promise<void>;
  onSaved: (task: ScheduledTask) => void;
  onDeleted: (taskId: string) => void;
  onOpenChat: (workspaceId: string, sessionId: string) => void;
  onClose: () => void;
}

function workspaceOptions({ form, available }: TaskSheetContext) {
  const known = available.some((entry) => entry.id === form.workspaceId);
  return [
    ...(form.workspaceId && !known
      ? [
          {
            value: form.workspaceId,
            label: "Unavailable workspace",
            disabled: true,
          },
        ]
      : []),
    ...(form.workspaceId ? [] : [{ value: "", label: "Choose" }]),
    ...available.map((entry) => ({ value: entry.id, label: entry.name })),
  ];
}

function workspaceRows(context: TaskSheetContext): NativeFormRow[] {
  const { form, edit, busy } = context;
  if (!context.available.length)
    return [
      {
        kind: "note",
        id: "task-no-workspace",
        text: "Create a workspace before scheduling a task.",
        tone: "danger",
        symbol: "exclamationmark.triangle",
      },
    ];
  return [
    {
      kind: "picker",
      id: "task-workspace",
      label: "Workspace",
      value: form.workspaceId,
      groups: [{ options: workspaceOptions(context) }],
      onChange: (workspaceId) => {
        edit({ ...form, workspaceId });
      },
      disabled: busy,
    },
  ];
}

function skillRows({
  form,
  edit,
  busy,
  skills,
}: TaskSheetContext): NativeFormRow[] {
  const toggle = (id: string) => {
    edit({
      ...form,
      skillIds: form.skillIds.includes(id)
        ? form.skillIds.filter((entry) => entry !== id)
        : [...form.skillIds, id],
    });
  };
  const known = new Set(skills.map((skill) => skill.id));
  return [
    ...skills.map(
      (skill): NativeFormRow => ({
        kind: "toggle",
        id: `task-skill-${skill.id}`,
        label: skill.name,
        subtitle: skill.plugin_name || undefined,
        value: form.skillIds.includes(skill.id),
        onChange: () => {
          toggle(skill.id);
        },
        disabled: busy,
      }),
    ),
    ...form.skillIds
      .filter((id) => !known.has(id))
      .map(
        (id): NativeFormRow => ({
          kind: "toggle",
          id: `task-skill-${id}`,
          label: "Unavailable skill",
          subtitle: "Turn off to save",
          subtitleTone: "danger",
          value: true,
          onChange: () => {
            toggle(id);
          },
          disabled: busy,
        }),
      ),
  ];
}

function taskSection(context: TaskSheetContext): NativeFormSection {
  const { form, edit, busy } = context;
  const workspace = context.available.find(
    (entry) => entry.id === form.workspaceId,
  );
  return {
    id: "task",
    rows: [
      {
        kind: "text",
        id: "task-name",
        label: "Name",
        placeholder: "Name, e.g. Weekly dependency review",
        value: form.name,
        prose: true,
        onChange: (name) => {
          edit({ ...form, name });
        },
        disabled: busy,
      },
      ...workspaceRows(context),
    ],
    footer:
      workspace?.status === "stopped"
        ? "The stopped workspace starts automatically when a run begins."
        : undefined,
  };
}

function promptSection(context: TaskSheetContext): NativeFormSection {
  const { form, edit, busy } = context;
  return {
    id: "prompt",
    title: "Prompt",
    rows: [
      {
        kind: "text",
        id: "task-prompt",
        label: "Prompt",
        placeholder: "What should the agent do each time?",
        value: form.prompt,
        multiline: true,
        lines: [3, 12],
        prose: true,
        onChange: (prompt) => {
          edit({ ...form, prompt });
        },
        disabled: busy,
      },
      {
        kind: "value",
        id: "task-model",
        label: "Model",
        value: agentSummary(form, context.catalog),
        onPress: context.openModelSheet,
        disabled: busy,
      },
    ],
    footer: "Each run starts a new chat with this prompt.",
  };
}

function scheduleSection(context: TaskSheetContext): NativeFormSection {
  const { task, form, edit, now } = context;
  return scheduleFormSection({
    schedule: form.schedule,
    timezone: form.timezone,
    paused: !taskFormEnabled(task, form, now),
    nextRunAt: task && !context.dirty && task.enabled ? task.next_run_at : null,
    error: context.errors.schedule,
    onSchedule: (schedule) => {
      edit({ ...form, schedule });
    },
    onTimezone: (timezone) => {
      edit({ ...form, timezone });
    },
    disabled: context.busy,
    now,
  });
}

function quickActions(
  task: ScheduledTask,
  context: TaskSheetContext,
  chat: ScheduledTaskRun | undefined,
): NativeFormQuickAction[] {
  const disabled = context.dirty || context.busy;
  const toggle: NativeFormQuickAction[] =
    taskState(task, context.now) === "ended"
      ? []
      : [
          task.enabled
            ? { id: "pause", title: "Pause", symbol: "pause.fill", disabled }
            : {
                id: "resume",
                title: "Resume",
                symbol: "play.circle",
                disabled,
              },
        ];
  return [
    { id: "run", title: "Run now", symbol: "play.fill", disabled },
    ...toggle,
    {
      id: "chat",
      title: "Last chat",
      symbol: "bubble.left.fill",
      disabled: !chat,
    },
  ];
}

/** Runs the header's quick action `id`. */
function quickAction(
  task: ScheduledTask,
  context: TaskSheetContext,
  chat: ScheduledTaskRun | undefined,
  id: string,
): void {
  const { client, act } = context;
  if (id === "run")
    void act(async () => {
      const workspace = context.workspaces.find(
        (entry) => entry.id === task.workspace_id,
      );
      if (await runTaskNow(client, task, workspace))
        await context.runs.reload();
    });
  else if (id === "pause" || id === "resume")
    void act(async () => {
      const saved = await setTaskEnabled(client, task, id === "resume");
      if (saved) context.onSaved(saved);
    });
  else if (id === "chat" && chat?.session_id)
    context.onOpenChat(scheduleRunWorkspaceId(chat, task), chat.session_id);
}

function headerSection(
  task: ScheduledTask,
  context: TaskSheetContext,
): NativeFormSection {
  const { now, runs } = context;
  const state = taskState(task, now);
  const status = taskStatusLine(task, now);
  const failed = latestSettledRun(runs.runs)?.status === "error";
  const chat = runs.runs.find((run) => run.session_id);
  return {
    id: "header",
    rows: [
      {
        kind: "header",
        id: "task-header",
        title: task.name,
        subtitle: failed ? `Last run failed · ${status.text}` : status.text,
        subtitleTone: failed ? "danger" : status.tone,
        status: taskStatus(state, failed),
        symbol: taskSymbol(state).symbol,
        busy: state === "running",
        actions: quickActions(task, context, chat),
        onAction: (id) => {
          quickAction(task, context, chat, id);
        },
      },
    ],
  };
}

function runRow(
  run: ScheduledTaskRun,
  task: ScheduledTask,
  context: TaskSheetContext,
): NativeFormRow {
  const view = runPresentation(run, context.now);
  const sessionId = run.session_id;
  return {
    kind: "item",
    id: `run-${run.id}`,
    title: view.title,
    subtitle: view.subtitle,
    subtitleTone: view.subtitleTone,
    symbol: view.symbol,
    symbolStatus: view.symbolStatus,
    busy: view.busy,
    onPress: sessionId
      ? () => {
          context.onOpenChat(scheduleRunWorkspaceId(run, task), sessionId);
        }
      : undefined,
  };
}

function runRows(
  task: ScheduledTask,
  context: TaskSheetContext,
): NativeFormRow[] {
  const { runs } = context;
  if (!runs.runs.length && runs.loading)
    return [
      { kind: "note", id: "runs-loading", text: "Loading runs…", busy: true },
    ];
  if (!runs.runs.length && runs.error)
    return errorRows(
      "runs",
      runs.error,
      () => void runs.reload(),
      runs.loading,
    );
  if (!runs.runs.length)
    return [
      {
        kind: "note",
        id: "runs-empty",
        text: "No runs yet. They appear here, each with its own chat.",
      },
    ];
  const shown = context.allRuns ? runs.runs : runs.runs.slice(0, VISIBLE_RUNS);
  return [
    ...shown.map((run) => runRow(run, task, context)),
    ...(runs.runs.length > shown.length
      ? [
          {
            kind: "button" as const,
            id: "runs-all",
            title: `Show all ${String(runs.runs.length)} runs`,
            onPress: context.showAllRuns,
          },
        ]
      : []),
  ];
}

function deleteSection(
  task: ScheduledTask,
  context: TaskSheetContext,
): NativeFormSection {
  return {
    id: "danger",
    rows: [
      {
        kind: "button",
        id: "task-delete",
        title: "Delete scheduled task",
        symbol: "trash",
        destructive: true,
        disabled: context.busy,
        onPress: () => {
          void confirmDeleteTask(context.client, task, () => {
            context.onDeleted(task.id);
            context.onClose();
          });
        },
      },
    ],
    footer: `Created ${new Date(task.created_at).toLocaleDateString()}`,
  };
}

/** Every section of the sheet; a new task has no status, runs or deletion. */
export function taskSheetSections(
  context: TaskSheetContext,
): NativeFormSection[] {
  const { task } = context;
  const skills = skillRows(context);
  return [
    ...(task ? [headerSection(task, context)] : []),
    taskSection(context),
    promptSection(context),
    scheduleSection(context),
    ...(skills.length ? [{ id: "skills", title: "Skills", rows: skills }] : []),
    ...(task
      ? [
          { id: "runs", title: "Runs", rows: runRows(task, context) },
          deleteSection(task, context),
        ]
      : []),
  ];
}
