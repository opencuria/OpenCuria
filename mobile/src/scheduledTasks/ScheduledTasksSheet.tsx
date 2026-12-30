import React, { useState } from "react";
import { Platform } from "react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { ScheduledTask } from "@opencuria/chat-core/scheduledTasks";
import type { SelectableSkill } from "@opencuria/chat-core/plugins";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { errorRows, loadErrorState } from "../ui/formStates";
import type {
  NativeFormEmptyState,
  NativeFormItemRow,
  NativeFormProps,
  NativeFormSection,
  NativeFormSwipeAction,
} from "../ui/NativeForm.types";
import type { NativeMenuAction } from "../ui/NativeMenu";
import { NativeModal } from "../ui/NativeModal";
import { useNow } from "../ui/useNow";
import { ScheduledTaskSheet } from "./ScheduledTaskSheet";
import { deviceTimeZone, type AgentCatalog } from "./scheduledTaskForm";
import {
  confirmDeleteTask,
  runTaskNow,
  setTaskEnabled,
} from "./scheduledTaskOperations";
import {
  clockParts,
  scheduleAgenda,
  taskState,
  taskStatus,
  taskSubtitle,
  taskSymbol,
} from "./scheduledTaskPresentation";
import type { ScheduledTasksState } from "./useScheduledTasks";

function leadingClock(date: Date): {
  leadingText: string;
  leadingCaption?: string;
} {
  const { time, period } = clockParts(date);
  return period
    ? { leadingText: time, leadingCaption: period }
    : { leadingText: time };
}

/** Room for Android's "New scheduled task" button; iOS shows it in the navigation bar. */
const NEW_TASK_INSET = Platform.OS === "android" ? 88 : 0;

export interface ScheduledTasksSheetProps {
  visible: boolean;
  onClose: () => void;
  client: OpenCuriaClient;
  schedules: ScheduledTasksState;
  workspaces: Workspace[];
  skills: SelectableSkill[];
  catalog: AgentCatalog;
  /** Workspace a new task starts in, e.g. the open chat's. */
  defaultWorkspaceId: string | null;
  /** Open a run's chat; the caller closes the sheets. */
  onOpenChat: (workspaceId: string, sessionId: string) => void;
}

const RUN = { id: "run", title: "Run now", symbol: "play.fill" } as const;
const PAUSE = {
  id: "pause",
  title: "Pause",
  symbol: "pause.fill",
  tone: "muted",
} as const;
const RESUME = {
  id: "resume",
  title: "Resume",
  symbol: "play.circle",
  tone: "accent",
} as const;
const DELETE = {
  id: "delete",
  title: "Delete",
  symbol: "trash",
  destructive: true,
} as const;

/** What the rows of the agenda need besides their task. */
interface RowContext {
  now: Date;
  names: ReadonlyMap<string, string>;
  zone: string;
  open: (taskId: string) => void;
  act: (task: ScheduledTask, id: string) => void;
}

function taskRow(task: ScheduledTask, context: RowContext): NativeFormItemRow {
  const state = taskState(task, context.now);
  const toggle = state === "ended" ? [] : [task.enabled ? PAUSE : RESUME];
  const actions: NativeMenuAction[] = [RUN, ...toggle, DELETE];
  const trailing: NativeFormSwipeAction[] = [DELETE, ...toggle];
  return {
    kind: "item",
    id: task.id,
    testID: `scheduled-task-${task.id}`,
    title: task.name,
    subtitle: taskSubtitle(
      task,
      context.names.get(task.workspace_id),
      context.zone,
    ),
    status: taskStatus(state),
    ...(state === "scheduled"
      ? leadingClock(new Date(task.next_run_at))
      : taskSymbol(state)),
    busy: state === "running",
    onPress: () => {
      context.open(task.id);
    },
    actions,
    leadingSwipe: [{ ...RUN, tone: "success" }],
    trailingSwipe: trailing,
    onAction: (id) => {
      context.act(task, id);
    },
  };
}

/** Runs, pauses, resumes or deletes a task and applies the outcome. */
function taskAction(
  client: OpenCuriaClient,
  schedules: ScheduledTasksState,
  workspaces: Workspace[],
): (task: ScheduledTask, id: string) => void {
  return (task, id) => {
    if (id === "run")
      void runTaskNow(
        client,
        task,
        workspaces.find((entry) => entry.id === task.workspace_id),
      ).then((run) => {
        if (run) void schedules.refresh();
      });
    else if (id === "pause" || id === "resume")
      void setTaskEnabled(client, task, id === "resume").then((saved) => {
        if (saved) schedules.upsert(saved);
      });
    else if (id === "delete")
      void confirmDeleteTask(client, task).then((deleted) => {
        if (deleted) schedules.remove(task.id);
      });
  };
}

/** The empty list: a failed load, only ended tasks, or none yet. */
function emptyState(
  schedules: ScheduledTasksState,
  failed: boolean,
  ended: { hidden: boolean; show: () => void },
  create: () => void,
): NativeFormEmptyState {
  if (failed)
    return loadErrorState(
      "scheduled tasks",
      schedules.error ?? "",
      () => void schedules.refresh(),
      schedules.loading,
    );
  if (ended.hidden)
    return {
      title: "Nothing scheduled",
      description: "All tasks have ended.",
      symbol: "calendar.badge.clock",
      action: {
        title: "Show ended tasks",
        onPress: ended.show,
        testID: "scheduled-tasks-show-ended",
      },
    };
  return {
    title: "No scheduled tasks yet",
    description:
      "Let an agent run a prompt on its own, once or on repeat. Each run starts a new chat.",
    symbol: "calendar.badge.clock",
    action: {
      title: "New scheduled task",
      symbol: "plus",
      onPress: create,
      testID: "scheduled-tasks-empty-new",
    },
  };
}

/** The agenda, below a failure to refresh when there is one. */
function agendaSections(
  schedules: ScheduledTasksState,
  agenda: NativeFormSection[],
): NativeFormSection[] {
  if (!schedules.error) return agenda;
  return [
    {
      id: "error",
      rows: errorRows(
        "scheduled-tasks",
        schedules.error,
        () => void schedules.refresh(),
        schedules.loading,
      ),
    },
    ...agenda,
  ];
}

/** The agenda list with its empty and loading states. */
function agendaForm(
  schedules: ScheduledTasksState,
  context: RowContext,
  ended: { showEnded: boolean; hidden: boolean; show: () => void },
  create: () => void,
): NativeFormProps {
  // Nothing to show yet: a failure replaces the spinner. A task created
  // meanwhile (its response supersedes the first load) shows right away.
  const failed = !schedules.tasks.length && Boolean(schedules.error);
  const waiting = !schedules.loaded && !schedules.tasks.length && !failed;
  const agenda = scheduleAgenda(schedules.tasks, {
    now: context.now,
    showEnded: ended.showEnded,
  }).map(
    (group): NativeFormSection => ({
      id: group.id,
      title: group.title,
      rows: group.tasks.map((task) => taskRow(task, context)),
    }),
  );
  return {
    sections: failed || waiting ? [] : agendaSections(schedules, agenda),
    onRefresh: schedules.refresh,
    empty: emptyState(schedules, failed, ended, create),
    loading: waiting,
    contentInsetBottom: NEW_TASK_INSET,
    testID: "scheduled-task-list",
  };
}

/** The open task and the new one, above the list. */
function useTaskSheets(visible: boolean) {
  const [detailId, setDetailId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [shown, setShown] = useState(visible);
  // Closing the list (e.g. to open a chat) also closes the sheets above it.
  if (shown !== visible) {
    setShown(visible);
    if (!visible) {
      setDetailId(null);
      setCreating(false);
    }
  }
  return { detailId, setDetailId, creating, setCreating };
}

/**
 * The agenda of scheduled tasks: what runs now, then each day's runs led by
 * their time, then paused tasks. Rows open the task; swipes and menus run,
 * pause, resume or delete it.
 */
export function ScheduledTasksSheet(
  props: ScheduledTasksSheetProps,
): React.JSX.Element | null {
  const { visible, client, schedules, workspaces } = props;
  const now = useNow();
  const sheets = useTaskSheets(visible);
  const [showEnded, setShowEnded] = useState(false);
  if (!visible) return null;

  const detail =
    schedules.tasks.find((task) => task.id === sheets.detailId) ?? null;
  const hasEnded = schedules.tasks.some(
    (task) => taskState(task, now) === "ended",
  );
  const context: RowContext = {
    now,
    names: new Map(workspaces.map((entry) => [entry.id, entry.name])),
    zone: deviceTimeZone(),
    open: sheets.setDetailId,
    act: taskAction(client, schedules, workspaces),
  };
  const create = () => {
    sheets.setCreating(true);
  };
  const form = agendaForm(
    schedules,
    context,
    {
      showEnded,
      hidden: hasEnded && !showEnded,
      show: () => {
        setShowEnded(true);
      },
    },
    create,
  );

  return (
    <NativeModal
      visible
      onClose={props.onClose}
      title="Scheduled tasks"
      largeTitle
      primaryAction={{
        title: "New scheduled task",
        symbol: "plus",
        onPress: create,
        testID: "new-scheduled-task",
      }}
      {...(hasEnded
        ? {
            actions: [
              { id: "ended", title: "Show ended tasks", selected: showEnded },
            ],
          }
        : {})}
      onAction={(id) => {
        if (id === "ended") setShowEnded((value) => !value);
      }}
      form={form}
      testID="scheduled-tasks-sheet"
    >
      <TaskSheets
        {...props}
        detail={detail}
        creating={sheets.creating}
        onCloseDetail={() => {
          sheets.setDetailId(null);
        }}
        onCloseNew={() => {
          sheets.setCreating(false);
        }}
      />
    </NativeModal>
  );
}

function TaskSheets({
  client,
  schedules,
  workspaces,
  skills,
  catalog,
  defaultWorkspaceId,
  onOpenChat,
  detail,
  creating,
  onCloseDetail,
  onCloseNew,
}: ScheduledTasksSheetProps & {
  detail: ScheduledTask | null;
  creating: boolean;
  onCloseDetail: () => void;
  onCloseNew: () => void;
}): React.JSX.Element {
  const created = (task: ScheduledTask) => {
    schedules.upsert(task);
    // The new task supersedes a first load still in flight or failed.
    if (!schedules.loaded) void schedules.refresh();
  };
  return (
    <>
      <ScheduledTaskSheet
        task={detail}
        visible={Boolean(detail)}
        client={client}
        workspaces={workspaces}
        skills={skills}
        catalog={catalog}
        onClose={onCloseDetail}
        onSaved={schedules.upsert}
        onDeleted={schedules.remove}
        onOpenChat={(workspaceId, sessionId) => {
          onCloseDetail();
          onOpenChat(workspaceId, sessionId);
        }}
      />
      <ScheduledTaskSheet
        task={null}
        visible={creating}
        client={client}
        workspaces={workspaces}
        skills={skills}
        catalog={catalog}
        prefill={
          defaultWorkspaceId ? { workspaceId: defaultWorkspaceId } : undefined
        }
        onClose={onCloseNew}
        onSaved={created}
        onDeleted={schedules.remove}
        onOpenChat={onOpenChat}
      />
    </>
  );
}
