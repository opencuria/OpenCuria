import React, { useCallback, useEffect, useRef, useState } from "react";
import { Alert } from "react-native";
import { randomUuidV4 } from "@opencuria/chat-core/platformRandom";
import { isScheduleRunActive } from "@opencuria/chat-core/scheduledTasks";
import { workspaceAllows } from "@opencuria/chat-core/workspaceAccess";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  ScheduledTask,
  ScheduledTaskRun,
} from "@opencuria/chat-core/scheduledTasks";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { ModelSheet, modelSheetEngines } from "../components/ModelSheet";
import { knowsMessageIds } from "../state/session/serverVersion";
import { NativeModal } from "../ui/NativeModal";
import { showToast } from "../ui/toast";
import { errorText } from "../workspaces/workspaceOperations";
import {
  blankTaskForm,
  catalogModels,
  createTaskPayload,
  taskFormErrors,
  taskFormFromTask,
  taskFormPatch,
  withAgent,
  withModel,
  type AgentCatalog,
  type TaskForm,
  type TaskPrefill,
} from "./scheduledTaskForm";
import { relativeRunTime } from "./scheduledTaskPresentation";
import { taskSheetSections } from "./scheduledTaskSections";
import { useNow } from "./useScheduledTasks";

/** Matches the webapp's run-history polling while a run is active. */
const ACTIVE_RUN_POLL_MS = 10_000;
const HIDDEN_WORKSPACES = new Set(["deleted", "deleting", "pending_deletion"]);

export interface ScheduledTaskSheetProps {
  /** The task to show and edit; `null` creates a new one. */
  task: ScheduledTask | null;
  visible: boolean;
  client: OpenCuriaClient;
  workspaces: Workspace[];
  skills: SelectableSkill[];
  catalog: AgentCatalog;
  /** Initial values of a new task. */
  prefill?: TaskPrefill | undefined;
  onClose: () => void;
  /** The server saved the task (created, edited, paused or resumed). */
  onSaved: (task: ScheduledTask) => void;
  onDeleted: (taskId: string) => void;
  onOpenChat: (workspaceId: string, sessionId: string) => void;
}

/**
 * One scheduled task, like an iOS settings page: status and quick actions
 * on top, then what runs (name, workspace, prompt, model), when it runs, its
 * recent runs and deletion. Without a task it creates one.
 */
export function ScheduledTaskSheet(
  props: ScheduledTaskSheetProps,
): React.JSX.Element | null {
  if (!props.visible) return null;
  return <TaskSheet key={props.task?.id ?? "new"} {...props} />;
}

interface RunsState {
  runs: ScheduledTaskRun[];
  loading: boolean;
  error: string | null;
}

/** Run history of a saved task, polled while a run is queued or running. */
function useTaskRuns(
  client: OpenCuriaClient,
  task: ScheduledTask | null,
): RunsState & { reload: () => Promise<void> } {
  const taskId = task?.id ?? null;
  const [state, setState] = useState<RunsState>({
    runs: [],
    loading: Boolean(taskId),
    error: null,
  });
  const generation = useRef(0);
  const reload = useCallback(async () => {
    if (!taskId) return;
    const request = ++generation.current;
    setState((current) => ({ ...current, loading: true }));
    try {
      const runs = await client.scheduledTasks.runs(taskId);
      if (request === generation.current)
        setState({ runs, loading: false, error: null });
    } catch (cause) {
      if (request === generation.current)
        setState((current) => ({
          ...current,
          loading: false,
          error: errorText(cause, "Could not load runs."),
        }));
    }
  }, [client, taskId]);

  // Follow the task's own changes, e.g. a dispatch starting or settling.
  const runKey = `${String(task?.is_running)}:${String(task?.next_run_at)}`;
  useEffect(() => {
    void reload();
  }, [reload, runKey]);
  const active = state.runs.some(isScheduleRunActive);
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => void reload(), ACTIVE_RUN_POLL_MS);
    return () => {
      clearInterval(timer);
    };
  }, [active, reload]);
  useEffect(
    () => () => {
      generation.current += 1;
    },
    [],
  );
  return { ...state, reload };
}

/** The form: the saved task's values or a new task's, until edited. */
function useTaskForm({
  task,
  catalog,
  prefill,
  available,
}: Pick<ScheduledTaskSheetProps, "task" | "catalog" | "prefill"> & {
  available: Workspace[];
}) {
  const [baseline] = useState<TaskForm>(() =>
    task
      ? taskFormFromTask(task)
      : blankTaskForm(catalog, {
          ...prefill,
          workspaceId:
            prefill?.workspaceId ??
            (available.length === 1 ? (available[0]?.id ?? "") : ""),
        }),
  );
  const [form, setForm] = useState<TaskForm>(baseline);
  const [touched, setTouched] = useState(false);
  /** A model the user (or the saved task) picked; mode changes keep it. */
  const [modelChosen, setModelChosen] = useState(
    Boolean(task) || Boolean(prefill?.model),
  );
  // Follow server changes until edited, as the workspace detail does.
  const serverKey = task ? JSON.stringify(taskFormFromTask(task)) : "";
  const [followed, setFollowed] = useState(serverKey);
  if (followed !== serverKey) {
    setFollowed(serverKey);
    if (task && !touched) setForm(taskFormFromTask(task));
  }
  // A new task follows the agent defaults once the catalogs arrive.
  const models = catalogModels(catalog, form.harnessId);
  const defaultsKey = `${String(models.length)}:${String(catalog.agentConfigs.length)}:${String(catalog.engines.length)}`;
  const [defaultsSeen, setDefaultsSeen] = useState(defaultsKey);
  if (defaultsSeen !== defaultsKey) {
    setDefaultsSeen(defaultsKey);
    if (!task && !modelChosen)
      setForm((current) =>
        withAgent(
          current,
          { engine: current.harnessId, mode: current.mode, keepModel: false },
          catalog,
        ),
      );
  }
  const edit = (next: TaskForm) => {
    setTouched(true);
    setForm(next);
  };
  return { baseline, form, edit, models, modelChosen, setModelChosen };
}

/** Whether the form differs from the saved task (or a blank new one). */
function formDirty(
  task: ScheduledTask | null,
  form: TaskForm,
  baseline: TaskForm,
  now: Date,
): boolean {
  if (task) return Object.keys(taskFormPatch(task, form, now)).length > 0;
  return (
    JSON.stringify({ ...form, model: "", effort: "" }) !==
    JSON.stringify({ ...baseline, model: "", effort: "" })
  );
}

/** Creates the task; saved again after its answer got lost, it is the same one. */
async function createTask(
  { instance, scheduledTasks }: OpenCuriaClient,
  form: TaskForm,
  messageId: string,
): Promise<ScheduledTask> {
  const known = await knowsMessageIds(instance);
  return scheduledTasks.create({
    ...createTaskPayload(form),
    ...(known ? { client_message_id: messageId } : {}),
  });
}

/** Saves the task, closes the sheet and names the outcome. */
async function saveTask(
  { task, client, onSaved, onClose }: ScheduledTaskSheetProps,
  form: TaskForm,
  now: Date,
  messageId: string,
): Promise<void> {
  try {
    const saved = task
      ? await client.scheduledTasks.update(
          task.id,
          taskFormPatch(task, form, now),
        )
      : await createTask(client, form, messageId);
    onSaved(saved);
    // Close first so the confirmation shows on the screen beneath.
    onClose();
    const next = new Date(saved.next_run_at);
    showToast({
      title: task ? "Saved" : "Scheduled",
      message:
        saved.enabled && !Number.isNaN(next.getTime())
          ? `Next run ${relativeRunTime(next)}.`
          : undefined,
      tone: "success",
    });
  } catch (cause) {
    showToast({
      title: task ? "Could not save task" : "Could not schedule task",
      message: errorText(cause, "Please try again."),
      tone: "error",
    });
  }
}

/** Closing with unsaved changes asks first. */
function confirmClose(task: ScheduledTask | null, onClose: () => void): void {
  Alert.alert(
    "Discard changes?",
    task
      ? "Your changes to this scheduled task are not saved."
      : "This scheduled task is not created yet.",
    [
      { text: "Keep editing", style: "cancel" },
      { text: "Discard", style: "destructive", onPress: onClose },
    ],
  );
}

/** Saving and the header's actions; each makes the form wait. */
function useTaskActions(props: ScheduledTaskSheetProps) {
  const [saving, setSaving] = useState(false);
  const [acting, setActing] = useState(false);
  const [messageId] = useState(randomUuidV4);
  const save = async (form: TaskForm, now: Date) => {
    setSaving(true);
    try {
      await saveTask(props, form, now, messageId);
    } finally {
      setSaving(false);
    }
  };
  const act = async (action: () => Promise<unknown>) => {
    setActing(true);
    try {
      await action();
    } finally {
      setActing(false);
    }
  };
  return { saving, busy: saving || acting, save, act };
}

function TaskSheet(props: ScheduledTaskSheetProps): React.JSX.Element {
  const { task, client, catalog, onClose } = props;
  const now = useNow();
  // Schedules run chats: the user's workspaces and those shared for use.
  const available = props.workspaces.filter(
    (workspace) =>
      !HIDDEN_WORKSPACES.has(workspace.status) &&
      workspaceAllows(workspace, "use"),
  );
  const editor = useTaskForm({ ...props, available });
  const { form } = editor;
  const actions = useTaskActions(props);
  const [modelSheet, setModelSheet] = useState(false);
  const [allRuns, setAllRuns] = useState(false);
  const runs = useTaskRuns(client, task);
  const errors = taskFormErrors(task, form, now);
  const valid = Object.keys(errors).length === 0;
  const dirty = formDirty(task, form, editor.baseline, now);
  const sections = taskSheetSections({
    ...props,
    form,
    edit: editor.edit,
    errors,
    busy: actions.busy,
    dirty,
    now,
    available,
    runs,
    allRuns,
    showAllRuns: () => {
      setAllRuns(true);
    },
    openModelSheet: () => {
      setModelSheet(true);
    },
    act: actions.act,
  });
  const cannotSave = !valid || actions.busy || Boolean(task && !dirty);

  return (
    <NativeModal
      visible
      onClose={() => {
        if (dirty) confirmClose(task, onClose);
        else onClose();
      }}
      title={task ? "Scheduled task" : "New scheduled task"}
      swipeToDismiss={!dirty}
      primaryAction={{
        title: task ? "Save" : "Schedule",
        onPress: () => {
          if (!cannotSave) void actions.save(form, now);
        },
        disabled: cannotSave,
        busy: actions.saving,
        testID: "scheduled-task-save",
      }}
      form={{ sections }}
      testID="scheduled-task-sheet"
    >
      <TaskModelSheet
        visible={modelSheet}
        onClose={() => {
          setModelSheet(false);
        }}
        catalog={catalog}
        editor={editor}
      />
    </NativeModal>
  );
}

function TaskModelSheet({
  visible,
  onClose,
  catalog,
  editor,
}: {
  visible: boolean;
  onClose: () => void;
  catalog: AgentCatalog;
  editor: ReturnType<typeof useTaskForm>;
}): React.JSX.Element {
  const { form, edit, modelChosen, setModelChosen } = editor;
  const engineName =
    catalog.engines.find((engine) => engine.id === form.harnessId)?.name ??
    form.harnessId;
  return (
    <ModelSheet
      visible={visible}
      onClose={onClose}
      models={editor.models}
      recentModelIds={catalog.recentModelIds}
      model={form.model}
      effort={form.effort}
      engines={modelSheetEngines(catalog.engines)}
      engine={form.harnessId}
      mode={form.mode}
      unavailableMessage={
        catalog.error ??
        `${engineName} models unavailable. Check the provider account in Settings.`
      }
      onModelChange={(model) => {
        setModelChosen(true);
        edit(withModel(form, model, catalog));
      }}
      onEffortChange={(effort) => {
        setModelChosen(true);
        edit({ ...form, effort });
      }}
      onAgentChange={(engine, mode) => {
        const switched = engine !== form.harnessId;
        if (switched) setModelChosen(false);
        edit(
          withAgent(
            form,
            { engine, mode, keepModel: modelChosen && !switched },
            catalog,
          ),
        );
      }}
    />
  );
}
