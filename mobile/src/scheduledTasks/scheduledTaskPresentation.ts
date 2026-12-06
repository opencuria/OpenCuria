/**
 * How scheduled tasks read on a phone: an agenda grouped by the day of each
 * task's next run, state symbols, and run outcomes. Times are shown in the
 * device's zone; schedules keep their own zone for the rules.
 */
import {
  isScheduleEnded,
  isScheduleRunActive,
  scheduleRunStatusLabel,
  type ScheduledTask,
  type ScheduledTaskRun,
} from "@opencuria/chat-core/scheduledTasks";
import { describeSchedule } from "@opencuria/chat-core/scheduleDrafts";
import type { NativeSymbol } from "../ui/controls.types";
import type { NativeFormStatus, NativeFormTone } from "../ui/NativeForm.types";

const DAY_MS = 86_400_000;

export type TaskState = "running" | "scheduled" | "paused" | "ended";

/** Run state first, then a passed one-time run, then the enabled flag. */
export function taskState(task: ScheduledTask, now = new Date()): TaskState {
  if (task.is_running) return "running";
  if (isScheduleEnded(task, now)) return "ended";
  return task.enabled ? "scheduled" : "paused";
}

function startOfDay(date: Date): number {
  return new Date(
    date.getFullYear(),
    date.getMonth(),
    date.getDate(),
  ).getTime();
}

/** Whole calendar days from `now` to `date` in the device's zone. */
function dayOffset(date: Date, now: Date): number {
  return Math.round((startOfDay(date) - startOfDay(now)) / DAY_MS);
}

function format(date: Date, options: Intl.DateTimeFormatOptions): string {
  try {
    return new Intl.DateTimeFormat(undefined, options).format(date);
  } catch {
    return date.toISOString();
  }
}

/** Clock time of a run, e.g. "09:00" or "9:00 AM". */
export function formatRunClock(date: Date): string {
  return format(date, { hour: "numeric", minute: "2-digit" });
}

/**
 * Clock time split for an agenda column: "8:00" with its day period "AM"
 * in 12-hour locales, the whole time otherwise.
 */
export function clockParts(date: Date): { time: string; period: string } {
  const text = formatRunClock(date);
  const [, time, period] =
    /^(.*\d)[\s\u00a0\u202f]+([^\d\s]+)$/u.exec(text) ?? [];
  return time && period ? { time, period } : { time: text, period: "" };
}

/**
 * "Today", "Tomorrow" or a date such as "Thursday, Nov 6".
 * @internal Exported for its tests.
 */
export function agendaDayTitle(date: Date, now = new Date()): string {
  const offset = dayOffset(date, now);
  if (offset <= 0) return "Today";
  if (offset === 1) return "Tomorrow";
  return format(date, {
    weekday: "long",
    month: "short",
    day: "numeric",
    ...(date.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}),
  });
}

/** "today at 09:00", "Thursday at 09:00" or "Nov 12 at 09:00". */
export function relativeRunTime(date: Date, now = new Date()): string {
  const offset = dayOffset(date, now);
  const day =
    offset <= 0
      ? "today"
      : offset === 1
        ? "tomorrow"
        : offset < 7
          ? format(date, { weekday: "long" })
          : format(date, {
              month: "short",
              day: "numeric",
              ...(date.getFullYear() !== now.getFullYear()
                ? { year: "numeric" }
                : {}),
            });
  return `${day} at ${formatRunClock(date)}`;
}

function nextRun(task: ScheduledTask): Date | null {
  const at = new Date(task.next_run_at);
  return Number.isNaN(at.getTime()) ? null : at;
}

export interface AgendaGroup {
  id: string;
  title: string;
  tasks: ScheduledTask[];
}

/**
 * Running tasks first, then one group per day of the next run, then paused
 * and, on request, ended tasks. An overdue run counts as today.
 */
export function scheduleAgenda(
  tasks: ScheduledTask[],
  { now = new Date(), showEnded = false }: { now?: Date; showEnded?: boolean },
): AgendaGroup[] {
  const sorted = sortTasks(tasks, now);
  const byNextRun = (a: ScheduledTask, b: ScheduledTask) =>
    a.next_run_at.localeCompare(b.next_run_at);
  const byName = (a: ScheduledTask, b: ScheduledTask) =>
    a.name.localeCompare(b.name);
  const groups: AgendaGroup[] = [];
  if (sorted.running.length)
    groups.push({
      id: "running",
      title: "Running now",
      tasks: sorted.running.sort(byName),
    });
  for (const [key, day] of [...sorted.days].sort(([a], [b]) => a - b))
    groups.push({
      id: `day-${String(key)}`,
      title: agendaDayTitle(day.date, now),
      tasks: day.tasks.sort(byNextRun),
    });
  if (sorted.paused.length)
    groups.push({
      id: "paused",
      title: "Paused",
      tasks: sorted.paused.sort(byName),
    });
  if (showEnded && sorted.ended.length)
    groups.push({
      id: "ended",
      title: "Ended",
      tasks: sorted.ended.sort((a, b) =>
        b.updated_at.localeCompare(a.updated_at),
      ),
    });
  return groups;
}

/** Tasks by state; scheduled ones by the day of their next run. */
function sortTasks(tasks: ScheduledTask[], now: Date) {
  const running: ScheduledTask[] = [];
  const paused: ScheduledTask[] = [];
  const ended: ScheduledTask[] = [];
  const days = new Map<number, { date: Date; tasks: ScheduledTask[] }>();
  const byState: Partial<Record<TaskState, ScheduledTask[]>> = {
    running,
    paused,
    ended,
  };
  for (const task of tasks) {
    const list = byState[taskState(task, now)];
    if (list) {
      list.push(task);
      continue;
    }
    const at = nextRun(task) ?? now;
    const date = at < now ? now : at;
    const key = startOfDay(date);
    const day = days.get(key) ?? { date, tasks: [] };
    day.tasks.push(task);
    days.set(key, day);
  }
  return { running, paused, ended, days };
}

/** Visible in the sidebar count: everything except ended one-time tasks. */
export function activeTaskCount(
  tasks: ScheduledTask[],
  now = new Date(),
): number {
  return tasks.filter((task) => taskState(task, now) !== "ended").length;
}

export interface TaskSymbol {
  symbol: NativeSymbol;
  /** Colors the plain symbol of a row; ink without it. */
  symbolStatus?: NativeFormStatus;
}

/**
 * Leading symbol of a row or the hero's symbol. Scheduled rows lead with
 * their time instead; running ones add a status dot and a spinner.
 */
export function taskSymbol(state: TaskState): TaskSymbol {
  switch (state) {
    case "running":
      return { symbol: "play.fill" };
    case "paused":
      return { symbol: "pause.fill", symbolStatus: "neutral" };
    case "ended":
      return { symbol: "checkmark", symbolStatus: "neutral" };
    default:
      return { symbol: "calendar.badge.clock" };
  }
}

/**
 * Status dot of a task: running, or a failed last run (only the editor
 * knows the runs). Idle tasks carry none; their state is the symbol.
 */
export function taskStatus(
  state: TaskState,
  lastRunFailed = false,
): NativeFormStatus | undefined {
  if (state === "running") return "positive";
  return lastRunFailed ? "critical" : undefined;
}

/** "Berlin" for "Europe/Berlin", "New York" for "America/New_York". */
function zoneCity(zone: string): string {
  return (zone.split("/").pop() ?? zone).replaceAll("_", " ");
}

/**
 * Cadence and workspace under a task's name. The cadence names its zone
 * when it differs from the device's, whose times lead the agenda.
 */
export function taskSubtitle(
  task: ScheduledTask,
  workspaceName: string | undefined,
  deviceZone: string,
): string {
  const zone =
    task.timezone_name === deviceZone ? "" : ` ${zoneCity(task.timezone_name)}`;
  return [`${describeSchedule(task)}${zone}`, workspaceName]
    .filter(Boolean)
    .join(" · ");
}

/** The detail header's status line. */
export function taskStatusLine(
  task: ScheduledTask,
  now = new Date(),
): { text: string; tone: NativeFormTone } {
  const state = taskState(task, now);
  // The status dot carries the color.
  if (state === "running") return { text: "Running now", tone: "muted" };
  if (state === "ended") return { text: "Ended", tone: "muted" };
  if (state === "paused") return { text: "Paused", tone: "muted" };
  const at = nextRun(task);
  return at
    ? { text: `Next run ${relativeRunTime(at, now)}`, tone: "muted" }
    : { text: "Scheduled", tone: "muted" };
}

export interface RunPresentation {
  title: string;
  subtitle: string;
  subtitleTone: NativeFormTone;
  symbol: NativeSymbol;
  /** Outcome color of the symbol; queued and running runs stay ink. */
  symbolStatus?: NativeFormStatus;
  busy: boolean;
}

/** Outcome symbol, label and time (or the reason it failed) of one run. */
export function runPresentation(
  run: ScheduledTaskRun,
  now = new Date(),
): RunPresentation {
  const manual = run.trigger === "manual" ? "Run now" : "";
  return {
    title: scheduleRunStatusLabel(run.status),
    subtitle: [runTime(run, now), runDetail(run) || manual]
      .filter(Boolean)
      .join(" · "),
    subtitleTone: run.status === "error" ? "danger" : "muted",
    ...runSymbol(run),
    busy: isScheduleRunActive(run),
  };
}

/** When the run started (or was due): today's clock time or a date. */
function runTime(run: ScheduledTaskRun, now: Date): string {
  const at = new Date(run.started_at ?? run.scheduled_for);
  if (Number.isNaN(at.getTime())) return "";
  if (dayOffset(at, now) === 0) return `Today, ${formatRunClock(at)}`;
  return format(at, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

/** Why a run failed or was skipped; empty for other runs. */
function runDetail(run: ScheduledTaskRun): string {
  const problem = run.assistant_error || run.error;
  if (run.status === "error" || run.status === "interrupted") return problem;
  if (run.status !== "skipped") return "";
  return (run.reason ? run.reason.replaceAll("_", " ") : "") || problem;
}

function runSymbol(run: ScheduledTaskRun): TaskSymbol {
  switch (run.status) {
    case "succeeded":
      return { symbol: "checkmark.circle.fill", symbolStatus: "positive" };
    case "error":
      return { symbol: "xmark.circle.fill", symbolStatus: "critical" };
    case "interrupted":
      return {
        symbol: "exclamationmark.triangle.fill",
        symbolStatus: "attention",
      };
    case "skipped":
      return { symbol: "minus.circle.fill", symbolStatus: "neutral" };
    default:
      return { symbol: "clock" };
  }
}

/** The newest run that has finished, for "Last run failed" and the latest chat. */
export function latestSettledRun(
  runs: ScheduledTaskRun[],
): ScheduledTaskRun | undefined {
  return runs.find((run) => !isScheduleRunActive(run));
}
