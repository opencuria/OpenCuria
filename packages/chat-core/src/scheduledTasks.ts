/**
 * Scheduled tasks shared by web and mobile: the REST DTOs, task validation,
 * one-time occurrences and run states. Editor drafts live in `scheduleDrafts`.
 */
import type { HarnessId } from "./harness";
import { cronOccurrencesBetween, nextCronOccurrences } from "./scheduleCron";

export type ScheduleRecurrence = "once" | "daily" | "weekly" | "cron";

export interface ScheduledTask {
  id: string;
  name: string;
  workspace_id: string;
  prompt: string;
  mode: "plan" | "build";
  harness_id: HarnessId;
  model: string;
  reasoning_effort: string;
  skill_ids: string[];
  recurrence: ScheduleRecurrence;
  weekdays: number[];
  /** `;`-separated five-field cron expressions; only used by `cron`. */
  cron_expression?: string;
  /** Local YYYY-MM-DD date of the single run; only used by `once`. */
  run_date?: string | null;
  local_time: string;
  timezone_name: string;
  /** A `once` task turns itself off after its run. */
  enabled: boolean;
  /** A claimed or running dispatch, including a one-time task already disabled. */
  is_running?: boolean;
  next_run_at: string;
  created_at: string;
  updated_at: string;
}

export interface ScheduledTaskInput {
  name: string;
  workspace_id: string;
  prompt: string;
  mode: "plan" | "build";
  harness_id: HarnessId;
  model: string;
  reasoning_effort: string;
  skill_ids: string[];
  recurrence: ScheduleRecurrence;
  weekdays: number[];
  cron_expression?: string;
  run_date?: string | null;
  local_time: string;
  timezone_name: string;
  enabled: boolean;
}

export type ScheduledTaskPatch = Partial<ScheduledTaskInput>;

export interface ScheduledTaskRun {
  id: string;
  scheduled_for: string;
  /** `scheduled` or `manual` (Run now). */
  trigger?: string;
  /** The task's settings when the run was claimed. */
  configuration_snapshot?: { workspace_id?: string; [key: string]: unknown };
  status:
    | "claimed"
    | "running"
    | "succeeded"
    | "error"
    | "skipped"
    | "interrupted"
    | string;
  session_id: string | null;
  started_at: string | null;
  finished_at: string | null;
  error: string;
  reason: string;
  assistant_finish: string;
  assistant_error: string;
}

export const WEEKDAYS = [
  { value: 0, label: "Mon", full: "Monday" },
  { value: 1, label: "Tue", full: "Tuesday" },
  { value: 2, label: "Wed", full: "Wednesday" },
  { value: 3, label: "Thu", full: "Thursday" },
  { value: 4, label: "Fri", full: "Friday" },
  { value: 5, label: "Sat", full: "Saturday" },
  { value: 6, label: "Sun", full: "Sunday" },
] as const;

/** Suggestions for time zone pickers; any valid IANA zone is accepted. */
export const COMMON_TIME_ZONES = [
  "UTC",
  "Europe/London",
  "Europe/Berlin",
  "America/New_York",
  "America/Los_Angeles",
  "Asia/Tokyo",
] as const;

export interface ScheduleValidation {
  valid: boolean;
  errors: Partial<
    Record<
      "name" | "workspace_id" | "prompt" | "weekdays" | "timezone_name",
      string
    >
  >;
}

export function isValidTimeZone(value: string): boolean {
  try {
    new Intl.DateTimeFormat("en", { timeZone: value });
    return value.trim() === value && value.length > 0 && value.length <= 64;
  } catch {
    return false;
  }
}

export function validateSchedule(
  input: Pick<
    ScheduledTaskInput,
    | "name"
    | "workspace_id"
    | "prompt"
    | "recurrence"
    | "weekdays"
    | "timezone_name"
  >,
): ScheduleValidation {
  const errors: ScheduleValidation["errors"] = {};
  if (!input.name.trim()) errors.name = "Give this schedule a name.";
  else if (input.name.trim().length > 255)
    errors.name = "Use 255 characters or fewer.";
  if (!input.workspace_id) errors.workspace_id = "Choose a workspace.";
  if (!input.prompt.trim()) errors.prompt = "Add a prompt for the agent.";
  if (input.recurrence === "weekly" && input.weekdays.length === 0) {
    errors.weekdays = "Choose at least one day.";
  }
  if (!isValidTimeZone(input.timezone_name))
    errors.timezone_name =
      "Enter a valid IANA time zone, such as Europe/Berlin.";
  return { valid: Object.keys(errors).length === 0, errors };
}

/** A 24-hour HH:MM wall-clock time. */
export const CLOCK = /^([01]\d|2[0-3]):[0-5]\d$/;

const DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

const DAY_MS = 86_400_000;

/** Whether `value` is a real YYYY-MM-DD calendar date. */
export function isValidDate(value: string): boolean {
  const match = DATE.exec(value);
  if (!match) return false;
  const [year, month, day] = match.slice(1).map(Number) as [
    number,
    number,
    number,
  ];
  const date = new Date(Date.UTC(year, month - 1, day));
  return (
    date.getUTCFullYear() === year &&
    date.getUTCMonth() === month - 1 &&
    date.getUTCDate() === day
  );
}

function localDate(instant: Date, timezone: string): string {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone: timezone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    })
      .formatToParts(instant)
      .map((part) => [part.type, part.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}`;
}

/** Local YYYY-MM-DD date of the next `time` (HH:MM) after `now` in `timezone`. */
export function nextDateAt(
  time: string,
  timezone: string,
  now = new Date(),
): string {
  const zone = isValidTimeZone(timezone) ? timezone : "UTC";
  const [hour, minute] = CLOCK.test(time)
    ? time.split(":").map(Number)
    : [9, 0];
  return localDate(
    nextCronOccurrences(`${minute} ${hour} * * *`, zone, now)[0] ?? now,
    zone,
  );
}

/**
 * Instant of a one-time run, or null for an invalid date or time or a wall
 * time inside a DST gap (which the backend rejects). The date's yearly cron is
 * searched only around that date to reuse the zone-aware cron resolution, so
 * an ambiguous fall-back time runs at its first instant, as in the backend.
 */
export function onceOccurrence(
  date: string,
  time: string,
  timezone: string,
): Date | null {
  if (!isValidDate(date) || !CLOCK.test(time)) return null;
  const [, month, day] = date.split("-").map(Number) as [
    number,
    number,
    number,
  ];
  const [hour, minute] = time.split(":").map(Number) as [number, number];
  const midnight = new Date(`${date}T00:00:00Z`).getTime();
  return (
    cronOccurrencesBetween(
      `${minute} ${hour} ${day} ${month} *`,
      timezone,
      new Date(midnight - DAY_MS),
      new Date(midnight + 2 * DAY_MS),
      1,
    )[0] ?? null
  );
}

/** A one-time task whose run time has passed; it will not run again. */
export function isScheduleEnded(
  task: Pick<
    ScheduledTask,
    "recurrence" | "run_date" | "local_time" | "timezone_name"
  >,
  now = new Date(),
): boolean {
  if (task.recurrence !== "once") return false;
  const at = onceOccurrence(
    task.run_date ?? "",
    task.local_time,
    task.timezone_name,
  );
  return !at || at <= now;
}

/** Running dispatches stay in navigation until their ledger settles. */
export function isScheduleVisibleInSidebar(
  task: ScheduledTask,
  now = new Date(),
): boolean {
  return !!task.is_running || task.enabled || !isScheduleEnded(task, now);
}

/** Run state takes precedence over the schedule's enabled flag. */
export function scheduleStateLabel(
  task: Pick<
    ScheduledTask,
    | "enabled"
    | "is_running"
    | "recurrence"
    | "run_date"
    | "local_time"
    | "timezone_name"
  >,
  now = new Date(),
): "" | "Paused" | "Ended" | "Running" {
  if (task.is_running) return "Running";
  if (isScheduleEnded(task, now)) return "Ended";
  return task.enabled ? "" : "Paused";
}

const RUN_STATUS_LABELS: Record<string, string> = {
  claimed: "Queued",
  running: "Running",
  succeeded: "Succeeded",
  error: "Failed",
  skipped: "Skipped",
  interrupted: "Interrupted",
};

/** User-facing label of a run's ledger status, e.g. "Failed" for `error`. */
export function scheduleRunStatusLabel(status: string): string {
  return RUN_STATUS_LABELS[status] ?? status;
}

/** Workspace of a run's chat; a task may have moved to another one since. */
export function scheduleRunWorkspaceId(
  run: Pick<ScheduledTaskRun, "configuration_snapshot">,
  task: Pick<ScheduledTask, "workspace_id">,
): string {
  const snapshot = run.configuration_snapshot?.workspace_id;
  return typeof snapshot === "string" && snapshot
    ? snapshot
    : task.workspace_id;
}

/** A dispatch that is queued or still running. */
export function isScheduleRunActive(
  run: Pick<ScheduledTaskRun, "status">,
): boolean {
  return run.status === "claimed" || run.status === "running";
}
